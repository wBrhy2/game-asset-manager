"""/api assets: typed names, per-subtab uniqueness, move across subtabs.
docs/PLAN.md §4.3. Asset rename's filesystem part lands with M2 (files);
the DB/revalidation contract is final now."""
import psycopg2
from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel

from .. import (approvals, auth, checkouts, config, db, floorplans, fsstore,
                manifests, rules, scopes)
from ..deps import (Conflict, Invalid, checked_name, move_asset_files, next_sort,
                    undo_moves, xact_lock)

router = APIRouter()


class AssetIn(BaseModel):
    name: str
    description: str = ""


class AssetPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    done: bool | None = None
    target_w: int | None = None
    target_h: int | None = None


class ReorderBody(BaseModel):
    ids: list[str]


class MoveBody(BaseModel):
    asset_id: str
    target_subtab_id: str


class AssetDeleteIn(BaseModel):
    confirm: str | None = None


def _subtab_ctx(conn, subtab_id: str) -> dict | None:
    with db.dict_cursor(conn) as cur:
        cur.execute(
            """SELECT s.id, s.tab_id, s.name, t.name AS tab_name, s.kind
               FROM subtabs s JOIN tabs t ON t.id = s.tab_id WHERE s.id = %s""",
            (subtab_id,),
        )
        return cur.fetchone()


def _asset_rows(where: str, params: tuple) -> list[dict]:
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(
            f"""SELECT a.id, a.subtab_id, a.name, a.description, a.sort_order,
                       a.target_w, a.target_h, a.done, a.done_by,
                       a.created_at, a.updated_at, a.source_path,
                       COALESCE(f.files, '[]'::json) AS files,
                       COALESCE(cp.caps, '[]'::json) AS caps,
                       ck.co AS checkout
                FROM assets a
                LEFT JOIN LATERAL (
                    SELECT json_agg(json_build_object(
                               'id', fl.id, 'role', fl.role, 'ordinal', fl.ordinal,
                               'path', fl.path, 'original_path', fl.original_path,
                               'ext', fl.ext, 'width', fl.width, 'height', fl.height,
                               'bytes', fl.bytes, 'sha256', fl.sha256, 'approved', fl.approved,
                               'approved_by', fl.approved_by,
                               'source_value_id', fl.source_value_id,
                               'updated_at', to_char(fl.updated_at, 'YYYYMMDDHH24MISS')
                             ) ORDER BY fl.role, fl.ordinal) AS files
                    FROM files fl WHERE fl.asset_id = a.id
                ) f ON TRUE
                LEFT JOIN LATERAL (
                    SELECT json_agg(json_build_object(
                               'id', cv.id, 'type_id', cv.type_id, 'type_name', ct.name,
                               'builtin_key', ct.builtin_key, 'cardinality', ct.cardinality,
                               'runner', ct.runner, 'label', cv.label, 'payload', cv.payload,
                               'approved', cv.approved, 'approved_by', cv.approved_by,
                               'sort_order', cv.sort_order
                             ) ORDER BY cv.sort_order) AS caps
                    FROM capability_values cv
                    JOIN capability_types ct ON ct.id = cv.type_id
                    WHERE cv.asset_id = a.id
                ) cp ON TRUE
                {checkouts.CHECKOUT_LATERAL}
                WHERE {where} ORDER BY a.sort_order, a.name""",
            params,
        )
        rows = [dict(r) for r in cur.fetchall()]
        # greying-rule verdicts are computed HERE (PLAN §24): the client
        # renders row.rule instead of mirroring the evaluator
        cur.execute("SELECT value::text FROM app_settings WHERE key = 'greying_rules'")
        hold = cur.fetchone()
    if hold:
        import json as _json
        try:
            saved = _json.loads(hold["value"])
        except ValueError:
            saved = []
        if saved:
            for row in rows:
                row["rule"] = rules.verdict(row, saved)
    return rows


@router.get("/api/subtabs/{subtab_id}/assets")
def list_assets(subtab_id: str, request: Request):
    scopes.require_request(request, scopes.tab_of_subtab(subtab_id), "view")
    return _asset_rows("a.subtab_id = %s", (subtab_id,))


@router.get("/api/assets/{asset_id}")
def get_asset(asset_id: str, request: Request):
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "view")
    rows = _asset_rows("a.id = %s", (asset_id,))
    if not rows:
        raise Conflict("asset not found")
    return rows[0]


@router.post("/api/assets/{asset_id}/checkout")
def checkout_asset(asset_id: str, request: Request):
    """Take or renew the advisory edit lock (PLAN §66). A fresh lock held by
    someone else answers 409; a stale one (no heartbeat for the TTL) is taken
    over silently."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    me = auth.current_user(request)
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM assets WHERE id = %s", (asset_id,))
        if not cur.fetchone():
            raise Conflict("asset not found")
        got = checkouts.acquire(cur, asset_id, me["id"])
        if got is None:
            raise Conflict(f"checked out by {checkouts.holder(cur, asset_id) or 'someone else'}")
    return {"asset_id": asset_id, **got}


@router.post("/api/assets/{asset_id}/checkout/release")
def release_checkout(asset_id: str, request: Request):
    """Cancel the edit lock, whoever holds it: the UI confirms first
    (PLAN §66). POST so a page-close beacon can send it."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    with db.get_conn() as conn, conn.cursor() as cur:
        held = checkouts.release(cur, asset_id)
    return {"released": held is not None, "held_by": held}


@router.post("/api/subtabs/{subtab_id}/assets", status_code=201)
def create_asset(subtab_id: str, body: AssetIn, request: Request):
    scopes.require_request(request, scopes.tab_of_subtab(subtab_id), "edit")
    with db.get_conn() as conn:
        ctx = _subtab_ctx(conn, subtab_id)
        if not ctx:
            raise Conflict("subtab not found")
        xact_lock(conn, f"subtab:{ctx['tab_name']}/{ctx['name']}")
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM subtabs WHERE id = %s FOR UPDATE", (subtab_id,))
            name = checked_name(
                body.name, "asset",
                path_preview=f"{config.LIBRARY_ROOT}/{ctx['tab_name']}/{ctx['name']}/finals/{body.name}.png")
            sort = next_sort(cur, "assets", "subtab_id = %s", (subtab_id,))
            try:
                cur.execute(
                    """INSERT INTO assets (subtab_id, name, description, sort_order)
                       VALUES (%s, %s, %s, %s) RETURNING id""",
                    (subtab_id, name, body.description, sort),
                )
                asset_id = cur.fetchone()[0]
                from ..caphooks import seed_asset_defaults
                seed_asset_defaults(cur, subtab_id, ctx["kind"], asset_id)
            except psycopg2.errors.UniqueViolation:
                conn.rollback()
                raise Conflict(f"An asset named '{name}' already exists in '{ctx['tab_name']}/{ctx['name']}'.")
    manifests.sync_subtab(subtab_id)
    return {"id": asset_id, "name": name}


@router.patch("/api/assets/{asset_id}")
def patch_asset(asset_id: str, body: AssetPatch, request: Request):
    errors = []
    for axis, val in (("target_w", body.target_w), ("target_h", body.target_h)):
        if val is not None and not (0 < val <= 16384):
            errors.append({"field": axis, "code": "out_of_range",
                           "message": f"{axis} must be between 1 and 16384."})
    if errors:
        raise Invalid(errors)

    scopes.require_request(request, scopes.tab_of_asset(asset_id), "view")
    content = any(v is not None for v in
                  (body.name, body.description, body.target_w, body.target_h))
    if content:   # PLAN §41: content edits need the writer key AND edit access
        auth.require(request, "library.write")
        scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")

    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT a.name, s.id AS sub_id, s.name AS sub_name,
                          t.name AS tab_name, a.done, t.id::text AS tab_id
                   FROM assets a JOIN subtabs s ON s.id = a.subtab_id
                   JOIN tabs t ON t.id = s.tab_id WHERE a.id = %s FOR UPDATE OF a""",
                (asset_id,),
            )
            row = cur.fetchone()
            if not row:
                raise Conflict("asset not found")
            # §41: the done flag is a review action. Flipping it (either way)
            # needs review.approve; the approver's username is recorded.
            approve_change = body.done is not None and body.done != row[4]
            if approve_change:
                auth.require(request, "review.approve")
                scopes.require_request(request, row[5], "view")
            who = (auth.current_user(request)["username"]
                   if approve_change else None)
            done_by = who if body.done else None
            xact_lock(conn, f"subtab:{row[3]}/{row[2]}")
            new_name = row[0]
            if body.name is not None:
                new_name = checked_name(
                    body.name, "asset",
                    path_preview=f"{config.LIBRARY_ROOT}/{row[3]}/{row[2]}/finals/{body.name}.png")
                if new_name.lower() != row[0].lower():
                    cur.execute(
                        "SELECT 1 FROM assets WHERE subtab_id = %s AND lower(name) = lower(%s) AND id <> %s",
                        (row[1], new_name, asset_id),
                    )
                    if cur.fetchone():
                        raise Conflict(f"An asset named '{new_name}' already exists in this subtab.")
            moves_done: list = []
            updates: list = []
            source_new = None
            if new_name != row[0]:
                result = move_asset_files(conn, cur, asset_id, row[3], row[2], row[2],
                                          row[0], new_name)
                moves_done, updates = result["moves"], result["updates"]
                source_new = result["source"]
            try:
                cur.execute(
                    """UPDATE assets SET name = %s, description = COALESCE(%s, description),
                              done = COALESCE(%s, done),
                              done_by = CASE WHEN %s THEN %s ELSE done_by END,
                              target_w = %s, target_h = %s,
                              updated_at = now() WHERE id = %s""",
                    (new_name, body.description, body.done, approve_change,
                     done_by, body.target_w, body.target_h, asset_id),
                )
                if approve_change:
                    approvals.record(cur, "asset", asset_id, body.done, who,
                                     tab_id=row[5], subtab_id=row[1],
                                     asset_id=asset_id)
                if source_new:
                    cur.execute("UPDATE assets SET source_path = %s WHERE id = %s",
                                (source_new, asset_id))
                for fid, p, o in updates:
                    cur.execute(
                        "UPDATE files SET path = %s, original_path = %s, updated_at = now() WHERE id = %s",
                        (p, o, fid))
            except psycopg2.errors.UniqueViolation:
                undo_moves(moves_done)
                raise Conflict(f"An asset named '{new_name}' already exists in this subtab.")
            except Exception:
                undo_moves(moves_done)
                raise
    manifests.sync_subtab(str(row[1]))
    return {"ok": True, "name": new_name}


@router.delete("/api/assets/{asset_id}")
def delete_asset(asset_id: str, request: Request,
                 body: AssetDeleteIn | None = Body(None)):
    # §41: deletes stay on library.delete, but only within editable tabs
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    spawn_subs: list[str] = []
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT a.name, s.name, t.name, s.id FROM assets a
                   JOIN subtabs s ON s.id = a.subtab_id JOIN tabs t ON t.id = s.tab_id
                   WHERE a.id = %s FOR UPDATE OF a""",
                (asset_id,),
            )
            row = cur.fetchone()
            if not row:
                raise Conflict("asset not found")
            linked = floorplans.type_names_linking_asset(cur, asset_id)
            if linked:
                raise Conflict(f"in use by {len(linked)} floorplan object type(s): "
                               f"{', '.join(linked)} - unlink or delete them first")
            # §59: spawn pool entries are dropped only after a typed confirm
            guard = floorplans.spawn_refs_for(cur, "asset", asset_id)
            if guard["refs"]:
                confirm = ((body.confirm if body else "") or "").strip()
                if not confirm:
                    raise HTTPException(status_code=409, detail={
                        "needs_confirmation": True,
                        "confirm_value": row[0],
                        "spawns": guard["refs"],
                        "message": f"'{row[0]}' is used by {len(guard['refs'])} "
                                   f"spawn pool entr(y/ies)",
                    })
                if confirm != row[0]:
                    raise Invalid([{
                        "field": "confirm", "code": "mismatch",
                        "message": f"Type the asset name '{row[0]}' exactly "
                                   f"to drop the spawn entries"}])
                floorplans.drop_spawn_refs(cur, "asset", asset_id)
                spawn_subs = guard["subtabs"]
            cur.execute("SELECT path, original_path FROM files WHERE asset_id <> %s",
                        (asset_id,))
            exclude = {x for r in cur.fetchall() for x in r if x}
            cur.execute("DELETE FROM files WHERE asset_id = %s", (asset_id,))
            cur.execute("DELETE FROM assets WHERE id = %s", (asset_id,))
        paths = fsstore.asset_paths(row[2], row[1], row[0], other_tracked=exclude)
    trashed = fsstore.trash_paths(paths, f"{row[1]}-{row[0]}")
    manifests.sync_subtab(str(row[3]))
    manifests.sync_subtabs(spawn_subs)
    return {"ok": True, "library_trashed_to": str(trashed) if trashed else None}


@router.post("/api/assets/move")
def move_asset(body: MoveBody, request: Request):
    scopes.require_request(request, scopes.tab_of_asset(body.asset_id), "edit")
    scopes.require_request(request, scopes.tab_of_subtab(body.target_subtab_id), "edit")
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT a.id, a.name, a.subtab_id FROM assets a WHERE a.id = %s FOR UPDATE OF a""",
                (body.asset_id,),
            )
            asset = cur.fetchone()
            if not asset:
                raise Conflict("asset not found")
            old_ctx = _subtab_ctx(conn, asset[2])
            tgt = _subtab_ctx(conn, body.target_subtab_id)
            if not tgt:
                raise Conflict("target subtab not found")
            xact_lock(conn, f"subtab:{tgt['tab_name']}/{tgt['name']}")
            cur.execute(
                "SELECT 1 FROM assets WHERE subtab_id = %s AND lower(name) = lower(%s) AND id <> %s",
                (body.target_subtab_id, asset[1], body.asset_id),
            )
            if cur.fetchone():
                raise Conflict(
                    f"cannot move: '{asset[1]}' already exists in '{tgt['tab_name']}/{tgt['name']}'")
            cur.execute("SELECT 1 FROM subtabs WHERE id = %s FOR UPDATE", (body.target_subtab_id,))
            result = move_asset_files(conn, cur, body.asset_id, tgt["tab_name"],
                                      old_ctx["name"], tgt["name"], asset[1], asset[1])
            cur.execute(
                """UPDATE assets SET subtab_id = %s,
                          sort_order = COALESCE(
                              (SELECT MAX(sort_order) FROM assets WHERE subtab_id = %s), 0) + 1000,
                          updated_at = now() WHERE id = %s""",
                (body.target_subtab_id, body.target_subtab_id, body.asset_id),
            )
            try:
                if result["source"]:
                    cur.execute("UPDATE assets SET source_path = %s WHERE id = %s",
                                (result["source"], body.asset_id))
                for fid, p, o in result["updates"]:
                    cur.execute(
                        "UPDATE files SET path = %s, original_path = %s, updated_at = now() WHERE id = %s",
                        (p, o, fid))
            except Exception:
                undo_moves(result["moves"])
                raise
    manifests.sync_subtab(str(old_ctx["id"]))
    manifests.sync_subtab(str(tgt["id"]))
    return {"ok": True, "moved_to": f"{tgt['tab_name']}/{tgt['name']}"}


@router.post("/api/subtabs/{subtab_id}/assets/reorder")
def reorder_assets(subtab_id: str, body: ReorderBody, request: Request):
    scopes.require_request(request, scopes.tab_of_subtab(subtab_id), "edit")
    with db.get_conn() as conn, conn.cursor() as cur:
        for i, aid in enumerate(body.ids):
            cur.execute("UPDATE assets SET sort_order = %s WHERE id = %s AND subtab_id = %s",
                        ((i + 1) * 1000, aid, subtab_id))
    manifests.sync_subtab(subtab_id)
    return {"ok": True}

"""/api/tabs — creation makes the default subtab AND the library directories;
renaming moves the directory; deleting trashes it. docs/PLAN.md §4.1."""
import hashlib

import psycopg2
from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel

from .. import auth, checkouts, config, db, floorplans, fsstore, manifests, scopes
from ..deps import (Conflict, Invalid, checked_name, move_asset_files, next_sort,
                    repath_prefix, undo_moves, xact_lock)

router = APIRouter()

KINDS = ("image", "text", "blank", "floorplan")

_TREE_SQL = """
SELECT t.id, t.name, t.kind, t.sort_order, t.notes,
       COALESCE(json_agg(json_build_object(
           'id', s.id, 'name', s.name, 'kind', s.kind,
           'display', s.display, 'sort_order', s.sort_order,
           'asset_count', (SELECT count(*) FROM assets a WHERE a.subtab_id = s.id)
       ) ORDER BY s.sort_order) FILTER (WHERE s.id IS NOT NULL), '[]') AS subtabs
FROM tabs t LEFT JOIN subtabs s ON s.tab_id = t.id
{where}
GROUP BY t.id ORDER BY t.sort_order, t.name
"""


def fetch_tabs(tab_id: str | None = None) -> list[dict]:
    where = "WHERE t.id = %s" if tab_id else ""
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(_TREE_SQL.format(where=where), (tab_id,) if tab_id else ())
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    return rows


class TabIn(BaseModel):
    name: str
    kind: str = "image"  # stored for subtab-kind defaults; tabs are organizational
    entry_fields: list | None = None  # must be None: fields belong to subtabs (PLAN §15)


class TabPatch(BaseModel):
    name: str | None = None
    kind: str | None = None
    notes: str | None = None


class ReorderBody(BaseModel):
    ids: list[str]


class TabDeleteIn(BaseModel):
    confirm: str | None = None


@router.get("/api/tabs")
def list_tabs(request: Request):
    tabs = fetch_tabs()
    visible = scopes.visible_tab_ids(auth.current_user(request))
    if visible is None:
        return tabs
    return [t for t in tabs if str(t["id"]) in visible]


@router.post("/api/tabs", status_code=201)
def create_tab(body: TabIn, request: Request):
    # §41: a new tab exists for everyone, so only all-tabs accounts may add one
    scopes.require_all_request(request)
    if body.kind not in KINDS:
        raise Conflict(f"kind must be one of {KINDS}")
    if body.entry_fields is not None:
        raise Conflict("tabs are organizational; entry_fields moved to subtab "
                       "creation (docs/PLAN.md §15)")
    name = checked_name(body.name, "tab",
                        path_preview=str(config.LIBRARY_ROOT / body.name))
    with db.get_conn() as conn:
        xact_lock(conn, f"tab:{name}")
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM tabs WHERE lower(name) = lower(%s)", (name,))
            if cur.fetchone():
                raise Conflict(f"A tab named '{name}' already exists.")
            sort = next_sort(cur, "tabs", "TRUE", ())
            try:
                cur.execute(
                    "INSERT INTO tabs (name, kind, sort_order) VALUES (%s, %s, %s) RETURNING id",
                    (name, body.kind, sort),
                )
                tab_id = cur.fetchone()[0]
            except psycopg2.errors.UniqueViolation:
                conn.rollback()
                raise Conflict(f"A tab named '{name}' already exists.")
            # no default subtab and no library folders yet (PLAN §15): the
            # empty-tab state offers kind-picked subtab creation, and the
            # subtab route creates <tab>/<sub>/ when it is defined.
    return {"id": tab_id, "name": name, "kind": body.kind,
            "default_subtab_id": None, "entry_type_id": None}


@router.patch("/api/tabs/{tab_id}")
def patch_tab(tab_id: str, body: TabPatch, request: Request):
    scopes.require_request(request, tab_id, "edit")
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT name FROM tabs WHERE id = %s FOR UPDATE", (tab_id,))
            row = cur.fetchone()
            if not row:
                raise Conflict("tab not found")
            old_name = row[0]
            xact_lock(conn, f"tab:{old_name}")
            new_name = old_name
            if body.name is not None:
                new_name = checked_name(body.name, "tab",
                                        path_preview=str(config.LIBRARY_ROOT / body.name / body.name))
                if new_name.lower() != old_name.lower():
                    cur.execute(
                        "SELECT 1 FROM tabs WHERE lower(name) = lower(%s) AND id <> %s",
                        (new_name, tab_id),
                    )
                    if cur.fetchone():
                        raise Conflict(f"A tab named '{new_name}' already exists.")
            if body.kind is not None and body.kind not in KINDS:
                raise Conflict(f"kind must be one of {KINDS}")

            moved = False
            moved_inner = []
            src = fsstore.tab_dir(old_name)
            dst = fsstore.tab_dir(new_name)
            # default subtabs (same name as the tab) follow it on disk too
            cur.execute("SELECT id, name FROM subtabs WHERE tab_id = %s AND lower(name) = lower(%s)",
                        (tab_id, old_name))
            following = cur.fetchall()
            if new_name != old_name and src.exists():
                try:
                    fsstore.move_path(src, dst)
                    moved = True
                    for _sid, sname in following:
                        inner_src, inner_dst = dst / sname, dst / new_name
                        if inner_src.exists():
                            fsstore.move_path(inner_src, inner_dst)
                            moved_inner.append((inner_src, inner_dst))
                except OSError as exc:
                    for s, d in reversed(moved_inner):
                        fsstore.move_path(d, s)
                    if moved:
                        fsstore.move_path(dst, src)
                    raise Conflict(f"rename aborted: {exc}")
            try:
                cur.execute(
                    """UPDATE tabs SET name = %s, kind = COALESCE(%s, kind),
                              notes = COALESCE(%s, notes), updated_at = now()
                       WHERE id = %s""",
                    (new_name, body.kind, body.notes, tab_id),
                )
                # the auto-created default subtab follows the tab name
                cur.execute(
                    "UPDATE subtabs SET name = %s, updated_at = now() WHERE tab_id = %s AND lower(name) = lower(%s)",
                    (new_name, tab_id, old_name),
                )
                if new_name != old_name:
                    repath_prefix(conn, old_name, new_name)  # stored paths follow the move
                    # the default subtab that follows the tab name must repath too
                    for _sid, sname in following:
                        if sname.lower() == old_name.lower():
                            repath_prefix(conn, f"{new_name}/{sname}", f"{new_name}/{new_name}")
            except Exception:
                for s, d in reversed(moved_inner):
                    fsstore.relocate(d.parent, s.parent, [(d, s)])
                if moved:
                    fsstore.move_path(dst, src)
                raise
    if new_name != old_name:
        manifests.sync_tab(tab_id)  # mirrors moved with the folders; rewrite names
    return fetch_tabs(tab_id)[0]


@router.delete("/api/tabs/{tab_id}")
def delete_tab(tab_id: str, request: Request,
               body: TabDeleteIn | None = Body(None)):
    """PLAN §15/§36: a tab is only deletable when it holds no subtabs. Empty
    tabs delete without a confirmation ritual (a stray JSON body is ignored).
    Tab deletion never silently cascades content. §59: a spawn pool entry
    targeting the tab is dropped only after the tab name is typed."""
    scopes.require_request(request, tab_id, "edit")
    spawn_subs: list[str] = []
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT name FROM tabs WHERE id = %s FOR UPDATE", (tab_id,))
            row = cur.fetchone()
            if not row:
                raise Conflict("tab not found")
            name = row[0]
            xact_lock(conn, f"tab:{name}")
            cur.execute(
                "SELECT count(*) FROM subtabs WHERE tab_id = %s", (tab_id,))
            n_subs = cur.fetchone()[0]
            if n_subs:
                raise Conflict(
                    f"tab still has {n_subs} subtab(s); delete them first "
                    "(tabs never cascade-delete content)")
            guard = floorplans.spawn_refs_for(cur, "tab", tab_id)
            if guard["refs"]:
                confirm = ((body.confirm if body else "") or "").strip()
                if not confirm:
                    raise HTTPException(status_code=409, detail={
                        "needs_confirmation": True,
                        "confirm_value": name,
                        "spawns": guard["refs"],
                        "message": f"'{name}' is targeted by {len(guard['refs'])} "
                                   f"spawn pool entr(y/ies)",
                    })
                if confirm != name:
                    raise Invalid([{
                        "field": "confirm", "code": "mismatch",
                        "message": f"Type the tab name '{name}' exactly "
                                   f"to drop the spawn entries"}])
                floorplans.drop_spawn_refs(cur, "tab", tab_id)
                spawn_subs = guard["subtabs"]
            cur.execute(
                """DELETE FROM capability_values WHERE type_id IN
                   (SELECT ct.id FROM capability_types ct
                     JOIN subtabs s ON s.id = ct.owner_subtab_id
                    WHERE s.tab_id = %s)""",
                (tab_id,),
            )  # defensive: no subtabs means none should exist
            cur.execute("DELETE FROM tabs WHERE id = %s", (tab_id,))
    moved_to = fsstore.trash_dir(fsstore.tab_dir(name), f"tab-{name}")
    manifests.sync_subtabs(spawn_subs)
    return {"ok": True, "library_trashed_to": str(moved_to) if moved_to else None}


@router.post("/api/tabs/reorder")
def reorder_tabs(body: ReorderBody, request: Request):
    # order is one global list: scoped accounts keep the order they inherit
    scopes.require_all_request(request)
    with db.get_conn() as conn, conn.cursor() as cur:
        for i, tid in enumerate(body.ids):
            cur.execute("UPDATE tabs SET sort_order = %s, updated_at = now() WHERE id = %s",
                        ((i + 1) * 1000, tid))
    return {"ok": True}


@router.get("/api/counts")
def counts(request: Request):
    """Pixel-weighted progress (M2 metric): an image asset counts done when a
    final file exists; weight = final px, else typed target px, else 1.
    Text/blank kinds get character weighting in M3 — until then the
    meters fall back to with_final ratio for those kinds too. `done`
    counts assets whose done checkbox is on (tab-nav x/y label)."""
    visible = scopes.visible_subtab_ids(auth.current_user(request))
    out = {}
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT s.id::text,
                      count(a.id),
                      count(f.id),
                      count(DISTINCT a.id) FILTER (WHERE a.done),
                      COALESCE(SUM(CASE WHEN f.id IS NOT NULL
                                    THEN GREATEST(f.width*f.height,1) ELSE 0 END), 0),
                      COALESCE(SUM(GREATEST(COALESCE(f.width*f.height,
                                    a.target_w*a.target_h, 1), 1)), 0)
               FROM subtabs s
               LEFT JOIN assets a ON a.subtab_id = s.id
               LEFT JOIN files f ON f.asset_id = a.id AND f.role = 'final'
               GROUP BY s.id""")
        for sid, total, wf, dn, dp, tp in cur.fetchall():
            if visible is not None and sid not in visible:
                continue
            out[sid] = {"total": total, "with_final": wf, "done": dn,
                        "done_px": int(dp), "total_px": int(tp)}
    g = [0, 0, 0, 0, 0]
    for v in out.values():
        g = [g[0] + v["total"], g[1] + v["with_final"], g[2] + v["done"],
             g[3] + v["done_px"], g[4] + v["total_px"]]
    return {"subtabs": out, "global": {"total": g[0], "with_final": g[1],
                                       "done": g[2],
                                       "done_px": g[3], "total_px": g[4]}}


# The SPA's change poll (PLAN §66). A fingerprint, not an event stream: row
# count plus newest updated_at per table, so any create, update or delete
# changes it without a mutation hook to maintain. The tab-scoped tables all
# join tabs as t, so one WHERE scopes them with the caller's tab access.
_REV_SCOPED = (
    ("tabs", "SELECT count(*), coalesce(max(t.updated_at)::text, '') "
             "FROM tabs t WHERE {c}"),
    ("subtabs", "SELECT count(*), coalesce(max(s.updated_at)::text, '') "
                "FROM subtabs s JOIN tabs t ON t.id = s.tab_id WHERE {c}"),
    ("assets", "SELECT count(*), coalesce(max(a.updated_at)::text, '') "
               "FROM assets a JOIN subtabs s ON s.id = a.subtab_id "
               "JOIN tabs t ON t.id = s.tab_id WHERE {c}"),
    ("files", "SELECT count(*), coalesce(max(f.updated_at)::text, '') "
              "FROM files f JOIN assets a ON a.id = f.asset_id "
              "JOIN subtabs s ON s.id = a.subtab_id "
              "JOIN tabs t ON t.id = s.tab_id WHERE {c}"),
    ("capability_values", "SELECT count(*), coalesce(max(cv.updated_at)::text, '') "
                          "FROM capability_values cv "
                          "JOIN assets a ON a.id = cv.asset_id "
                          "JOIN subtabs s ON s.id = a.subtab_id "
                          "JOIN tabs t ON t.id = s.tab_id WHERE {c}"),
    ("floorplans", "SELECT count(*), coalesce(max(fp.updated_at)::text, '') "
                   "FROM floorplans fp JOIN assets a ON a.id = fp.asset_id "
                   "JOIN subtabs s ON s.id = a.subtab_id "
                   "JOIN tabs t ON t.id = s.tab_id WHERE {c}"),
)
_REV_GLOBAL = (
    ("capability_types", "SELECT count(*), coalesce(max(updated_at)::text, '') "
                         "FROM capability_types"),
    ("subtab_templates", "SELECT count(*), coalesce(max(updated_at)::text, '') "
                         "FROM subtab_templates"),
    # vocab_entries has no updated_at: a rename only changes `value`, so the
    # fingerprint hashes the values
    ("vocab_entries", "SELECT count(*), coalesce(md5(string_agg("
                      "vocab || '=' || value, ',' ORDER BY vocab, value)), '') "
                      "FROM vocab_entries"),
)


@router.get("/api/revision")
def revision(request: Request):
    """Opaque fingerprint of the library state for the SPA's change poll
    (PLAN §66). Cheap by design: counts plus timestamps, no payloads, and
    tab-scoped tables honour the account's tab access."""
    visible = scopes.visible_tab_ids(auth.current_user(request))
    cond, params = "TRUE", ()
    if visible is not None:
        cond = "t.id::text = ANY(%s)"
        params = (list(visible),)
    parts = []
    with db.get_conn() as conn, conn.cursor() as cur:
        for key, sql in _REV_SCOPED:
            cur.execute(sql.format(c=cond), params)
            n, ts = cur.fetchone()
            parts.append(f"{key}:{n}:{ts}")
        # checkouts: the asset:user pair, so heartbeats do not churn the poll
        # while a lock merely stays alive
        cur.execute(
            f"""SELECT count(*), coalesce(md5(string_agg(
                    ac.asset_id::text || ':' || ac.user_id::text,
                    ',' ORDER BY ac.asset_id)), '')
                FROM asset_checkouts ac
                JOIN assets a ON a.id = ac.asset_id
                JOIN subtabs s ON s.id = a.subtab_id
                JOIN tabs t ON t.id = s.tab_id
                WHERE ac.heartbeat_at
                        > now() - interval '{checkouts.TTL_SECONDS} seconds'
                  AND {cond}""", params)
        n, h = cur.fetchone()
        parts.append(f"checkouts:{n}:{h}")
        for key, sql in _REV_GLOBAL:
            cur.execute(sql)
            n, ts = cur.fetchone()
            parts.append(f"{key}:{n}:{ts}")
    return {"rev": hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]}

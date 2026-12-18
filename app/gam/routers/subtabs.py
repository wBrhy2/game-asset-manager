"""/api/subtabs — user structure is data + directories. docs/PLAN.md §4.2.
Deleting a non-empty subtab never silently drops assets: mode=reassign moves
them (destination names re-validated), mode=delete trashes the directory.
Either purge needs the subtab name typed exactly (docs/PLAN.md §36)."""
import uuid

import psycopg2
from fastapi import APIRouter, Body, HTTPException, Query, Request
from psycopg2.extras import Json
from pydantic import BaseModel

from .. import capschema, caphooks, config, db, floorplans, fsstore, manifests, scopes
from ..deps import Conflict, Invalid, checked_name, move_asset_files, next_sort, repath_prefix, xact_lock

router = APIRouter()

KINDS = ("image", "text", "blank", "floorplan")


class SubtabIn(BaseModel):
    name: str
    kind: str | None = None  # prefills from tab when omitted
    entry_fields: list | None = None  # owned schema (None = template or kind preset, PLAN §4.6)
    template_id: str | None = None  # applied at creation only (fields/templates plan)


class SubtabPatch(BaseModel):
    name: str | None = None
    kind: str | None = None
    display: str | None = None
    config: dict | None = None
    entry_fields: list | None = None  # update/create the owned field type


class SubtabDeleteIn(BaseModel):
    confirm: str = ""  # typed subtab name: the purge second confirmation (PLAN §36)


def _names(conn, subtab_id: str) -> tuple[dict | None]:
    with db.dict_cursor(conn) as cur:
        cur.execute(
            """SELECT s.id, s.tab_id, s.name, t.name AS tab_name, s.kind
               FROM subtabs s JOIN tabs t ON t.id = s.tab_id WHERE s.id = %s""",
            (subtab_id,),
        )
        return (cur.fetchone(),)


@router.get("/api/subtabs/{subtab_id}/manifest")
def subtab_manifest(subtab_id: str, request: Request):
    """The library mirror (library/<tab>/<sub>/manifest.json) as the DB sees
    it right now — the recovery record of PLAN §3."""
    scopes.require_request(request, scopes.tab_of_subtab(subtab_id), "view")
    with db.get_conn() as conn:
        payload = manifests.build_subtab(conn, subtab_id)
    if payload is None:
        raise Conflict("subtab not found")
    return payload


@router.post("/api/tabs/{tab_id}/subtabs", status_code=201)
def create_subtab(tab_id: str, body: SubtabIn, request: Request):
    scopes.require_request(request, tab_id, "edit")
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT name, kind FROM tabs WHERE id = %s FOR UPDATE", (tab_id,))
            tab = cur.fetchone()
            if not tab:
                raise Conflict("tab not found")
            tab_name, tab_kind = tab
            xact_lock(conn, f"tab:{tab_name}")
            kind = body.kind or tab_kind
            entry_fields = body.entry_fields
            if body.template_id:
                try:
                    tpl_id = uuid.UUID(body.template_id)
                except ValueError:
                    raise Conflict("template not found")
                cur.execute("SELECT name, kind, field_schema FROM subtab_templates WHERE id = %s",
                            (str(tpl_id),))
                tpl = cur.fetchone()
                if not tpl:
                    raise Conflict("template not found")
                if body.kind is None:
                    kind = tpl[1]
                if entry_fields is None:
                    entry_fields = tpl[2]
            if kind not in KINDS:
                raise Conflict(f"kind must be one of {KINDS}")
            name = checked_name(body.name, "subtab",
                                path_preview=str(config.LIBRARY_ROOT / tab_name / body.name))
            cur.execute(
                "SELECT 1 FROM subtabs WHERE tab_id = %s AND lower(name) = lower(%s)",
                (tab_id, name),
            )
            if cur.fetchone():
                raise Conflict(f"A subtab named '{name}' already exists in tab '{tab_name}'.")
            sort = next_sort(cur, "subtabs", "tab_id = %s", (tab_id,))
            try:
                cur.execute(
                    """INSERT INTO subtabs (tab_id, name, kind, sort_order)
                       VALUES (%s, %s, %s, %s) RETURNING id""",
                    (tab_id, name, kind, sort),
                )
                sub_id = cur.fetchone()[0]
            except psycopg2.errors.UniqueViolation:
                conn.rollback()
                raise Conflict(f"A subtab named '{name}' already exists in tab '{tab_name}'.")
            # schema validation happens before any filesystem side effect
            # (ensure_entry_type is clean-on-raise within this tx)
            entry_type_id = caphooks.ensure_entry_type(
                cur, tab_name, sub_id, name, entry_fields, kind)
            try:
                fsstore.ensure_subtab_tree(fsstore.subtab_dir(tab_name, name))
            except OSError as exc:
                conn.rollback()
                raise Conflict(f"could not create library folders: {exc}")
    manifests.sync_subtab(str(sub_id))  # even an empty subtab must be in the archive
    return {"id": sub_id, "name": name, "kind": kind, "entry_type_id": entry_type_id}


@router.patch("/api/subtabs/{subtab_id}")
def patch_subtab(subtab_id: str, body: SubtabPatch, request: Request):
    scopes.require_request(request, scopes.tab_of_subtab(subtab_id), "edit")
    with db.get_conn() as conn:
        row, = _names(conn, subtab_id)
        if not row:
            raise Conflict("subtab not found")
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM tabs WHERE id = %s FOR UPDATE", (row["tab_id"],))
            xact_lock(conn, f"tab:{row['tab_name']}")
            cur.execute("SELECT 1 FROM subtabs WHERE id = %s FOR UPDATE", (subtab_id,))

            new_name = row["name"]
            if body.name is not None:
                new_name = checked_name(body.name, "subtab",
                                        path_preview=str(config.LIBRARY_ROOT / row["tab_name"] / body.name))
                if new_name.lower() != row["name"].lower():
                    cur.execute(
                        "SELECT 1 FROM subtabs WHERE tab_id = %s AND lower(name) = lower(%s) AND id <> %s",
                        (row["tab_id"], new_name, subtab_id),
                    )
                    if cur.fetchone():
                        raise Conflict(f"A subtab named '{new_name}' already exists in this tab.")
            if body.kind is not None and body.kind not in KINDS:
                raise Conflict(f"kind must be one of {KINDS}")
            if body.entry_fields is not None:
                problems = capschema.validate_schema(body.entry_fields)
                if problems:
                    raise Invalid([{"field": "entry_fields", "code": "schema",
                                    "message": p} for p in problems])
            if body.display is not None and body.display not in ("list", "gallery"):
                raise Conflict("display must be list or gallery")

            moved = False
            src = fsstore.subtab_dir(row["tab_name"], row["name"])
            dst = fsstore.subtab_dir(row["tab_name"], new_name)
            if new_name != row["name"] and src.exists():
                try:
                    fsstore.move_path(src, dst)
                    moved = True
                except OSError as exc:
                    raise Conflict(f"rename aborted: {exc}")
            try:
                cfg = Json(body.config) if body.config is not None else None
                cur.execute(
                    """UPDATE subtabs SET name = %s, kind = COALESCE(%s, kind),
                              display = COALESCE(%s, display),
                              config = COALESCE(%s::jsonb, config),
                              updated_at = now() WHERE id = %s""",
                    (new_name, body.kind, body.display, cfg, subtab_id),
                )
                if new_name != row["name"]:
                    repath_prefix(conn, f"{row['tab_name']}/{row['name']}",
                                  f"{row['tab_name']}/{new_name}")
                invalid_instances = []
                if body.entry_fields is not None:
                    owned = caphooks.get_owned_type(cur, subtab_id)
                    if owned:
                        owned_id, cardinality = owned[0], owned[1]
                        cur.execute(
                            """UPDATE capability_types SET field_schema = %s::jsonb,
                                      updated_at = now() WHERE id = %s""",
                            (Json(body.entry_fields), owned_id),
                        )
                    else:
                        eff_kind = body.kind or row["kind"]
                        cardinality = "many" if eff_kind == "blank" else "one"
                        owned_id = caphooks.ensure_entry_type(
                            cur, row["tab_name"], subtab_id, new_name,
                            body.entry_fields, eff_kind)
                    if owned_id and cardinality == "one":
                        # the singleton becomes an always-present field:
                        # backfill every existing asset in the subtab
                        cur.execute("SELECT id FROM assets WHERE subtab_id = %s", (subtab_id,))
                        for (aid,) in cur.fetchall():
                            caphooks.seed_entry_instance(cur, owned_id, body.entry_fields, aid)
                    if owned_id:
                        cur.execute("SELECT id, label, payload FROM capability_values WHERE type_id = %s",
                                    (owned_id,))
                        for vid, label, payload in cur.fetchall():
                            errs = capschema.validate_payload(body.entry_fields, payload)
                            if errs:
                                invalid_instances.append({"value_id": vid, "label": label,
                                                          "errors": errs})
            except Exception:
                if moved:
                    fsstore.move_path(dst, src)
                raise
    manifests.sync_subtab(subtab_id)
    return {"ok": True, "name": new_name,
            **({"invalid_instances": invalid_instances}
               if body.entry_fields is not None else {})}


@router.delete("/api/subtabs/{subtab_id}")
def delete_subtab(subtab_id: str, request: Request,
                  mode: str = Query("delete", pattern="^(delete|reassign)$"),
                  target: str | None = Query(None),
                  body: SubtabDeleteIn | None = Body(None)):
    scopes.require_request(request, scopes.tab_of_subtab(subtab_id), "edit")
    with db.get_conn() as conn:
        row, = _names(conn, subtab_id)
        if not row:
            raise Conflict("subtab not found")
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM tabs WHERE id = %s FOR UPDATE", (row["tab_id"],))
            xact_lock(conn, f"tab:{row['tab_name']}")
            cur.execute("SELECT count(*) FROM assets WHERE subtab_id = %s", (subtab_id,))
            n_assets = cur.fetchone()[0]

            # PLAN §15/§36: content-bearing subtabs need a second explicit
            # confirmation typed as the subtab's name; the purge removes
            # assets + their entries for good (files/rows go via cascade,
            # library dirs to .deleted/). Legacy {"confirmed": true} bodies
            # read as unconfirmed (fail-safe re-409).
            # §59: spawn pool entries pointing at the subtab are part of the
            # same confirmed purge (the popup lists them).
            spawn_guard = floorplans.spawn_refs_for(cur, "subtab", subtab_id)
            if n_assets or spawn_guard["refs"]:
                confirm = ((body.confirm if body else "") or "").strip()
                if not confirm:
                    what = ("the assets move to the target, but their owned "
                            "entries are purged" if mode == "reassign"
                            else "assets, entries, and file records are purged "
                                 "(library folders move to .deleted/)")
                    detail = {
                        "needs_confirmation": True,
                        "assets": n_assets,
                        "mode": mode,
                        "confirm_value": row["name"],
                        "message": (f"'{row['name']}' holds {n_assets} asset(s): {what}"
                                    if n_assets else f"'{row['name']}' is targeted by spawn pools"),
                    }
                    if spawn_guard["refs"]:
                        detail["spawns"] = spawn_guard["refs"]
                        detail["message"] += (f"; {len(spawn_guard['refs'])} spawn pool "
                                              f"entr(y/ies) point at it and are dropped too")
                    raise HTTPException(status_code=409, detail=detail)
                if confirm != row["name"]:
                    raise Invalid([{
                        "field": "confirm", "code": "mismatch",
                        "message": f"Type the subtab name '{row['name']}' "
                                   "exactly to purge it"}])
            if spawn_guard["refs"]:
                floorplans.drop_spawn_refs(cur, "subtab", subtab_id)
            if mode == "delete":
                linked = floorplans.type_names_linking_subtab(cur, subtab_id)
                if linked:
                    raise Conflict(
                        f"assets here are linked from {len(linked)} floorplan object "
                        f"type(s): {', '.join(linked)} - unlink them first, or "
                        f"reassign the assets instead")
            if mode == "reassign":
                if not target:
                    raise Conflict("mode=reassign requires target subtab id")
                cur.execute(
                    "SELECT name FROM subtabs WHERE id = %s AND tab_id = %s FOR UPDATE",
                    (target, row["tab_id"]),
                )
                tgt_row = cur.fetchone()
                if not tgt_row:
                    raise Conflict("target subtab not found in this tab")
                cur.execute(
                    """SELECT lower(a.name) FROM assets a
                       WHERE a.subtab_id = %s AND lower(a.name) IN
                         (SELECT lower(name) FROM assets WHERE subtab_id = %s)""",
                    (subtab_id, target),
                )
                blocked = [r[0] for r in cur.fetchall()]
                if blocked:
                    raise Conflict(
                        f"cannot reassign: names already exist in target: {', '.join(blocked)}")
                # move each asset's files physically into the target subtab tree
                cur.execute("SELECT id, name FROM assets WHERE subtab_id = %s ORDER BY name",
                            (subtab_id,))
                all_updates = []
                for aid, aname in cur.fetchall():
                    result = move_asset_files(conn, cur, aid, row["tab_name"], row["name"],
                                              tgt_row[0], aname, aname)
                    all_updates.extend(result["updates"])
                cur.execute("UPDATE assets SET subtab_id = %s, updated_at = now() WHERE subtab_id = %s",
                            (target, subtab_id))
                for fid, p, o in all_updates:
                    cur.execute(
                        "UPDATE files SET path = %s, original_path = %s, updated_at = now() WHERE id = %s",
                        (p, o, fid))
            # owned-type instances are subtab structure: entries/fields die
            # with the subtab (reassign keeps builtin caps on the moved assets;
            # mode=delete already cascades through the asset path anyway)
            cur.execute(
                """DELETE FROM capability_values WHERE type_id IN
                   (SELECT id FROM capability_types WHERE owner_subtab_id = %s)""",
                (subtab_id,),
            )
            cur.execute("DELETE FROM subtabs WHERE id = %s", (subtab_id,))
    moved_to = fsstore.trash_dir(fsstore.subtab_dir(row["tab_name"], row["name"]),
                                 f"subtab-{row['tab_name']}-{row['name']}")
    if mode == "reassign":
        manifests.sync_subtab(target)  # it absorbed the moved assets
    manifests.sync_subtabs([s for s in spawn_guard["subtabs"] if s != subtab_id])
    return {"ok": True, "assets_deleted" if mode == "delete" else "assets_moved": n_assets,
            "library_trashed_to": str(moved_to) if moved_to else None}

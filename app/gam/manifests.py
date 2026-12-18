"""Library manifest mirror (docs/PLAN.md §3, M6): every subtab folder carries
a `manifest.json` that mirrors its complete DB state — assets, files metadata,
capability payloads, and the definitions of any custom capability types in
use. The DB is an index; these mirrors + the image files are the archive, so
`POST /api/admin/rebuild` can reconstruct everything after data/postgres is
gone.

Schema rules (deliberate):
- No uuids anywhere. Names are the on-disk identity, which is what lets
  §12 suite 8 compare manifests byte-equal before and after a rebuild.
- `synced_at` is the only volatile field; comparisons ignore it.
- Written after every committed mutation, atomically (tmp + os.replace),
  by the API handler that made the change — no background queue, so a
  successful request always means a fresh mirror.
- Write failures never fail the request (the commit is real); they are
  logged and surface as `manifest_stale`/`manifest_missing` findings in
  the integrity audit.
"""
import json
import logging
import time
from pathlib import Path

import psycopg2

from . import db, fsstore, refs
from .uploads import _atomic_write
log = logging.getLogger("gam.manifests")

MANIFEST_VERSION = 1
FILENAME = "manifest.json"


def _path(tab: str, sub: str) -> Path:
    return fsstore.subtab_dir(tab, sub) / FILENAME


def _file_paths(cur, fids) -> dict:
    if not fids:
        return {}
    cur.execute("SELECT id::text AS id, path FROM files WHERE id::text = ANY(%s)",
                (list(fids),))
    return {r["id"]: r["path"] for r in cur.fetchall()}


def _obj_paths(cur, oids) -> dict:
    if not oids:
        return {}
    cur.execute(
        """SELECT id::text AS id, name AS path FROM tabs
            WHERE id::text = ANY(%s)
           UNION ALL
           SELECT s.id::text, t.name || '/' || s.name
             FROM subtabs s JOIN tabs t ON t.id = s.tab_id
            WHERE s.id::text = ANY(%s)
           UNION ALL
           SELECT a.id::text, t.name || '/' || s.name || '/' || a.name
             FROM assets a
             JOIN subtabs s ON s.id = a.subtab_id
             JOIN tabs t ON t.id = s.tab_id
            WHERE a.id::text = ANY(%s)""", (list(oids), list(oids), list(oids)))
    return {r["id"]: r["path"] for r in cur.fetchall()}


def _floorplan_sections(cur, ids: list) -> dict:
    """asset id -> uuid-free floorplan mirror (PLAN §47): dimensions, the
    selected type definitions by name, cells, edges and placements. Linked
    assets and default edges resolve to name paths, never ids."""
    if not ids:
        return {}
    cur.execute(
        """SELECT asset_id::text AS asset, width, height, dt.name AS default_edge
           FROM floorplans f
           LEFT JOIN floorplan_object_types dt ON dt.id = f.default_edge_type_id
           WHERE asset_id = ANY(%s::uuid[])""", (ids,))
    out = {r["asset"]: {"width": r["width"], "height": r["height"],
                        "default_edge": r["default_edge"], "types": [],
                        "cells": [], "edges": [], "placements": [],
                        "portals": [], "spawns": []}
           for r in cur.fetchall()}
    if not out:
        return out
    cur.execute(
        """SELECT fat.asset_id::text AS asset, t.category, t.name, t.color,
                  t.symbol, t.auto_wall, t.passable, t.blocks_movement,
                  t.blocks_sight, t.is_door, dt.name AS default_edge,
                  ltab.name AS link_tab, lsub.name AS link_sub,
                  la.name AS link_asset, t.is_builtin, t.sort_order
           FROM floorplan_asset_types fat
           JOIN floorplan_object_types t ON t.id = fat.type_id
           LEFT JOIN floorplan_object_types dt ON dt.id = t.default_edge_type_id
           LEFT JOIN assets la   ON la.id = t.linked_asset_id
           LEFT JOIN subtabs lsub ON lsub.id = la.subtab_id
           LEFT JOIN tabs ltab   ON ltab.id = lsub.tab_id
           WHERE fat.asset_id = ANY(%s::uuid[])
           ORDER BY 1, t.category, t.sort_order, lower(t.name)""", (ids,))
    for r in cur.fetchall():
        out[r["asset"]]["types"].append({
            "category": r["category"], "name": r["name"], "color": r["color"],
            "symbol": r["symbol"], "auto_wall": r["auto_wall"],
            "passable": r["passable"], "blocks_movement": r["blocks_movement"],
            "blocks_sight": r["blocks_sight"], "is_door": r["is_door"],
            "default_edge": r["default_edge"],
            "linked_asset": (f"{r['link_tab']}/{r['link_sub']}/{r['link_asset']}"
                             if r["link_asset"] else None),
            "is_builtin": r["is_builtin"]})
    cur.execute(
        """SELECT c.asset_id::text AS asset, c.x, c.y, t.name
           FROM floorplan_cells c JOIN floorplan_object_types t ON t.id = c.type_id
           WHERE c.asset_id = ANY(%s::uuid[]) ORDER BY 1, c.y, c.x""", (ids,))
    for r in cur.fetchall():
        out[r["asset"]]["cells"].append([r["x"], r["y"], r["name"]])
    cur.execute(
        """SELECT e.asset_id::text AS asset, e.x1, e.y1, e.x2, e.y2, t.name
           FROM floorplan_edges e JOIN floorplan_object_types t ON t.id = e.type_id
           WHERE e.asset_id = ANY(%s::uuid[]) ORDER BY 1, e.y1, e.x1, e.y2, e.x2""", (ids,))
    for r in cur.fetchall():
        out[r["asset"]]["edges"].append([r["x1"], r["y1"], r["x2"], r["y2"], r["name"]])
    cur.execute(
        """SELECT p.asset_id::text AS asset, t.name, p.x, p.y, p.w, p.h,
                  p.mode, p.sort_order
           FROM floorplan_placements p
           JOIN floorplan_object_types t ON t.id = p.type_id
           WHERE p.asset_id = ANY(%s::uuid[]) ORDER BY 1, p.sort_order, t.name""", (ids,))
    for r in cur.fetchall():
        out[r["asset"]]["placements"].append({
            "type": r["name"], "x": r["x"], "y": r["y"], "w": r["w"],
            "h": r["h"], "mode": r["mode"], "sort_order": r["sort_order"]})
    cur.execute(
        """SELECT p.asset_id::text AS asset, p.name, p.label, p.x, p.y,
                  q.name AS partner, l.color
           FROM floorplan_portals p
           LEFT JOIN floorplan_portal_links l
                  ON l.a_id = p.id OR l.b_id = p.id
           LEFT JOIN floorplan_portals q
                  ON q.id = CASE WHEN l.a_id = p.id THEN l.b_id ELSE l.a_id END
           WHERE p.asset_id = ANY(%s::uuid[])
           ORDER BY 1, lower(p.name)""", (ids,))
    for r in cur.fetchall():
        out[r["asset"]]["portals"].append({
            "name": r["name"], "label": r["label"], "x": r["x"], "y": r["y"],
            "link": r["partner"], "color": r["color"]})
    # spawns: mechanism refs swap to name paths exactly like capability
    # payloads, pool targets resolve through their FK to one obj_path
    cur.execute(
        """SELECT id::text AS id, asset_id::text AS asset, tag, x, y,
                  trigger_kind, trigger_key, spawn_count, max_active,
                  cooldown_sec, mechanism
           FROM floorplan_spawns WHERE asset_id = ANY(%s::uuid[])
           ORDER BY asset_id, sort_order, lower(tag)""", (ids,))
    spawn_rows = cur.fetchall()
    mechs = [r["mechanism"] for r in spawn_rows if isinstance(r["mechanism"], dict)]
    fpaths = _file_paths(cur, {i for m in mechs for i in refs.collect_file_ids(m)})
    opaths = _obj_paths(cur, {i for m in mechs for i in refs.collect_obj_ids(m)})
    by_spawn = {}
    for r in spawn_rows:
        sp = {"tag": r["tag"], "x": r["x"], "y": r["y"],
              "trigger": {"kind": r["trigger_kind"], "key": r["trigger_key"]},
              "count": r["spawn_count"], "max_active": r["max_active"],
              "cooldown": r["cooldown_sec"],
              "mechanism": refs.obj_ids_to_paths(
                  refs.ids_to_paths(r["mechanism"] or {}, fpaths), opaths),
              "entries": []}
        out[r["asset"]]["spawns"].append(sp)
        by_spawn[r["id"]] = sp
    if by_spawn:
        cur.execute(
            """SELECT e.spawn_id::text AS spawn_id, e.weight,
                      COALESCE(tt.name, st.name, at.name) AS tab_name,
                      COALESCE(ts.name, asub.name) AS subtab_name,
                      aa.name AS asset_name
               FROM floorplan_spawn_entries e
               LEFT JOIN tabs tt      ON tt.id = e.tab_id
               LEFT JOIN subtabs ts   ON ts.id = e.subtab_id
               LEFT JOIN tabs st      ON st.id = ts.tab_id
               LEFT JOIN assets aa    ON aa.id = e.asset_id
               LEFT JOIN subtabs asub ON asub.id = aa.subtab_id
               LEFT JOIN tabs at      ON at.id = asub.tab_id
               WHERE e.spawn_id::text = ANY(%s)
               ORDER BY e.sort_order, e.id""", (list(by_spawn),))
        for r in cur.fetchall():
            path = "/".join(x for x in (r["tab_name"], r["subtab_name"],
                                       r["asset_name"]) if x)
            by_spawn[r["spawn_id"]]["entries"].append(
                {"target": {"obj_path": path}, "weight": r["weight"]})
    return out


def build_subtab(conn, subtab_id: str) -> dict | None:
    """Full mirror payload for one subtab, straight from the DB."""
    with db.dict_cursor(conn) as cur:
        cur.execute(
            """SELECT s.id, s.name, s.kind, s.display, s.config,
                      t.name AS tab
               FROM subtabs s JOIN tabs t ON t.id = s.tab_id
               WHERE s.id = %s""", (subtab_id,))
        sub = cur.fetchone()
        if not sub:
            return None
        cur.execute(
            """SELECT a.id, a.name, a.description, a.done, a.target_w,
                      a.target_h, a.sort_order, a.source_path
               FROM assets a WHERE a.subtab_id = %s
               ORDER BY a.sort_order, a.name""", (subtab_id,))
        assets = [dict(r) for r in cur.fetchall()]
        ids = [a["id"] for a in assets]
        files_by, caps_by = {}, {}
        if ids:
            cur.execute(
                """SELECT asset_id, role, ordinal, path, original_path, ext,
                          width, height, bytes, sha256, approved
                   FROM files WHERE asset_id = ANY(%s::uuid[])
                   ORDER BY asset_id, role, ordinal""", (ids,))
            for f in cur.fetchall():
                files_by.setdefault(f.pop("asset_id"), []).append(dict(f))
            cur.execute(
                """SELECT asset_id, cv.label, cv.payload, cv.approved,
                          cv.sort_order, ct.name AS type_name, ct.builtin_key
                   FROM capability_values cv
                   JOIN capability_types ct ON ct.id = cv.type_id
                   WHERE cv.asset_id = ANY(%s::uuid[])
                   ORDER BY cv.asset_id, cv.sort_order""", (ids,))
            for c in cur.fetchall():
                caps_by.setdefault(c.pop("asset_id"), []).append(dict(c))
        # file_ref payloads carry {"file_id": uuid}; mirrors must be
        # uuid-free (no-uuid rule, rebuild byte-equality), so the shape is
        # swapped to the referenced file's library path (PLAN §22). Same
        # trick for obj_ref -> the object's name path (PLAN §30).
        fids = {i for caps in caps_by.values() for c in caps
                for i in refs.collect_file_ids(c.get("payload") or {})}
        fpaths = _file_paths(cur, fids)
        oids = {i for caps in caps_by.values() for c in caps
                for i in refs.collect_obj_ids(c.get("payload") or {})}
        opaths = _obj_paths(cur, oids)
        for caps in caps_by.values():
            for c in caps:
                c["payload"] = refs.ids_to_paths(c["payload"], fpaths)
                c["payload"] = refs.obj_ids_to_paths(c["payload"], opaths)
        # custom type definitions for every type used here, plus this
        # subtab's own entry type even with zero instances; built-ins are
        # reseeded by migrations, so they are referenced, never mirrored
        cur.execute(
            """SELECT DISTINCT ON (ct.name) ct.name, ct.builtin_key,
                      ct.cardinality, ct.field_schema, ct.runner,
                      ct.output_kind, ct.shows_on,
                      COALESCE(ct.owner_subtab_id = %s, false) AS owned
               FROM capability_types ct
               WHERE ct.builtin_key IS NULL
                 AND (ct.owner_subtab_id = %s
                      OR ct.id IN (SELECT type_id FROM capability_values
                                   WHERE asset_id = ANY(%s::uuid[])))
               ORDER BY ct.name, ct.updated_at DESC""",
            (subtab_id, subtab_id, ids or []))
        types = [dict(r) for r in cur.fetchall()]
        fp_by = _floorplan_sections(cur, ids)

    out = {
        "manifest_version": MANIFEST_VERSION,
        "synced_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "tab": sub["tab"], "subtab": sub["name"],
        "kind": sub["kind"], "display": sub["display"],
        "config": sub["config"] or {},
        "assets": [
            {"name": a["name"], "description": a["description"],
             "done": a["done"], "target_w": a["target_w"],
             "target_h": a["target_h"], "sort_order": a["sort_order"],
             "files": files_by.get(a["id"], []),
             "capabilities": caps_by.get(a["id"], []),
             # only when set: pre-§53 manifests keep matching byte-for-byte
             **({"source_path": a["source_path"]} if a["source_path"] else {}),
             **({"floorplan": fp_by[str(a["id"])]}
                if str(a["id"]) in fp_by else {})}
            for a in assets
        ],
        "types": types,
    }
    return out


def _write(sub: dict) -> bool:
    body = json.dumps(sub, indent=2, sort_keys=True, default=str) + "\n"
    target = _path(sub["tab"], sub["subtab"])
    try:
        _atomic_write(target, body.encode())
        return True
    except OSError as exc:
        # the DB commit stands; the audit will report the mirror gap
        log.error("manifest write failed for %s/%s: %s",
                  sub["tab"], sub["subtab"], exc)
        return False


def sync_subtab(subtab_id: str) -> bool:
    """Rebuild one subtab's mirror from the DB and write it. False when the
    subtab no longer exists or the write failed."""
    try:
        with db.get_conn() as conn:
            sub = build_subtab(conn, subtab_id)
    except psycopg2.Error as exc:
        log.error("manifest read failed for %s: %s", subtab_id, exc)
        return False
    return bool(sub) and _write(sub)


def sync_for_asset(asset_id: str) -> bool:
    """Sync the subtab that owns an asset (files/caps/adopt handlers know
    only the asset)."""
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT subtab_id FROM assets WHERE id = %s",
                        (asset_id,))
            row = cur.fetchone()
    except psycopg2.Error as exc:
        log.error("manifest asset lookup failed for %s: %s", asset_id, exc)
        return False
    return sync_subtab(str(row[0])) if row else False


def sync_tab(tab_id: str) -> int:
    """Re-mirror every subtab under a tab (rename cascade)."""
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM subtabs WHERE tab_id = %s ORDER BY name",
                    (tab_id,))
        ids = [str(r[0]) for r in cur.fetchall()]
    return sum(1 for sid in ids if sync_subtab(sid))


def sync_subtabs(subtab_ids: list[str]) -> int:
    return sum(1 for sid in dict.fromkeys(str(s) for s in subtab_ids)
               if sync_subtab(sid))


def affected_subtabs_for_type(conn, type_id: str) -> list[str]:
    """Subtabs whose mirrors embed a capability type's definition: every
    subtab holding an instance, plus the owning subtab if it is an entry
    type. Call BEFORE the type edit commits, use AFTER it."""
    with db.dict_cursor(conn) as cur:
        cur.execute(
            """SELECT DISTINCT a.subtab_id::text AS id
               FROM capability_values cv JOIN assets a ON a.id = cv.asset_id
               WHERE cv.type_id = %s""", (type_id,))
        ids = [r["id"] for r in cur.fetchall()]
        cur.execute("SELECT owner_subtab_id::text FROM capability_types "
                    "WHERE id = %s", (type_id,))
        row = cur.fetchone()
        if row and row["owner_subtab_id"]:
            ids.append(row["owner_subtab_id"])
    return ids


def sync_all() -> dict:
    """Re-mirror every subtab: adopts pre-M6 libraries, repairs gaps left by
    write failures. Also sweeps mirror folders that no longer map to any
    subtab (their manifest rides along in .deleted/ when trash_dirs run)."""
    synced, failed = 0, []
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute("SELECT s.id::text AS id FROM subtabs s ORDER BY s.id")
        rows = cur.fetchall()
    for r in rows:
        if sync_subtab(r["id"]):
            synced += 1
        else:
            failed.append(r["id"])
    return {"subtabs": len(rows), "synced": synced, "failed": failed}

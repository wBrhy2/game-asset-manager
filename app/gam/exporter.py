"""Export pipeline (docs/PLAN.md §7): preflight -> staging -> diff -> swap.
Safety DNA lifted from the lightspeed json_export: atomic writes, archives for
everything replaced, divergence guard against hand-edits in the output tree,
and a manifest that is the record of exactly what was written.

Output layout:
  assets/<tab>/<sub>/<name>.<ext>    finals, resized to typed target when set
  refs/<tab>/<sub>/<name>/<file>     optional (-- include_refs)
  previews/<tab>/<sub>/<file>        optional (-- include_previews)
  text/<tab>/<sub>/<name>.json       text bodies + blank-subtab entries +
                                     owned field payloads (any kind)
  animations.json                    approved strips+clips registry
  godot/gam_<name>.gd                shipped loader scripts (emit_godot_*)
  db-dump.json                       optional full relational dump
  manifest.json                      machine record of the run
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import time
import zipfile
from pathlib import Path

from PIL import Image

from . import config, db, fsstore, refs, validation
from . import codes, sources

MANIFEST_VERSION = 1
DEFAULT_OPTIONS = {
    "resize": True, "resample": "nearest",
    "include_refs": False, "include_previews": False,
    "emit_text": True, "emit_animations": True, "emit_floorplans": True,
    "emit_godot_animations": True, "emit_godot_text": True,
    "emit_godot_events": True, "emit_godot_floorplan": True,
    "emit_codes": True, "emit_godot_codes": True,
    "emit_db_dump": False, "strict_finals": False, "prune": False,
    "respect_hand_edits": True, "keep_package": False,
}
RESAMPLES = {"nearest": Image.NEAREST, "lanczos": Image.LANCZOS,
             "bilinear": Image.BILINEAR}


def validate_options(options: dict | None) -> list[dict]:
    """Strict export options (PLAN §24): unknown keys and bad values reject
    instead of being silently stored/coerced, so MCP and REST cannot drift
    from what the exporter will actually honour."""
    errs: list[dict] = []
    for k, v in (options or {}).items():
        if k not in DEFAULT_OPTIONS:
            errs.append({"field": "options", "code": "unknown_option",
                         "message": f"unknown export option '{k}'"})
        elif k == "resample":
            if v not in RESAMPLES:
                errs.append({"field": "options", "code": "bad_option",
                             "message": "resample must be nearest|lanczos|bilinear"})
        elif isinstance(DEFAULT_OPTIONS[k], bool) and not isinstance(v, bool):
            errs.append({"field": "options", "code": "bad_option",
                         "message": f"option '{k}' must be true/false"})
    return errs


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _floorplan_scope(cur, ids: list) -> dict:
    """asset id -> floorplan content with real type ids (PLAN §47), keyed by
    text so the export builder can resolve links to name locators."""
    if not ids:
        return {}
    cur.execute(
        """SELECT f.asset_id::text AS asset, f.width, f.height,
                  f.default_edge_type_id::text AS default_edge_id,
                  dt.name AS default_edge
           FROM floorplans f
           LEFT JOIN floorplan_object_types dt ON dt.id = f.default_edge_type_id
           WHERE f.asset_id = ANY(%s::uuid[])""", (ids,))
    out = {r["asset"]: {"width": r["width"], "height": r["height"],
                        "default_edge_id": r["default_edge_id"],
                        "default_edge": r["default_edge"], "types": [],
                        "cells": [], "edges": [], "placements": [],
                        "portals": [], "spawns": []}
           for r in cur.fetchall()}
    if not out:
        return out
    cur.execute(
        """SELECT fat.asset_id::text AS asset, t.id::text AS type_id,
                  t.category, t.name, t.color, t.symbol, t.auto_wall,
                  t.passable, t.blocks_movement, t.blocks_sight, t.is_door,
                  dt.name AS default_edge, t.linked_asset_id::text AS linked
           FROM floorplan_asset_types fat
           JOIN floorplan_object_types t ON t.id = fat.type_id
           LEFT JOIN floorplan_object_types dt ON dt.id = t.default_edge_type_id
           WHERE fat.asset_id = ANY(%s::uuid[])
           ORDER BY 1, t.category, t.sort_order, lower(t.name)""", (ids,))
    for r in cur.fetchall():
        out[r["asset"]]["types"].append(dict(r))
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
                  q.name AS partner, l.color,
                  pt.name AS ptab, ps.name AS psub, pa.name AS passet
           FROM floorplan_portals p
           LEFT JOIN floorplan_portal_links l
                  ON l.a_id = p.id OR l.b_id = p.id
           LEFT JOIN floorplan_portals q
                  ON q.id = CASE WHEN l.a_id = p.id THEN l.b_id ELSE l.a_id END
           LEFT JOIN assets pa ON pa.id = q.asset_id
           LEFT JOIN subtabs ps ON ps.id = pa.subtab_id
           LEFT JOIN tabs pt ON pt.id = ps.tab_id
           WHERE p.asset_id = ANY(%s::uuid[])
           ORDER BY 1, lower(p.name)""", (ids,))
    for r in cur.fetchall():
        out[r["asset"]]["portals"].append({
            "name": r["name"], "label": r["label"], "x": r["x"], "y": r["y"],
            "color": r["color"],
            "partner": ({"name": r["partner"], "tab": r["ptab"],
                         "subtab": r["psub"], "asset": r["passet"]}
                        if r["partner"] else None)})
    cur.execute(
        """SELECT id::text, asset_id::text, tag, x, y, trigger_kind,
                  trigger_key, spawn_count, max_active, cooldown_sec, mechanism
           FROM floorplan_spawns WHERE asset_id = ANY(%s::uuid[])
           ORDER BY asset_id, sort_order, lower(tag)""", (ids,))
    by_spawn = {}
    for r in cur.fetchall():
        sp = {"id": r["id"], "tag": r["tag"], "x": r["x"], "y": r["y"],
              "trigger": {"kind": r["trigger_kind"], "key": r["trigger_key"]},
              "count": r["spawn_count"], "max_active": r["max_active"],
              "cooldown": r["cooldown_sec"],
              "mechanism": r["mechanism"] or {}, "entries": []}
        out[r["asset_id"]]["spawns"].append(sp)
        by_spawn[r["id"]] = sp
    if by_spawn:
        cur.execute(
            """SELECT spawn_id::text, weight, tab_id::text, subtab_id::text,
                      asset_id::text
               FROM floorplan_spawn_entries
               WHERE spawn_id::text = ANY(%s)
               ORDER BY sort_order, id""", (list(by_spawn),))
        for r in cur.fetchall():
            kind = "tab" if r["tab_id"] else ("subtab" if r["subtab_id"] else "asset")
            by_spawn[r["spawn_id"]]["entries"].append(
                {"kind": kind,
                 "id": r["tab_id"] or r["subtab_id"] or r["asset_id"],
                 "weight": r["weight"]})
    return out


def load_scope(scope: dict) -> list[dict]:
    """tabs -> subtabs -> assets with files + caps + floorplans, filtered by scope."""
    tab_ids = scope.get("tab_ids") or []
    sub_ids = scope.get("subtab_ids") or []
    files_by: dict[str, list] = {}
    caps_by: dict[str, list] = {}
    fp_by: dict[str, dict] = {}
    base_select = """SELECT t.id AS tab_id, t.name AS tab, s.id AS sub_id,
                            s.name AS sub, s.kind, s.display, s.config,
                            a.id AS asset_id, a.name, a.description, a.done,
                            a.target_w, a.target_h, a.source_path
                     FROM tabs t JOIN subtabs s ON s.tab_id = t.id
                     JOIN assets a ON a.subtab_id = s.id
                     {where}
                     ORDER BY t.name, s.sort_order, a.sort_order"""
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        if tab_ids:
            cur.execute(base_select.format(where="WHERE t.id = ANY(%s::uuid[])"), (tab_ids,))
        else:
            cur.execute(base_select.format(where=""))
        rows = [dict(r) for r in cur.fetchall()]
        if sub_ids:
            idset = {str(s) for s in sub_ids}
            rows = [r for r in rows if str(r["sub_id"]) in idset]
        ids = [r["asset_id"] for r in rows]
        if ids:
            cur.execute("""SELECT asset_id, id::text, role, ordinal, path, ext,
                                  width, height, sha256, approved
                           FROM files WHERE asset_id = ANY(%s::uuid[])
                           ORDER BY role, ordinal""", (ids,))
            for f in cur.fetchall():
                files_by.setdefault(f["asset_id"], []).append(dict(f))
            cur.execute("""SELECT cv.asset_id, cv.id::text, cv.label, cv.payload,
                                  cv.approved, ct.name AS type_name, ct.builtin_key,
                                  ct.cardinality, ct.owner_subtab_id::text AS owner_subtab_id
                           FROM capability_values cv
                           JOIN capability_types ct ON ct.id = cv.type_id
                           WHERE cv.asset_id = ANY(%s::uuid[]) ORDER BY cv.sort_order""",
                        (ids,))
            for cp in cur.fetchall():
                caps_by.setdefault(cp["asset_id"], []).append(dict(cp))
            fp_by = _floorplan_scope(cur, ids)

    tabs: dict[str, dict] = {}
    for r in rows:
        t = tabs.setdefault(r["tab"], {"name": r["tab"], "subtabs": {}})
        s = t["subtabs"].setdefault(r["sub"], {"name": r["sub"], "kind": r["kind"],
                                               "display": r["display"],
                                               "config": r["config"] or {}, "assets": []})
        s["assets"].append({**{k: r[k] for k in ("name", "description", "done",
                                                 "target_w", "target_h")},
                            "id": r["asset_id"],
                            "source_path": r["source_path"],
                            "files": files_by.get(r["asset_id"], []),
                            "caps": caps_by.get(r["asset_id"], []),
                            "floorplan": fp_by.get(str(r["asset_id"]))})
    return [t for t in tabs.values()]


def _derive_documents(tabs: list, warnings: list) -> None:
    """An asset whose content is a document (no PNG final) still exports:
    flatten the document once and hang the bytes on the asset, so every
    consumer below reads the same field. The stored document is untouched."""
    for t in tabs:
        for s in t["subtabs"].values():
            for a in s["assets"]:
                rel = a.pop("source_path", None)
                if not rel or any(f["role"] == "final" for f in a["files"]):
                    continue
                try:
                    png, meta = sources.to_png(sources.kind_from_path(rel),
                                               fsstore.resolve(rel).read_bytes())
                except (sources.ConvertError, OSError, ValueError) as exc:
                    warnings.append({
                        "at": f"{t['name']}/{s['name']}/{a['name']}",
                        "code": "document_png",
                        "message": f"the document could not be flattened: {exc}"})
                    continue
                a["derived_png"] = png
                a["derived_size"] = [meta["width"], meta["height"]]


def build_plan(scope: dict, options: dict) -> tuple[dict, list, list]:
    """Returns (plan, errors, warnings). Writes nothing."""
    opts = {**DEFAULT_OPTIONS, **(options or {})}
    errors: list[dict] = []
    warnings: list[dict] = []
    entries: dict[str, dict] = {}   # out_path -> plan entry

    tabs = load_scope(scope)
    _derive_documents(tabs, warnings)
    for t in tabs:
        for s in t["subtabs"].values():
            used: set[str] = set()
            for a in s["assets"]:
                errs = validation.validate_name(a["name"], "asset")
                for e in errs:
                    errors.append({**e, "at": f"{t['name']}/{s['name']}/{a['name']}"})
                fin = next((f for f in a["files"] if f["role"] == "final"), None)
                if fin or a.get("derived_png"):
                    out = f"assets/{t['name']}/{s['name']}/{a['name']}.png"
                    low = out.lower()
                    if low in used:
                        errors.append({"field": "name", "code": "export_collision",
                                       "message": "case-collision at export",
                                       "at": out})
                    used.add(low)
                    target = None
                    if opts["resize"] and a["target_w"] and a["target_h"]:
                        target = [a["target_w"], a["target_h"]]
                    if fin:
                        entries[out] = {"kind": "asset", "source": fin["path"],
                                        "source_sha": fin["sha256"], "target": target,
                                        "resample": opts["resample"],
                                        "approved": fin["approved"],
                                        "native": [fin["width"], fin["height"]]}
                    else:
                        # the document IS the content: flatten at export time,
                        # and treat the rendered result as approved (a document
                        # has no separate review flag)
                        entries[out] = {"kind": "asset", "inline": a["derived_png"],
                                        "source_sha": _sha(a["derived_png"]),
                                        "target": target,
                                        "resample": opts["resample"],
                                        "approved": True,
                                        "native": a["derived_size"]}
                elif s["kind"] == "image":
                    msg = {"at": f"{t['name']}/{s['name']}/{a['name']}",
                           "code": "missing_final", "message": "no final art"}
                    (errors if opts["strict_finals"] else warnings).append(msg)
                if opts["include_refs"]:
                    for f in a["files"]:
                        if f["role"] == "reference":
                            out = (f"refs/{t['name']}/{s['name']}/{a['name']}/"
                                   f"{Path(f['path']).name}")
                            entries[out] = {"kind": "reference", "source": f["path"],
                                            "source_sha": f["sha256"]}
                if opts["include_previews"]:
                    for f in a["files"]:
                        if f["role"] == "preview":
                            out = (f"previews/{t['name']}/{s['name']}/{a['name']}/"
                                   f"{Path(f['path']).name}")
                            entries[out] = {"kind": "preview", "source": f["path"],
                                            "source_sha": f["sha256"]}
                # strip grid self-consistency (PLAN §20): explicit rows must
                # agree with ceil(frames / frames_per_row)
                strip = next((c for c in a["caps"] if c["builtin_key"] == "sprite_strip"
                              and c["approved"]), None)
                if strip:
                    sp = strip["payload"] or {}
                    fc = sp.get("frame_count") or 0
                    fpr = sp.get("frames_per_row") or 0
                    rows = sp.get("rows") or 0
                    if fc and rows and rows != -(-fc // (fpr or fc)):
                        warnings.append({
                            "at": f"{t['name']}/{s['name']}/{a['name']}",
                            "code": "strip_grid",
                            "message": f"strip grid {rows} rows x "
                                       f"{fpr or fc} cols disagrees with {fc} frames"})


    # registries computed over the scoped tree
    reg_bytes = {}
    if opts["emit_animations"]:
        reg_bytes["animations.json"] = build_animations(tabs)
    if opts["emit_text"]:
        for name, data in build_texts(tabs, opts).items():
            reg_bytes[name] = data
    if opts["emit_floorplans"]:
        for name, data in build_floorplans(tabs, opts).items():
            reg_bytes[name] = data
    for name, data in build_codes(opts).items():
        reg_bytes[name] = data
    for name, data in build_loaders(opts).items():
        reg_bytes[name] = data
    if opts["emit_db_dump"]:
        reg_bytes["db-dump.json"] = dump_db()
    for name, data in reg_bytes.items():
        entries[name] = {"kind": "registry", "inline": data,
                         "source_sha": _sha(data)}

    plan = {"entries": entries, "tabs": tabs, "options": opts,
            "scope": scope}
    return plan, errors, warnings


def _clip_payload(p: dict) -> dict:
    """Clip fields with defaults omitted: null/0/"" drop out, and `loop`
    appears only as explicit false (the registry default is looping).
    A plain falsy filter would erase `loop: false` itself (PLAN §20)."""
    out = {}
    for k, v in (p or {}).items():
        if k == "loop":
            if v is False:
                out["loop"] = False
            continue
        if v not in (None, 0, False, ""):
            out[k] = v
    return out


def build_animations(tabs) -> bytes:
    out: dict = {}
    for t in tabs:
        for s in t["subtabs"].values():
            for a in s["assets"]:
                strip = next((c for c in a["caps"] if c["builtin_key"] == "sprite_strip"
                              and c["approved"]), None)
                if not strip:
                    continue
                fin = next((f for f in a["files"] if f["role"] == "final"), None)
                if not fin and not a.get("derived_png"):
                    continue
                sp = strip["payload"]
                rec = {"src": f"assets/{t['name']}/{s['name']}/{a['name']}.png",
                       "frames": sp.get("frame_count"),
                       "frame_w": (sp.get("frame_size") or {}).get("w"),
                       "frame_h": (sp.get("frame_size") or {}).get("h")}
                for k, outk in (("offset_x", "sheet_offset_x"), ("offset_y", "sheet_offset_y"),
                                ("pad_x", "frame_padding_x"), ("pad_y", "frame_padding_y"),
                                ("frames_per_row", "frames_per_row"),
                                ("rows", "rows"),
                                ("standby_frame", "standby"),
                                ("play_direction", "play_direction")):
                    if sp.get(k) not in (None, 0, ""):
                        rec[outk] = sp[k]
                if sp.get("loop") is False:      # registry default: loop
                    rec["loop"] = False
                clips = {}
                for c in a["caps"]:
                    if c["builtin_key"] == "animation_clip" and c["approved"]:
                        clips[c["label"] or "clip"] = _clip_payload(c["payload"])
                if clips:
                    rec["clips"] = clips
                out[f"{t['name']}/{s['name']}/{a['name']}"] = rec
    return json.dumps(out, indent=2, sort_keys=True).encode()


def _fref_locators(tabs, opts: dict, extra_ids=()) -> dict:
    """file_id -> game-readable locator (PLAN §22): the typed names are the
    identity a game consumes, 'file' is the export-tree path when the
    referenced row is (or would be) part of the output set."""
    locs = {}
    for t in tabs:
        tn = t["name"]
        for s in t["subtabs"].values():
            sn = s["name"]
            for a in s["assets"]:
                an = a["name"]
                for f in a.get("files") or []:
                    stem = f["path"].rsplit("/", 1)[-1]
                    if f["role"] == "final":
                        file = f"assets/{tn}/{sn}/{an}.png"
                    elif f["role"] == "reference" and opts.get("include_refs"):
                        file = f"refs/{tn}/{sn}/{an}/{stem}"
                    elif f["role"] == "preview" and opts.get("include_previews"):
                        file = f"previews/{tn}/{sn}/{an}/{stem}"
                    else:
                        file = None
                    locs[str(f["id"])] = {"ref": f"{tn}/{sn}/{an}",
                                          "role": f["role"], "file": file}
    # refs may point at art OUTSIDE the export scope: resolve names anyway
    needed = {i for t in tabs for s in t["subtabs"].values() for a in s["assets"]
              for c in a.get("caps") or []
              for i in refs.collect_file_ids(c["payload"] or {})} | set(extra_ids)
    rest = [i for i in needed if i not in locs]
    if rest:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                """SELECT f.id::text, t.name, s.name, a.name, f.role
                   FROM files f JOIN assets a ON a.id = f.asset_id
                   JOIN subtabs s ON s.id = a.subtab_id
                   JOIN tabs t ON t.id = s.tab_id
                   WHERE f.id::text = ANY(%s)""", (rest,))
            for fid, tn, sn, an, role in cur.fetchall():
                locs[fid] = {"ref": f"{tn}/{sn}/{an}", "role": role, "file": None}
    return locs


def _obj_locators() -> dict:
    """id -> game-facing locator for every tab/subtab/asset (PLAN §30).
    No scope filtering (contrast _fref_locators): the object tables are
    small, and a cross-tab target must resolve its names regardless of
    what is in the export scope. uuid-free by construction."""
    out: dict[str, dict] = {}
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT id::text, name FROM tabs")
        for oid, tab in cur.fetchall():
            out[oid] = {"ref": tab, "kind": "tab", "tab": tab}
        cur.execute("""SELECT s.id::text, t.name, s.name
                       FROM subtabs s JOIN tabs t ON t.id = s.tab_id""")
        for oid, tab, sub in cur.fetchall():
            out[oid] = {"ref": f"{tab}/{sub}", "kind": "subtab",
                        "tab": tab, "subtab": sub}
        cur.execute("""SELECT a.id::text, t.name, s.name, a.name
                       FROM assets a JOIN subtabs s ON s.id = a.subtab_id
                       JOIN tabs t ON t.id = s.tab_id""")
        for oid, tab, sub, an in cur.fetchall():
            out[oid] = {"ref": f"{tab}/{sub}/{an}", "kind": "asset",
                        "tab": tab, "subtab": sub, "asset": an}
    return out


def build_texts(tabs, opts: dict | None = None) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    locs = _fref_locators(tabs, opts or {})
    olocs = _obj_locators()
    for t in tabs:
        for s in t["subtabs"].values():
            for a in s["assets"]:
                caps: dict = {}
                for c in a["caps"]:
                    if c["builtin_key"] == "tags" and not c["payload"].get("values"):
                        continue  # empty tag lists are noise, not data
                    key = c["builtin_key"] or c["type_name"]
                    body = refs.ids_to_objects(c["payload"], locs)
                    body = refs.obj_ids_to_objects(body, olocs)
                    if c["cardinality"] == "many":
                        caps.setdefault(key, {})[c["label"] or "entry"] = body
                    else:
                        caps[key] = body
                if s["kind"] == "image" and not caps:
                    continue  # image assets join the text tree only with real cap data
                rec = {"name": a["name"], "description": a["description"],
                       "done": a["done"], "capabilities": caps}
                path = f"text/{t['name']}/{s['name']}/{a['name']}.json"
                out[path] = json.dumps(rec, indent=2, sort_keys=True).encode()
    return out


def _asset_locators(tabs) -> dict:
    """asset id -> {ref: 'Tab/Sub/Asset', file: export path|null}. `file` is
    only set for assets inside this export scope that actually wrote a PNG
    (a final, or a flattened document), so a generated importer never points
    at art the run did not write."""
    exported_png = {f"assets/{t['name']}/{s['name']}/{a['name']}.png"
                    for t in tabs for s in t["subtabs"].values() for a in s["assets"]
                    if any(f["role"] == "final" for f in a["files"])
                    or a.get("derived_png")}
    out: dict[str, dict] = {}
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT a.id::text, t.name, s.name, a.name
               FROM assets a JOIN subtabs s ON s.id = a.subtab_id
               JOIN tabs t ON t.id = s.tab_id""")
        for aid, tn, sn, an in cur.fetchall():
            path = f"assets/{tn}/{sn}/{an}.png"
            out[aid] = {"ref": f"{tn}/{sn}/{an}",
                        "file": path if path in exported_png else None}
    return out


LOADER_DIR = Path(__file__).resolve().parent
# option -> (export path, source file in app/gam/). The shipped loaders
# are plain copies of these sources: nothing is generated or templated.
# app/gam/gam_floorplan.gd is the floorplan source of truth; the legacy
# floorplans/gam_floorplan.gd copy (written with the plan JSON) loses its
# class_name line so the global class only ever registers from godot/.
GODOT_LOADERS = {
    "emit_godot_animations": ("godot/gam_animations.gd", "gam_animations.gd"),
    "emit_godot_text": ("godot/gam_text.gd", "gam_text.gd"),
    "emit_godot_events": ("godot/gam_events.gd", "gam_events.gd"),
    "emit_godot_floorplan": ("godot/gam_floorplan.gd", "gam_floorplan.gd"),
    "emit_godot_codes": ("godot/gam_codes.gd", "gam_codes.gd"),
}


def loader_bytes(src: str, strip_class: bool = False) -> bytes:
    """Shipped loader source, optionally without its class_name line."""
    data = (LOADER_DIR / src).read_bytes()
    if strip_class:
        data = b"\n".join(
            ln for ln in data.split(b"\n") if not ln.startswith(b"class_name "))
    return data


def build_loaders(opts: dict) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for opt, (path, src) in GODOT_LOADERS.items():
        if opts[opt]:
            out[path] = loader_bytes(src)
    return out


def build_codes(opts: dict) -> dict[str, bytes]:
    """Per-key-type Godot config files (PLAN §61): the gift catalog plus the
    verification material. Private material never ships - except symmetric
    secrets, which the verifier needs by design (speed bump), and RSA/ECC
    public keys only."""
    if not opts.get("emit_codes"):
        return {}
    out: dict[str, bytes] = {}
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute("""SELECT id, name, scheme, epoch FROM code_key_types
                       ORDER BY lower(name)""")
        types = [dict(r) for r in cur.fetchall()]
        for key in types:
            cur.execute("""SELECT index, label, kind, value, retired
                           FROM code_gifts WHERE key_type_id = %s
                           ORDER BY index""", (key["id"],))
            gifts = [dict(r) for r in cur.fetchall()]
            cur.execute("""SELECT material, public_key, active FROM code_secrets
                           WHERE key_type_id = %s ORDER BY created_at""",
                        (key["id"],))
            secret_rows = [dict(r) for r in cur.fetchall()]
            if not gifts or not any(s["active"] for s in secret_rows):
                continue      # nothing redeemable: write no file
            cfg = codes.godot_config(key, gifts, secret_rows)
            out[f"codes/{key['name']}.json"] = json.dumps(
                cfg, indent=2, sort_keys=True).encode()
    return out


def _rows_rle(cells: list) -> list:
    """[[x, y, type], ...] -> [{y, runs: [[x, length, type], ...]}]."""
    by_y: dict[int, list] = {}
    for x, y, name in cells:
        by_y.setdefault(y, []).append((x, name))
    out = []
    for y in sorted(by_y):
        runs: list = []
        for x, name in sorted(by_y[y]):
            if runs and runs[-1][2] == name and runs[-1][0] + runs[-1][1] == x:
                runs[-1][1] += 1
            else:
                runs.append([x, 1, name])
        out.append({"y": y, "runs": runs})
    return out


def build_floorplans(tabs, opts: dict | None = None) -> dict[str, bytes]:
    """Per-plan JSON plus the ONE generic importer (PLAN §47/§59). No static
    layout code is ever generated: the GDScript reads the JSON at runtime."""
    plans = [(t, s, a) for t in tabs for s in t["subtabs"].values()
             for a in s["assets"] if a.get("floorplan")]
    if not plans:
        return {}
    locs = _asset_locators(tabs)
    olocs = _obj_locators()
    mechs = [sp["mechanism"] for _t, _s, a in plans
             for sp in a["floorplan"]["spawns"]]
    flocs = _fref_locators(tabs, opts or {},
                           extra_ids={i for m in mechs
                                      for i in refs.collect_file_ids(m)})
    # group members for spawn pools: tab/subtab id -> asset locators
    groups: dict[str, list] = {}
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT t.id::text, t.name, s.id::text, s.name, a.id::text, a.name
               FROM tabs t JOIN subtabs s ON s.tab_id = t.id
               JOIN assets a ON a.subtab_id = s.id
               ORDER BY t.name, s.sort_order, a.sort_order""")
        for tid, tn, sid, sn, aid, an in cur.fetchall():
            rec = {"ref": f"{tn}/{sn}/{an}",
                   "file": locs.get(aid, {}).get("file")}
            groups.setdefault(tid, []).append(rec)
            groups.setdefault(sid, []).append(rec)
    out: dict[str, bytes] = {}
    for t, s, a in plans:
        fp = a["floorplan"]
        types: dict = {"cell": {}, "edge": {}, "overlay": {}}
        for tp in fp["types"]:
            rec = {"color": tp["color"],
                   "asset": locs.get(tp["linked"]) if tp["linked"] else None}
            if tp["category"] == "cell":
                rec["auto_wall"] = tp["auto_wall"]
                rec["default_edge"] = tp["default_edge"]
                rec["passable"] = tp["passable"]
            elif tp["category"] == "edge":
                rec["blocks_movement"] = tp["blocks_movement"]
                rec["blocks_sight"] = tp["blocks_sight"]
                rec["is_door"] = tp["is_door"]
            elif tp["category"] == "overlay":
                rec["symbol"] = tp["symbol"]
            types.setdefault(tp["category"], {})[tp["name"]] = rec
        spawns = []
        for sp in fp["spawns"]:
            total = sum(e["weight"] for e in sp["entries"]) or 1
            entries = []
            for e in sp["entries"]:
                ent = {"target": olocs.get(e["id"]) or {"ref": None, "kind": None},
                       "weight": e["weight"],
                       "chance": round(e["weight"] * 100.0 / total, 2)}
                if e["kind"] != "asset":
                    ent["members"] = groups.get(e["id"], [])
                entries.append(ent)
            spawns.append({
                "tag": sp["tag"], "cell": [sp["x"], sp["y"]],
                "trigger": sp["trigger"], "count": sp["count"],
                "max_active": sp["max_active"], "cooldown": sp["cooldown"],
                "mechanism": refs.obj_ids_to_objects(
                    refs.ids_to_objects(sp["mechanism"], flocs), olocs),
                "entries": entries})
        player = next((sp for sp in fp["spawns"]
                       if sp["tag"].strip().lower() == "player"), None)
        doc = {
            "format": "gam-floorplan/3",
            "name": a["name"],
            "width": fp["width"], "height": fp["height"],
            "default_edge": fp["default_edge"],
            # compat: v2 loaders read one player spawn. v3 data is "spawns".
            "spawn": ([player["x"], player["y"]] if player else None),
            "spawns": spawns,
            "types": types,
            "rows": _rows_rle(fp["cells"]),
            "edges": fp["edges"],
            "placements": [{k: p[k] for k in ("type", "x", "y", "w", "h", "mode")}
                           for p in fp["placements"]],
            "portals": [{"name": p["name"], "label": p["label"],
                         "x": p["x"], "y": p["y"],
                         "link": ({**p["partner"], "color": p["color"]}
                                  if p["partner"] else None)}
                        for p in fp["portals"]],
        }
        path = f"floorplans/{t['name']}/{s['name']}/{a['name']}.json"
        out[path] = json.dumps(doc, indent=2, sort_keys=True).encode()
    out["floorplans/gam_floorplan.gd"] = loader_bytes("gam_floorplan.gd",
                                                      strip_class=True)
    return out


def dump_db() -> bytes:
    tables = ["tabs", "subtabs", "assets", "files", "capability_types",
              "capability_values", "approval_events", "vocab_entries",
              "vocab_entry_types",
              "vocab_descriptions", "subtab_templates", "app_settings", "users",
              "user_tab_access", "floorplans", "floorplan_object_types",
              "floorplan_palettes", "floorplan_palette_types",
              "floorplan_asset_types", "floorplan_cells", "floorplan_edges",
              "floorplan_placements", "floorplan_spawns",
              "floorplan_spawn_entries",
              "code_key_types", "code_gifts", "code_secrets", "code_batches",
              "code_issues"]
    data = {"_dumped_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        for tb in tables:
            # users rows are backupped (accounts survive a DB loss) minus the
            # live session token: only the verifier needs to be portable
            cur.execute(f"SELECT to_jsonb(t) - 'created_at' - 'updated_at' "
                        f"- 'sess' AS row FROM {tb} t")
            data[tb] = [r["row"] for r in cur.fetchall()]
    return json.dumps(data, indent=2, sort_keys=True, default=str).encode()


# ---------------------------------------------------------------- swap
# Saved per-run package snapshots live inside output/ so they ride the same
# network drive as the package itself. The leading dot keeps them out of
# every package archive and out of the prune scan.
PACKAGES_DIR = ".packages"


def load_prior_manifest() -> dict | None:
    mp = Path(config.OUTPUT_ROOT) / "manifest.json"
    if mp.is_file():
        try:
            return json.loads(mp.read_text())
        except Exception:
            return None
    return None


def package_files(out_root: Path) -> list[str]:
    """Relative paths of every file in the current export package.

    Root dot-directories (`.staging`, `.archive`, `.packages`) are working
    folders, not part of the package a game consumes."""
    root = Path(out_root)
    if not root.is_dir():
        return []
    found: list[str] = []
    for base, dirs, names in os.walk(root):
        if Path(base) == root:
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        else:
            dirs.sort()
        for n in sorted(names):
            p = Path(base) / n
            if p.is_file():
                found.append(str(p.relative_to(root)))
    return found


def write_package_zip(dest: Path, out_root: Path, files: list[str],
                      heartbeat=None) -> int:
    """Write a zip of the given package files to dest (tmp file, then one
    atomic replace). Returns the archive size in bytes."""
    root, dest = Path(out_root), Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED,
                             allowZip64=True, compresslevel=1) as z:
            for rel in files:
                z.write(root / rel, arcname=rel)
                if heartbeat:
                    heartbeat()
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            tmp.unlink()
    return dest.stat().st_size


def diff_plan(plan: dict, prior: dict | None) -> dict:
    entries = plan["entries"]
    prior_files = {f["path"]: f for f in (prior or {}).get("files", [])}
    added, changed, removed = [], [], []
    for out, e in entries.items():
        pr = prior_files.get(out)
        if pr is None:
            added.append(out)
        elif (pr.get("source_sha") != e["source_sha"]
              or pr.get("target") != e.get("target")):
            changed.append(out)
    for out in prior_files:
        if out not in entries:
            removed.append(out)
    return {"added": sorted(added), "changed": sorted(changed),
            "removed": sorted(removed)}


def write_asset_file(entry: dict, staging: Path, out_rel: str) -> bytes:
    if entry.get("inline") is not None:
        data = entry["inline"]  # derived content (a flattened document)
    else:
        data = fsstore.resolve(entry["source"]).read_bytes()
    if entry.get("target"):
        with Image.open(io.BytesIO(data)) as img:
            fmt = img.format
            conv = img.convert("RGBA") if img.mode not in ("RGB", "RGBA", "L", "P") else img
            resized = conv.resize(tuple(entry["target"]),
                                  RESAMPLES.get(entry.get("resample", "nearest"), Image.NEAREST))
        buf = io.BytesIO()
        resized.save(buf, "PNG", optimize=True)
        data = buf.getvalue()
    dst = staging / out_rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    return data


def _disk_output_paths(out_root: Path) -> set[str]:
    """Every exported relative path currently on disk (excluding archives and
    staging), so prune can find stale files even when an older manifest lost
    sight of them."""
    found: set[str] = set()
    for bucket in ("assets", "refs", "previews", "text", "floorplans", "godot",
                   "codes"):
        base = out_root / bucket
        if not base.is_dir():
            continue
        for p in base.rglob("*"):
            if p.is_file():
                found.add(str(p.relative_to(out_root)))
    for reg in ("animations.json", "db-dump.json"):
        if (out_root / reg).is_file():
            found.add(reg)
    return found


def run_export(payload: dict, heartbeat=None) -> tuple[bool, str, dict]:
    """Executes the full pipeline. Called by the worker (job kind=export)."""
    scope, options = payload.get("scope", {}), payload.get("options", {})
    plan, errors, warnings = build_plan(scope, options)
    if errors:
        return False, "preflight failed:\n" + "\n".join(
            f"  {e['at'] if 'at' in e else ''}: {e['message']}" for e in errors), {}
    if heartbeat:
        heartbeat()

    out_root = Path(config.OUTPUT_ROOT)
    stamp = int(time.time())
    staging = out_root / ".staging" / str(stamp)
    staging.mkdir(parents=True, exist_ok=True)
    log: list[str] = []
    written: list[dict] = []

    try:
        for out_rel, e in plan["entries"].items():
            if e["kind"] == "registry":
                dst = staging / out_rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(e["inline"])
                out_sha = _sha(e["inline"])
            else:
                data = write_asset_file(e, staging, out_rel)
                out_sha = _sha(data)
            written.append({"path": out_rel, "kind": e["kind"],
                            "source_sha": e["source_sha"], "output_sha": out_sha,
                            "target": e.get("target"), "approved": e.get("approved"),
                            "native": e.get("native")})
            if heartbeat:
                heartbeat()

        manifest = {"export": {"version": MANIFEST_VERSION, "stamp": stamp,
                               "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                               "options": plan["options"]},
                    "files": sorted(written, key=lambda w: w["path"]),
                    "tabs": plan["tabs"]}
        (staging / "manifest.json").write_bytes(
            json.dumps(manifest, indent=2, sort_keys=True, default=str).encode())

        prior = load_prior_manifest()
        d = diff_plan(plan, prior)
        d["removed"] = sorted(set(d["removed"])
                              | (_disk_output_paths(out_root) - set(plan["entries"])))
        respect = plan["options"]["respect_hand_edits"]
        prior_files = {f["path"]: f for f in (prior or {}).get("files", [])}
        archive = out_root / ".archive" / str(stamp)
        conflicts: list[str] = []
        archived: list[str] = []

        all_out_paths = [w["path"] for w in written] + ["manifest.json"]
        for rel in all_out_paths:
            staged = staging / rel
            target = out_root / rel
            if target.exists() and rel != "manifest.json":
                cur_sha = _sha(target.read_bytes())
                rec = prior_files.get(rel)
                if rec and cur_sha != rec.get("output_sha") and respect:
                    conflicts.append(rel)
                    continue
                if cur_sha != (rec or {}).get("output_sha", cur_sha):
                    archive_path = archive / rel
                    archive_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(target), str(archive_path))
                    archived.append(rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staged, target)

        removed_pruned = []
        if plan["options"]["prune"]:
            for rel in d["removed"]:
                stale = out_root / rel
                if stale.is_file():
                    ap = archive / rel
                    ap.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(stale), str(ap))
                    removed_pruned.append(rel)

        # opt-in: snapshot the swapped package as a downloadable zip. The
        # archive rides output/.packages/ so it also lands on the same drive.
        package = None
        if plan["options"].get("keep_package"):
            run_id = payload.get("run_id")
            if not run_id:
                warnings.append({"at": "package",
                                 "message": "package skipped: no run id"})
            else:
                try:
                    dest = out_root / PACKAGES_DIR / f"run-{run_id}.zip"
                    size = write_package_zip(dest, out_root,
                                             package_files(out_root),
                                             heartbeat=heartbeat)
                    package = {"path": f"{PACKAGES_DIR}/{dest.name}",
                               "bytes": size}
                except OSError as exc:
                    warnings.append({"at": "package",
                                     "message": f"package archive failed: {exc}"})

        summary = {"written": len(written), "added": len(d["added"]),
                   "changed": len(d["changed"]), "conflicts": conflicts,
                   "archived": archived, "pruned": removed_pruned,
                   "warnings": warnings, "output": str(out_root),
                   "package": package}
        return True, "\n".join(log[-20:]), summary
    finally:
        shutil.rmtree(staging, ignore_errors=True)

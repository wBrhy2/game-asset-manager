"""Floorplan model + the ONE validation path (docs/PLAN.md §47/§59).

The object library is global. Palettes are named groupings that borrow library
types. A floorplan asset selects the types its editor uses and stores three
layers: cells (one type per cell, absence = void), edges (one object per cell
border) and placements (in-cell overlays, at most four covering any cell).

Spawn points are tagged rows with a cell, a trigger, a runtime envelope and a
weighted pool of tab/subtab/asset targets. Their `mechanism` is an Event flow
payload, validated against the Event builtin schema through the same shared
payload path as capability values.

Everything here is shared by the routers, the manifest mirror and rebuild, so
the aggregate save, MCP and disk adoption cannot drift apart.
"""
import json
import re
import unicodedata

from psycopg2.extras import Json

from . import db, payloads
from .deps import Conflict, Invalid

CATEGORIES = ("cell", "edge", "overlay")
MODES = ("single", "many", "large")
MAX_OVERLAYS = 4
PORTAL_LABEL_MAX = 200
PORTAL_DEFAULT_COLOR = "#c58af9"
DEFAULT_MAX_DIM = 250
HARD_MAX_DIM = 1000       # absolute server bound behind the editable setting
NAME_MAX = 64
SYMBOL_MAX = 8
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")
MAX_DIM_KEY = "floorplan_max_dim"
MAX_ERRORS = 50


# ------------------------------------------------------------------ settings
def max_dim() -> int:
    """Effective floorplan dimension cap: app_settings.floorplan_max_dim,
    default 250. Best effort: /api/meta must answer with the DB down."""
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT value::text FROM app_settings WHERE key = %s",
                        (MAX_DIM_KEY,))
            row = cur.fetchone()
        val = json.loads(row[0]) if row else DEFAULT_MAX_DIM
        if isinstance(val, dict):
            val = val.get("value", DEFAULT_MAX_DIM)
        val = int(val)
        return val if 1 <= val <= HARD_MAX_DIM else DEFAULT_MAX_DIM
    except Exception:  # noqa: BLE001 - meta must never fail on this read
        return DEFAULT_MAX_DIM


def validate_max_dim(value) -> list[dict]:
    if isinstance(value, bool) or not isinstance(value, int):
        return [{"field": "floorplan_max_dim", "code": "type",
                 "message": "must be an integer"}]
    if not 1 <= value <= HARD_MAX_DIM:
        return [{"field": "floorplan_max_dim", "code": "range",
                 "message": f"must be between 1 and {HARD_MAX_DIM}"}]
    return []


# --------------------------------------------------------------------- names
def normalize_label(raw) -> str:
    if not isinstance(raw, str):
        return ""
    return unicodedata.normalize("NFC", raw).strip()


def label_errors(raw, field: str = "name") -> list[dict]:
    name = normalize_label(raw)
    if not name:
        return [{"field": field, "code": "empty", "message": "name is required"}]
    if len(name) > NAME_MAX:
        return [{"field": field, "code": "too_long",
                 "message": f"name is at most {NAME_MAX} characters"}]
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        return [{"field": field, "code": "control_chars",
                 "message": "name contains control characters"}]
    return []


def color_errors(raw, field: str = "color") -> list[dict]:
    if not isinstance(raw, str) or not COLOR_RE.match(raw):
        return [{"field": field, "code": "color",
                 "message": "color must be #rrggbb or #rrggbbaa"}]
    return []


def symbol_errors(raw, field: str = "symbol") -> list[dict]:
    sym = normalize_label(raw)
    if len(sym) > SYMBOL_MAX:
        return [{"field": field, "code": "too_long",
                 "message": f"symbol is at most {SYMBOL_MAX} characters"}]
    if any(ord(c) < 32 or ord(c) == 127 for c in sym):
        return [{"field": field, "code": "control_chars",
                 "message": "symbol contains control characters"}]
    return []


def _raise(errs: list[dict]) -> None:
    if errs:
        raise Invalid(errs[:MAX_ERRORS])


# ------------------------------------------------- movement semantics (§58)
SEMANTIC_KEYS = ("passable", "blocks_movement", "blocks_sight", "is_door")
SEMANTIC_DEFAULTS = {"passable": True, "blocks_movement": False,
                     "blocks_sight": False, "is_door": False}


def pin_semantics(category: str, flags: dict) -> dict:
    """Category rules for the movement flags, applied on every write path.

    A cell type owns passable, an edge type owns the three blocking flags,
    an in-cell type owns none. Irrelevant fields are pinned to their defaults
    (migration 032 repeats the rule as a table CHECK, this keeps the API
    answer clean instead of a 500 from the constraint)."""
    out = dict(SEMANTIC_DEFAULTS)
    if category == "cell":
        out["passable"] = bool(flags.get("passable", True))
    elif category == "edge":
        for k in ("blocks_movement", "blocks_sight", "is_door"):
            out[k] = bool(flags.get(k, False))
    return out


# ------------------------------------------------------- spawn points (§59)
ENTRY_KINDS = ("tab", "subtab", "asset")
TRIGGER_MAX = 64
KEY_MAX = 200
MAX_POOL_ENTRIES = 200


def spawn_errors(spawns: list[dict], width: int, height: int) -> list[dict]:
    """Per-spawn semantic checks that need no DB: bounds, tag rules,
    duplicates, trigger lengths, the runtime envelope and pool shape.
    Target existence and mechanism schema checks run in save_plan."""
    errs: list[dict] = []
    seen_tags: set[str] = set()
    for i, sp in enumerate(spawns):
        at = f"spawns[{i}]"
        errs += label_errors(sp["tag"], f"{at}.tag")
        key = sp["tag"].strip().lower()
        if key in seen_tags:
            errs.append({"field": f"{at}.tag", "code": "duplicate",
                         "message": f"spawn tag '{sp['tag']}' appears twice"})
        seen_tags.add(key)
        if not (0 <= sp["x"] < width and 0 <= sp["y"] < height):
            errs.append({"field": at, "code": "out_of_bounds",
                         "message": f"spawn '{sp['tag']}' at ({sp['x']},{sp['y']}) "
                                    f"is outside {width}x{height}"})
        if len(sp["trigger"]["kind"]) > TRIGGER_MAX:
            errs.append({"field": f"{at}.trigger", "code": "too_long",
                         "message": f"trigger kind is at most {TRIGGER_MAX} characters"})
        if len(sp["trigger"]["key"]) > KEY_MAX:
            errs.append({"field": f"{at}.trigger.key", "code": "too_long",
                         "message": f"trigger key is at most {KEY_MAX} characters"})
        if sp["count"] < 1:
            errs.append({"field": f"{at}.count", "code": "range",
                         "message": "count must be at least 1"})
        if sp["max_active"] < 0:
            errs.append({"field": f"{at}.max_active", "code": "range",
                         "message": "max active must be 0 or more"})
        if sp["cooldown"] < 0:
            errs.append({"field": f"{at}.cooldown", "code": "range",
                         "message": "cooldown must be 0 or more"})
        if len(sp["entries"]) > MAX_POOL_ENTRIES:
            errs.append({"field": f"{at}.entries", "code": "too_many",
                         "message": f"a pool holds at most {MAX_POOL_ENTRIES} entries"})
        seen_targets: set[tuple] = set()
        for j, e in enumerate(sp["entries"]):
            eat = f"{at}.entries[{j}]"
            if e["weight"] < 1:
                errs.append({"field": f"{eat}.weight", "code": "range",
                             "message": "weight must be at least 1"})
            t = (e["kind"], e["id"])
            if t in seen_targets:
                errs.append({"field": eat, "code": "duplicate",
                             "message": "the same target appears twice in this pool"})
            seen_targets.add(t)
    return errs


# ------------------------------------------------------------------ geometry
def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _parse_cell(raw, i: int) -> tuple | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        return None
    x, y, tid = raw
    if not _is_int(x) or not _is_int(y) or not isinstance(tid, str):
        return None
    return x, y, tid


def _parse_edge(raw, i: int) -> tuple | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 5:
        return None
    x1, y1, x2, y2, tid = raw
    if not all(_is_int(v) for v in (x1, y1, x2, y2)) or not isinstance(tid, str):
        return None
    if (x1, y1) > (x2, y2):
        x1, y1, x2, y2 = x2, y2, x1, y1
    return x1, y1, x2, y2, tid


def _parse_placement(raw, i: int) -> dict | None:
    if not isinstance(raw, dict):
        return None
    out = {"type_id": raw.get("type_id"), "x": raw.get("x"), "y": raw.get("y"),
           "w": raw.get("w", 1), "h": raw.get("h", 1),
           "mode": raw.get("mode", "single"),
           "sort_order": raw.get("sort_order", (i + 1) * 1000)}
    if not isinstance(out["type_id"], str):
        return None
    if not all(_is_int(out[k]) for k in ("x", "y", "w", "h")):
        return None
    if out["mode"] not in MODES:
        return None
    return out


def _parse_portal(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    pid, name = raw.get("id"), raw.get("name")
    x, y = raw.get("x"), raw.get("y")
    if pid is not None and not isinstance(pid, str):
        return None
    if not isinstance(name, str) or not _is_int(x) or not _is_int(y):
        return None
    label = raw.get("label") or ""
    if not isinstance(label, str):
        return None
    return {"id": pid, "name": name, "label": label, "x": x, "y": y}


def _parse_spawn(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    tag, x, y = raw.get("tag"), raw.get("x"), raw.get("y")
    if not isinstance(tag, str) or not _is_int(x) or not _is_int(y):
        return None
    trig = raw.get("trigger") or {}
    if not isinstance(trig, dict):
        return None
    kind, tkey = trig.get("kind", "on_load"), trig.get("key", "")
    if not isinstance(kind, str) or not isinstance(tkey, str):
        return None
    env = {}
    for k, dflt in (("count", 1), ("max_active", 0), ("cooldown", 0)):
        v = raw.get(k, dflt)
        if not _is_int(v):
            return None
        env[k] = v
    mech = raw.get("mechanism", {"segments": []})
    if not isinstance(mech, dict):
        return None
    entries_in = raw.get("entries") or []
    if not isinstance(entries_in, list):
        return None
    entries = []
    for e in entries_in:
        if not isinstance(e, dict):
            return None
        ek, eid, w = e.get("kind"), e.get("id"), e.get("weight", 100)
        if ek not in ENTRY_KINDS or not isinstance(eid, str) or not _is_int(w):
            return None
        entries.append({"kind": ek, "id": eid, "weight": w})
    sid = raw.get("id")
    if sid is not None and not isinstance(sid, str):
        return None
    return {"id": sid, "tag": tag, "x": x, "y": y,
            "trigger": {"kind": kind, "key": tkey}, **env,
            "mechanism": mech, "entries": entries}


def parse_plan(body: dict) -> dict:
    """Normalize the aggregate body. Structural garbage is a 422; semantic
    checks run in validate_geometry against the DB's type categories."""
    errs: list[dict] = []
    width, height = body.get("width", 8), body.get("height", 8)
    revision = body.get("revision", 0)
    if not _is_int(width) or not _is_int(height):
        errs.append({"field": "size", "code": "type", "message": "width/height must be integers"})
    if not _is_int(revision):
        errs.append({"field": "revision", "code": "type", "message": "revision must be an integer"})
    type_ids = body.get("type_ids") or []
    if not isinstance(type_ids, list) or not all(isinstance(t, str) for t in type_ids):
        errs.append({"field": "type_ids", "code": "type", "message": "type_ids must be uuid strings"})
        type_ids = []
    cells_in = body.get("cells") or []
    edges_in = body.get("edges") or []
    placements_in = body.get("placements") or []
    portals_in = body.get("portals") or []
    if not isinstance(cells_in, list) or not isinstance(edges_in, list) \
            or not isinstance(placements_in, list) or not isinstance(portals_in, list):
        errs.append({"field": "_", "code": "type",
                     "message": "cells/edges/placements/portals must be lists"})
    cells, edges, placements, portals = [], [], [], []
    for i, raw in enumerate(cells_in if isinstance(cells_in, list) else []):
        c = _parse_cell(raw, i)
        if c is None:
            errs.append({"field": "cells", "code": "shape",
                         "message": f"cells[{i}] must be [x, y, type_id]"})
        else:
            cells.append(c)
    for i, raw in enumerate(edges_in if isinstance(edges_in, list) else []):
        e = _parse_edge(raw, i)
        if e is None:
            errs.append({"field": "edges", "code": "shape",
                         "message": f"edges[{i}] must be [x1, y1, x2, y2, type_id]"})
        else:
            edges.append(e)
    for i, raw in enumerate(placements_in if isinstance(placements_in, list) else []):
        p = _parse_placement(raw, i)
        if p is None:
            errs.append({"field": "placements", "code": "shape",
                         "message": f"placements[{i}] needs type_id, x, y, w, h, mode"})
        else:
            placements.append(p)
    for i, raw in enumerate(portals_in if isinstance(portals_in, list) else []):
        p = _parse_portal(raw)
        if p is None:
            errs.append({"field": "portals", "code": "shape",
                         "message": f"portals[{i}] needs name, x, y (label optional)"})
        else:
            portals.append(p)
    de = body.get("default_edge_type_id")
    if de is not None and not isinstance(de, str):
        errs.append({"field": "default_edge_type_id", "code": "type",
                     "message": "must be a uuid string or null"})
        de = None
    spawns_in = body.get("spawns")
    if spawns_in is None:
        # pre-033 bodies carried one spawn pair. Keep them working: the
        # pair becomes the tagged 'player' spawn the migration created.
        sx, sy = body.get("spawn_x"), body.get("spawn_y")
        if sx is None and sy is None:
            spawns_in = []
        elif _is_int(sx) and _is_int(sy):
            spawns_in = [{"tag": "player", "x": sx, "y": sy}]
        else:
            errs.append({"field": "spawn", "code": "pair",
                         "message": "spawn_x/spawn_y must be an integer pair (or neither)"})
            spawns_in = []
    if not isinstance(spawns_in, list):
        errs.append({"field": "spawns", "code": "type",
                     "message": "spawns must be a list"})
        spawns_in = []
    spawns = []
    for i, raw in enumerate(spawns_in):
        sp = _parse_spawn(raw)
        if sp is None:
            errs.append({"field": "spawns", "code": "shape",
                         "message": f"spawns[{i}] needs tag, x, y and a valid "
                                    f"trigger/envelope/entries shape"})
        else:
            spawns.append(sp)
    _raise(errs)
    return {"width": width, "height": height, "revision": revision,
            "default_edge_type_id": de, "type_ids": type_ids,
            "cells": cells, "edges": edges, "placements": placements,
            "portals": portals, "spawns": spawns}


def validate_geometry(width: int, height: int, cap: int, cells: list,
                      edges: list, placements: list, portals: list,
                      cat_of: dict[str, str], spawns: list | None = None) -> list[dict]:
    """Semantic layer rules. cat_of doubles as the allowed-type set: every
    type the plan may reference maps to its category."""
    errs: list[dict] = []
    if width < 1 or height < 1:
        errs.append({"field": "size", "code": "range", "message": "width/height must be positive"})
    if width > cap or height > cap:
        errs.append({"field": "size", "code": "too_large",
                     "message": f"floorplan dimensions are at most {cap}x{cap} "
                                f"(change it in Settings)"})
    errs += spawn_errors(spawns or [], width, height)

    def inside(x, y):
        return 0 <= x < width and 0 <= y < height

    seen_cells = set()
    for x, y, tid in cells:
        if not inside(x, y):
            errs.append({"field": "cells", "code": "out_of_bounds",
                         "message": f"cell ({x},{y}) is outside {width}x{height}"})
        elif cat_of.get(tid) != "cell":
            errs.append({"field": "cells", "code": "category",
                         "message": f"type {tid} is not a selected cell type"})
        elif (x, y) in seen_cells:
            errs.append({"field": "cells", "code": "duplicate",
                         "message": f"cell ({x},{y}) appears twice"})
        seen_cells.add((x, y))

    seen_edges = set()
    for x1, y1, x2, y2, tid in edges:
        if abs(x1 - x2) + abs(y1 - y2) != 1:
            errs.append({"field": "edges", "code": "not_adjacent",
                         "message": f"edge ({x1},{y1})-({x2},{y2}) is not orthogonally adjacent"})
        elif not inside(x1, y1) or not inside(x2, y2):
            errs.append({"field": "edges", "code": "out_of_bounds",
                         "message": f"edge ({x1},{y1})-({x2},{y2}) is outside {width}x{height}"})
        elif cat_of.get(tid) != "edge":
            errs.append({"field": "edges", "code": "category",
                         "message": f"type {tid} is not a selected edge type"})
        if (x1, y1, x2, y2) in seen_edges:
            errs.append({"field": "edges", "code": "duplicate",
                         "message": f"edge ({x1},{y1})-({x2},{y2}) appears twice"})
        seen_edges.add((x1, y1, x2, y2))

    cover: dict[tuple, int] = {}
    for p in placements:
        if cat_of.get(p["type_id"]) != "overlay":
            errs.append({"field": "placements", "code": "category",
                         "message": f"type {p['type_id']} is not a selected in-cell type"})
            continue
        if p["w"] < 1 or p["h"] < 1:
            errs.append({"field": "placements", "code": "range",
                         "message": "placement w/h must be positive"})
            continue
        for yy in range(p["y"], p["y"] + p["h"]):
            for xx in range(p["x"], p["x"] + p["w"]):
                if not inside(xx, yy):
                    errs.append({"field": "placements", "code": "out_of_bounds",
                                 "message": f"placement at ({xx},{yy}) is outside {width}x{height}"})
                    continue
                cover[(xx, yy)] = cover.get((xx, yy), 0) + 1
                if cover[(xx, yy)] == MAX_OVERLAYS + 1:
                    errs.append({"field": "placements", "code": "overlay_cap",
                                 "message": f"cell ({xx},{yy}) would hold more than "
                                            f"{MAX_OVERLAYS} in-cell objects"})

    seen_portal_cells = set()
    seen_portal_names = set()
    for i, p in enumerate(portals):
        errs += label_errors(p["name"], f"portals[{i}].name")
        if len(p["label"]) > PORTAL_LABEL_MAX:
            errs.append({"field": f"portals[{i}].label", "code": "too_long",
                         "message": f"label is at most {PORTAL_LABEL_MAX} characters"})
        if not inside(p["x"], p["y"]):
            errs.append({"field": f"portals[{i}]", "code": "out_of_bounds",
                         "message": f"portal ({p['x']},{p['y']}) is outside {width}x{height}"})
        cell = (p["x"], p["y"])
        if cell in seen_portal_cells:
            errs.append({"field": f"portals[{i}]", "code": "duplicate_cell",
                         "message": f"another portal already sits at ({p['x']},{p['y']})"})
        seen_portal_cells.add(cell)
        key = p["name"].strip().lower()
        if key in seen_portal_names:
            errs.append({"field": f"portals[{i}].name", "code": "duplicate",
                         "message": f"portal name '{p['name']}' appears twice"})
        seen_portal_names.add(key)
    return errs


# --------------------------------------------------------------- read / save
USAGE_COLS = """(SELECT count(DISTINCT asset_id) FROM (
                      SELECT asset_id FROM floorplan_cells WHERE type_id = t.id
                      UNION SELECT asset_id FROM floorplan_edges WHERE type_id = t.id
                      UNION SELECT asset_id FROM floorplan_placements WHERE type_id = t.id) u),
                   (SELECT count(*) FROM floorplan_asset_types WHERE type_id = t.id)"""


def _type_rows(cur, where: str, params: tuple) -> list[tuple]:
    cur.execute(
        f"""SELECT t.id::text, t.category, t.name, t.color, t.symbol,
                   t.auto_wall, t.passable, t.blocks_movement, t.blocks_sight,
                   t.is_door, t.default_edge_type_id::text,
                   t.linked_asset_id::text, la.name, lsub.name, ltab.name,
                   t.is_builtin, t.sort_order, {USAGE_COLS}
            FROM floorplan_object_types t
            LEFT JOIN assets la  ON la.id = t.linked_asset_id
            LEFT JOIN subtabs lsub ON lsub.id = la.subtab_id
            LEFT JOIN tabs ltab  ON ltab.id = lsub.tab_id
            WHERE {where} ORDER BY t.category, t.sort_order, lower(t.name)""",
        params)
    return cur.fetchall()


TYPE_COLS = ("id", "category", "name", "color", "symbol", "auto_wall",
             "passable", "blocks_movement", "blocks_sight", "is_door",
             "default_edge_type_id", "linked_asset_id", "linked_asset_name",
             "linked_subtab_name", "linked_tab_name", "is_builtin", "sort_order",
             "content_assets", "selected_assets")


def type_dict(row) -> dict:
    d = dict(zip(TYPE_COLS, row))
    link = None
    if d["linked_asset_id"]:
        link = {"id": d.pop("linked_asset_id"), "name": d.pop("linked_asset_name"),
                "subtab": d.pop("linked_subtab_name"),
                "tab": d.pop("linked_tab_name")}
        d["linked_asset"] = link
    else:
        for k in ("linked_asset_id", "linked_asset_name",
                  "linked_subtab_name", "linked_tab_name"):
            d.pop(k, None)
    return d


def list_types(cur, category: str = "", q: str = "") -> list[dict]:
    where, params = ["TRUE"], []
    if category:
        where.append("t.category = %s")
        params.append(category)
    if q:
        where.append("lower(t.name) LIKE lower(%s)")
        params.append(f"%{q}%")
    return [type_dict(r) for r in _type_rows(cur, " AND ".join(where), tuple(params))]


def read_plan(cur, asset_id: str) -> dict:
    cur.execute("""SELECT revision, width, height, default_edge_type_id::text
                   FROM floorplans WHERE asset_id = %s""", (asset_id,))
    head = cur.fetchone()
    revision, width, height, default_edge = head or (0, 8, 8, None)
    types = [type_dict(r) for r in _type_rows(
        cur, "t.id IN (SELECT type_id FROM floorplan_asset_types WHERE asset_id = %s)",
        (asset_id,))]
    cur.execute("""SELECT x, y, type_id::text FROM floorplan_cells
                   WHERE asset_id = %s ORDER BY y, x""", (asset_id,))
    cells = [list(r) for r in cur.fetchall()]
    cur.execute("""SELECT x1, y1, x2, y2, type_id::text FROM floorplan_edges
                   WHERE asset_id = %s ORDER BY y1, x1, y2, x2""", (asset_id,))
    edges = [list(r) for r in cur.fetchall()]
    cur.execute("""SELECT id::text, type_id::text, x, y, w, h, mode, sort_order
                   FROM floorplan_placements WHERE asset_id = %s
                   ORDER BY sort_order, id""", (asset_id,))
    placements = [{"id": r[0], "type_id": r[1], "x": r[2], "y": r[3],
                   "w": r[4], "h": r[5], "mode": r[6], "sort_order": r[7]}
                  for r in cur.fetchall()]
    portals = read_portals(cur, asset_id)
    return {"asset_id": asset_id, "revision": revision, "width": width,
            "height": height, "default_edge_type_id": default_edge,
            "max_dim": max_dim(), "types": types, "cells": cells,
            "edges": edges, "placements": placements, "portals": portals,
            "spawns": read_spawns(cur, asset_id)}


def read_spawns(cur, asset_id: str) -> list[dict]:
    """Spawn points of one plan with their pool entries resolved to labels."""
    cur.execute(
        """SELECT id::text, tag, x, y, trigger_kind, trigger_key,
                  spawn_count, max_active, cooldown_sec, mechanism, sort_order
           FROM floorplan_spawns WHERE asset_id = %s
           ORDER BY sort_order, lower(tag)""", (asset_id,))
    out = [{"id": r[0], "tag": r[1], "x": r[2], "y": r[3],
            "trigger": {"kind": r[4], "key": r[5]},
            "count": r[6], "max_active": r[7], "cooldown": r[8],
            "mechanism": r[9], "entries": []}
           for r in cur.fetchall()]
    by_id = {s["id"]: s for s in out}
    if not by_id:
        return out
    cur.execute(
        """SELECT e.spawn_id::text, e.weight,
                  COALESCE(e.tab_id, e.subtab_id, e.asset_id)::text,
                  CASE WHEN e.tab_id IS NOT NULL THEN 'tab'
                       WHEN e.subtab_id IS NOT NULL THEN 'subtab'
                       ELSE 'asset' END,
                  COALESCE(tt.name, st.name, at.name),
                  COALESCE(ts.name, asub.name),
                  aa.name
           FROM floorplan_spawn_entries e
           LEFT JOIN tabs tt     ON tt.id = e.tab_id
           LEFT JOIN subtabs ts  ON ts.id = e.subtab_id
           LEFT JOIN tabs st     ON st.id = ts.tab_id
           LEFT JOIN assets aa   ON aa.id = e.asset_id
           LEFT JOIN subtabs asub ON asub.id = aa.subtab_id
           LEFT JOIN tabs at     ON at.id = asub.tab_id
           WHERE e.spawn_id = ANY(%s::uuid[])
           ORDER BY e.sort_order, e.id""", (list(by_id),))
    for sid, weight, tid, kind, tab, subtab, asset in cur.fetchall():
        target = {"kind": kind, "id": tid, "tab": tab}
        if subtab:
            target["subtab"] = subtab
        if asset:
            target["asset"] = asset
        by_id[sid]["entries"].append({"target": target, "weight": weight})
    return out


def read_portals(cur, asset_id: str) -> list[dict]:
    """Portals of one plan with their 1:1 partner resolved (the pair colour
    lives on the link row, so both ends read the same value)."""
    cur.execute(
        """SELECT p.id::text, p.name, p.label, p.x, p.y,
                  l.color, q.id::text, q.name,
                  pt.name, ps.name, pa.name
           FROM floorplan_portals p
           LEFT JOIN floorplan_portal_links l
                  ON l.a_id = p.id OR l.b_id = p.id
           LEFT JOIN floorplan_portals q
                  ON q.id = CASE WHEN l.a_id = p.id THEN l.b_id ELSE l.a_id END
           LEFT JOIN assets pa ON pa.id = q.asset_id
           LEFT JOIN subtabs ps ON ps.id = pa.subtab_id
           LEFT JOIN tabs pt ON pt.id = ps.tab_id
           WHERE p.asset_id = %s
           ORDER BY lower(p.name)""", (asset_id,))
    out = []
    for pid, name, label, x, y, color, qid, qname, ptab, psub, passet in cur.fetchall():
        out.append({"id": pid, "name": name, "label": label, "x": x, "y": y,
                    "link": ({"color": color, "id": qid, "name": qname,
                              "tab": ptab, "subtab": psub, "asset": passet}
                             if qid else None)})
    return out


def seed_asset(cur, asset_id: str) -> None:
    """A new floorplan asset starts with a plan row and the Starter palette's
    types, so the editor is usable at once (defaults, not walls)."""
    cur.execute("""INSERT INTO floorplans (asset_id, default_edge_type_id)
                   VALUES (%s, (SELECT t.id FROM floorplan_object_types t
                                WHERE t.category = 'edge'
                                ORDER BY t.is_builtin DESC, t.sort_order, lower(t.name)
                                LIMIT 1))
                   ON CONFLICT (asset_id) DO NOTHING""", (asset_id,))
    cur.execute("""INSERT INTO floorplan_asset_types (asset_id, type_id)
                   SELECT %s, pt.type_id FROM floorplan_palette_types pt
                   JOIN floorplan_palettes p ON p.id = pt.palette_id
                   WHERE lower(p.name) = 'starter'
                   ON CONFLICT DO NOTHING""", (asset_id,))


def save_plan(cur, asset_id: str, body: dict) -> dict:
    plan = parse_plan(body)
    cap = max_dim()
    # Revision first: a stale editor must always hear 409, never a content
    # error from a body that was valid when it was read.
    cur.execute("SELECT revision FROM floorplans WHERE asset_id = %s FOR UPDATE",
                (asset_id,))
    row = cur.fetchone()
    current = row[0] if row else 0
    if plan["revision"] != current:
        raise Conflict(f"this floorplan changed elsewhere (revision {current}, "
                       f"you sent {plan['revision']}): reload before saving")
    nxt = current + 1
    # the selected types are the plan's whole vocabulary
    tids = list(dict.fromkeys(plan["type_ids"]))
    cur.execute("""SELECT id::text, category FROM floorplan_object_types
                   WHERE id::text = ANY(%s)""", (tids,))
    cat_of = {r[0]: r[1] for r in cur.fetchall()}
    missing = [t for t in tids if t not in cat_of]
    if missing:
        _raise([{"field": "type_ids", "code": "unknown",
                 "message": f"unknown object type(s): {', '.join(missing)}"}])
    de = plan["default_edge_type_id"]
    if de is not None and (cat_of.get(de) != "edge" or de not in cat_of):
        _raise([{"field": "default_edge_type_id", "code": "category",
                 "message": "the default edge type must be one of the plan's selected edge types"}])
    _raise(validate_geometry(plan["width"], plan["height"], cap, plan["cells"],
                             plan["edges"], plan["placements"], plan["portals"],
                             cat_of, plan["spawns"]))
    # portal names are library-wide unique: check the incoming set against
    # the rows it does not own before the DB index has to say 500
    pids = [p["id"] for p in plan["portals"] if p.get("id")]
    names = [p["name"].strip().lower() for p in plan["portals"]]
    if names:
        cur.execute("""SELECT name FROM floorplan_portals
                       WHERE lower(name) = ANY(%s) AND id::text <> ALL(%s::text[])""",
                    (names, pids))
        clash = cur.fetchone()
        if clash:
            _raise([{"field": "portals", "code": "duplicate_name",
                     "message": f"a portal named '{clash[0]}' already exists "
                                f"(names are unique across the library)"}])
    if pids:
        cur.execute("""SELECT id::text FROM floorplan_portals
                       WHERE asset_id = %s AND id::text = ANY(%s)""",
                    (asset_id, pids))
        owned = {r[0] for r in cur.fetchall()}
        stray = [i for i in pids if i not in owned]
        if stray:
            _raise([{"field": "portals", "code": "not_here",
                     "message": f"portal(s) belong to another floorplan: {', '.join(stray)}"}])
    # partners of this plan's portals must re-mirror after a rename/delete
    partner_subs = linked_subtabs(cur, asset_id)
    # spawn pool targets must exist, and every mechanism is an Event flow
    # validated through the same payload path as capability values
    tags = {sp["tag"].strip() for sp in plan["spawns"]}
    targets = {(e["kind"], e["id"]) for sp in plan["spawns"] for e in sp["entries"]}
    if targets:
        known: set[tuple] = set()
        for kind, table in (("tab", "tabs"), ("subtab", "subtabs"),
                            ("asset", "assets")):
            ids = [i for k, i in targets if k == kind]
            if ids:
                cur.execute(f"SELECT id::text FROM {table} WHERE id::text = ANY(%s)",
                            (ids,))
                known |= {(kind, r[0]) for r in cur.fetchall()}
        bad = sorted(f"{k}:{i}" for k, i in targets if (k, i) not in known)
        if bad:
            _raise([{"field": "spawns", "code": "unknown_target",
                     "message": f"spawn target(s) do not exist: {', '.join(bad)}"}])
    sids = [sp["id"] for sp in plan["spawns"] if sp["id"]]
    if sids:
        cur.execute("""SELECT id::text FROM floorplan_spawns
                       WHERE asset_id = %s AND id::text = ANY(%s)""",
                    (asset_id, sids))
        owned = {r[0] for r in cur.fetchall()}
        stray = [i for i in sids if i not in owned]
        if stray:
            _raise([{"field": "spawns", "code": "not_here",
                     "message": f"spawn(s) belong to another floorplan: {', '.join(stray)}"}])
    if plan["spawns"]:
        cur.execute("SELECT field_schema FROM capability_types WHERE builtin_key = 'event'")
        ev = cur.fetchone()
        if ev:
            for i, sp in enumerate(plan["spawns"]):
                sp["mechanism"] = payloads.payload_or_422(
                    cur, ev[0], sp["mechanism"],
                    extra_vocab={"game_var": tags},
                    prefix=f"spawns[{i}].mechanism")

    cur.execute(
        """INSERT INTO floorplans (asset_id, width, height,
                                   default_edge_type_id, revision)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (asset_id) DO UPDATE
             SET width = EXCLUDED.width, height = EXCLUDED.height,
                 default_edge_type_id = EXCLUDED.default_edge_type_id,
                 revision = EXCLUDED.revision, updated_at = now()""",
        (asset_id, plan["width"], plan["height"], de, nxt))
    cur.execute("DELETE FROM floorplan_asset_types WHERE asset_id = %s", (asset_id,))
    if tids:
        cur.executemany("INSERT INTO floorplan_asset_types (asset_id, type_id) "
                        "VALUES (%s, %s)", [(asset_id, t) for t in tids])
    cur.execute("DELETE FROM floorplan_cells WHERE asset_id = %s", (asset_id,))
    cur.execute("DELETE FROM floorplan_edges WHERE asset_id = %s", (asset_id,))
    cur.execute("DELETE FROM floorplan_placements WHERE asset_id = %s", (asset_id,))
    if plan["cells"]:
        from psycopg2.extras import execute_values
        execute_values(cur,
                       "INSERT INTO floorplan_cells (asset_id, x, y, type_id) VALUES %s",
                       [(asset_id, x, y, t) for x, y, t in plan["cells"]])
    if plan["edges"]:
        from psycopg2.extras import execute_values
        execute_values(cur,
                       "INSERT INTO floorplan_edges (asset_id, x1, y1, x2, y2, type_id) VALUES %s",
                       [(asset_id, *e) for e in plan["edges"]])
    if plan["placements"]:
        from psycopg2.extras import execute_values
        execute_values(cur,
                       """INSERT INTO floorplan_placements
                              (asset_id, type_id, x, y, w, h, mode, sort_order)
                          VALUES %s""",
                       [(asset_id, p["type_id"], p["x"], p["y"], p["w"], p["h"],
                         p["mode"], p["sort_order"]) for p in plan["placements"]])
    # portals upsert by id (a replace would cascade their links away), then
    # the ones the editor dropped are deleted
    keep = []
    for p in plan["portals"]:
        if p["id"]:
            cur.execute("""UPDATE floorplan_portals SET name = %s, label = %s,
                                  x = %s, y = %s, updated_at = now()
                           WHERE id::text = %s""",
                        (p["name"].strip(), p["label"], p["x"], p["y"], p["id"]))
            keep.append(p["id"])
        else:
            cur.execute("""INSERT INTO floorplan_portals (asset_id, name, label, x, y)
                           VALUES (%s, %s, %s, %s, %s) RETURNING id::text""",
                        (asset_id, p["name"].strip(), p["label"], p["x"], p["y"]))
            keep.append(cur.fetchone()[0])
    cur.execute("""DELETE FROM floorplan_portals
                   WHERE asset_id = %s AND id::text <> ALL(%s::text[])""",
                (asset_id, keep))
    # spawns upsert by id like portals. Pool entries are pure content, so
    # they are replaced after the spawn set is settled.
    keep = []
    for i, sp in enumerate(plan["spawns"]):
        if sp["id"]:
            cur.execute(
                """UPDATE floorplan_spawns
                      SET tag = %s, x = %s, y = %s, trigger_kind = %s,
                          trigger_key = %s, spawn_count = %s, max_active = %s,
                          cooldown_sec = %s, mechanism = %s, sort_order = %s,
                          updated_at = now()
                    WHERE id::text = %s""",
                (sp["tag"].strip(), sp["x"], sp["y"], sp["trigger"]["kind"],
                 sp["trigger"]["key"], sp["count"], sp["max_active"],
                 sp["cooldown"], Json(sp["mechanism"]), i * 1000, sp["id"]))
            keep.append(sp["id"])
        else:
            cur.execute(
                """INSERT INTO floorplan_spawns
                       (asset_id, tag, x, y, trigger_kind, trigger_key,
                        spawn_count, max_active, cooldown_sec, mechanism,
                        sort_order)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING id::text""",
                (asset_id, sp["tag"].strip(), sp["x"], sp["y"],
                 sp["trigger"]["kind"], sp["trigger"]["key"], sp["count"],
                 sp["max_active"], sp["cooldown"], Json(sp["mechanism"]),
                 i * 1000))
            keep.append(cur.fetchone()[0])
    cur.execute("""DELETE FROM floorplan_spawns
                   WHERE asset_id = %s AND id::text <> ALL(%s::text[])""",
                (asset_id, keep))
    if keep:
        cur.execute("""DELETE FROM floorplan_spawn_entries
                       WHERE spawn_id::text = ANY(%s)""", (keep,))
        for sid, sp in zip(keep, plan["spawns"]):
            for j, e in enumerate(sp["entries"]):
                col = {"tab": "tab_id", "subtab": "subtab_id",
                       "asset": "asset_id"}[e["kind"]]
                cur.execute(
                    f"""INSERT INTO floorplan_spawn_entries
                            (spawn_id, {col}, weight, sort_order)
                        VALUES (%s, %s, %s, %s)""",
                    (sid, e["id"], e["weight"], j * 1000))
    return read_plan(cur, asset_id), partner_subs


# ------------------------------------------------------- spawn delete guard
_SPAWN_TARGET_COL = {"tab": "tab_id", "subtab": "subtab_id", "asset": "asset_id"}


def spawn_refs_for(cur, kind: str, target_id: str) -> dict:
    """Spawn entries pointing at one tab/subtab/asset: the delete popup's
    list plus the plan subtabs whose mirrors must re-sync after a drop."""
    col = _SPAWN_TARGET_COL[kind]
    cur.execute(
        f"""SELECT sp.tag, t.name, s.name, a.name, s.id::text
            FROM floorplan_spawn_entries e
            JOIN floorplan_spawns sp ON sp.id = e.spawn_id
            JOIN assets a  ON a.id = sp.asset_id
            JOIN subtabs s ON s.id = a.subtab_id
            JOIN tabs t    ON t.id = s.tab_id
            WHERE e.{col} = %s
            ORDER BY t.name, s.name, a.name, lower(sp.tag)""", (target_id,))
    rows = cur.fetchall()
    return {"refs": [{"plan": f"{r[1]} / {r[2]} / {r[3]}", "tag": r[0]}
                     for r in rows],
            "subtabs": sorted({r[4] for r in rows})}


def drop_spawn_refs(cur, kind: str, target_id: str) -> int:
    """Remove every spawn entry pointing at the target (after the popup's
    typed confirmation). Returns how many entries were dropped."""
    col = _SPAWN_TARGET_COL[kind]
    cur.execute(f"DELETE FROM floorplan_spawn_entries WHERE {col} = %s",
                (target_id,))
    return cur.rowcount


# ------------------------------------------------------------ delete guards
def plan_names_using_type(cur, type_id: str) -> list[str]:
    """Human names of the floorplans whose CONTENT uses an object type."""
    cur.execute(
        """SELECT DISTINCT t.name || ' / ' || s.name || ' / ' || a.name
           FROM (
               SELECT asset_id FROM floorplan_cells WHERE type_id = %s
               UNION SELECT asset_id FROM floorplan_edges WHERE type_id = %s
               UNION SELECT asset_id FROM floorplan_placements WHERE type_id = %s
           ) u
           JOIN assets a ON a.id = u.asset_id
           JOIN subtabs s ON s.id = a.subtab_id
           JOIN tabs t ON t.id = s.tab_id
           ORDER BY 1""", (type_id, type_id, type_id))
    return [r[0] for r in cur.fetchall()]


def type_names_linking_asset(cur, asset_id: str) -> list[str]:
    """Human names of the object types that link to an asset (the restrict
    message when someone deletes it)."""
    cur.execute("""SELECT name || ' (' || category || ')'
                   FROM floorplan_object_types WHERE linked_asset_id = %s
                   ORDER BY category, lower(name)""", (asset_id,))
    return [r[0] for r in cur.fetchall()]


def type_names_linking_subtab(cur, subtab_id: str) -> list[str]:
    """Same restrict message, aggregated for a subtab purge."""
    cur.execute("""SELECT t.name || ' (' || t.category || ') -> ' || a.name
                   FROM floorplan_object_types t
                   JOIN assets a ON a.id = t.linked_asset_id
                   WHERE a.subtab_id = %s ORDER BY t.category, lower(t.name)""",
                (subtab_id,))
    return [r[0] for r in cur.fetchall()]


def subtabs_using_type(cur, type_id: str) -> list[str]:
    """Subtabs whose manifests embed an object type definition."""
    cur.execute(
        """SELECT DISTINCT s.id::text FROM floorplan_asset_types fat
           JOIN assets a ON a.id = fat.asset_id
           JOIN subtabs s ON s.id = a.subtab_id
           WHERE fat.type_id = %s""", (type_id,))
    return [r[0] for r in cur.fetchall()]


# ------------------------------------------------------------ portals
def linked_subtabs(cur, asset_id: str) -> list[str]:
    """Subtabs of the partners of this plan's linked portals: a rename or a
    delete changes their mirror too."""
    cur.execute(
        """SELECT DISTINCT s.id::text
           FROM floorplan_portals p
           JOIN floorplan_portal_links l ON l.a_id = p.id OR l.b_id = p.id
           JOIN floorplan_portals q
             ON q.id = CASE WHEN l.a_id = p.id THEN l.b_id ELSE l.a_id END
           JOIN assets a ON a.id = q.asset_id
           JOIN subtabs s ON s.id = a.subtab_id
           WHERE p.asset_id = %s""", (asset_id,))
    return [r[0] for r in cur.fetchall()]


def portal_subtabs(cur, portal_ids: list[str]) -> list[str]:
    if not portal_ids:
        return []
    cur.execute(
        """SELECT DISTINCT s.id::text FROM floorplan_portals p
           JOIN assets a ON a.id = p.asset_id
           JOIN subtabs s ON s.id = a.subtab_id
           WHERE p.id::text = ANY(%s)""", (portal_ids,))
    return [r[0] for r in cur.fetchall()]


def list_portals(cur, q: str = "", unlinked: bool = False,
                 exclude_id: str = "", limit: int = 100) -> list[dict]:
    """Every portal in the library for the partner picker: the plan it
    belongs to, its cell, and whether it already has a pair."""
    where, params = ["TRUE"], []
    if q:
        where.append("lower(p.name) LIKE lower(%s)")
        params.append(f"%{q}%")
    if exclude_id:
        where.append("p.id::text <> %s")
        params.append(exclude_id)
    if unlinked:
        where.append("l.a_id IS NULL")
    params.append(limit)
    cur.execute(
        f"""SELECT p.id::text, p.name, p.label, p.x, p.y,
                   t.name, s.name, a.name, (l.a_id IS NOT NULL) AS linked
            FROM floorplan_portals p
            JOIN assets a ON a.id = p.asset_id
            JOIN subtabs s ON s.id = a.subtab_id
            JOIN tabs t ON t.id = s.tab_id
            LEFT JOIN floorplan_portal_links l
                   ON l.a_id = p.id OR l.b_id = p.id
            WHERE {" AND ".join(where)}
            ORDER BY lower(p.name) LIMIT %s""", tuple(params))
    return [{"id": r[0], "name": r[1], "label": r[2], "x": r[3], "y": r[4],
             "tab": r[5], "subtab": r[6], "asset": r[7], "linked": r[8]}
            for r in cur.fetchall()]


def _portal_pair(cur, portal_id: str) -> tuple | None:
    cur.execute(
        """SELECT a_id::text, b_id::text, color FROM floorplan_portal_links
           WHERE a_id::text = %s OR b_id::text = %s FOR UPDATE""",
        (portal_id, portal_id))
    return cur.fetchone()


def link_portals(cur, portal_id: str, target_id: str,
                 color: str | None = None) -> tuple[list[str], str]:
    """Pair two portals 1:1. Returns ([portal ids], colour)."""
    if portal_id == target_id:
        _raise([{"field": "target_id", "code": "self",
                 "message": "a portal cannot link to itself"}])
    if color is not None:
        errs = color_errors(color, "color")
        if errs:
            _raise(errs)
    ids = sorted({portal_id, target_id})
    cur.execute("""SELECT id::text FROM floorplan_portals
                   WHERE id::text = ANY(%s) ORDER BY id::text FOR UPDATE""", (ids,))
    found = [r[0] for r in cur.fetchall()]
    if len(found) != 2:
        raise Conflict("portal not found")
    if _portal_pair(cur, portal_id) or _portal_pair(cur, target_id):
        raise Conflict("one of the portals is already linked - unlink it first")
    a, b = sorted(found)
    col = color or PORTAL_DEFAULT_COLOR
    cur.execute("""INSERT INTO floorplan_portal_links (a_id, b_id, color)
                   VALUES (%s, %s, %s)""", (a, b, col))
    return found, col


def set_link_color(cur, portal_id: str, color: str) -> tuple[str, list[str]]:
    errs = color_errors(color, "color")
    if errs:
        _raise(errs)
    row = _portal_pair(cur, portal_id)
    if not row:
        raise Conflict("this portal is not linked")
    cur.execute("""UPDATE floorplan_portal_links SET color = %s, updated_at = now()
                   WHERE a_id::text = %s AND b_id::text = %s""",
                (color, row[0], row[1]))
    return color, [row[0], row[1]]


def unlink_portal(cur, portal_id: str) -> list[str]:
    row = _portal_pair(cur, portal_id)
    if not row:
        raise Conflict("this portal is not linked")
    cur.execute("""DELETE FROM floorplan_portal_links
                   WHERE a_id::text = %s AND b_id::text = %s""", (row[0], row[1]))
    return [row[0], row[1]]

"""/api floorplan surfaces (docs/PLAN.md §47): the global object library,
named palette groupings, and the per-asset aggregate plan.

The object library is shared by every floorplan. A palette is only a saved
selection of library objects. An asset selects the types its editor uses and
stores cells, edges and in-cell placements. Aggregate saves carry a revision
guard: no debounced last-writer-wins.
"""
import psycopg2
from fastapi import APIRouter, Body, Request
from pydantic import BaseModel

from .. import db, floorplans, manifests, scopes
from ..deps import Conflict, Invalid

router = APIRouter()


# ------------------------------------------------------------- object types
class TypeIn(BaseModel):
    category: str
    name: str
    color: str = "#888888"
    symbol: str = ""
    auto_wall: bool = True
    default_edge_type_id: str | None = None
    linked_asset_id: str | None = None
    # §58 movement semantics: cell owns passable, edge owns the blocking
    # flags, overlay owns none (pin_semantics enforces it)
    passable: bool = True
    blocks_movement: bool = False
    blocks_sight: bool = False
    is_door: bool = False


class TypePatch(BaseModel):
    name: str | None = None
    color: str | None = None
    symbol: str | None = None
    auto_wall: bool | None = None
    default_edge_type_id: str | None = None
    linked_asset_id: str | None = None
    passable: bool | None = None
    blocks_movement: bool | None = None
    blocks_sight: bool | None = None
    is_door: bool | None = None
    # §48: "propagate" (default) edits the shared type for every user;
    # "split" forks a copy with these edits for one asset only (asset_id
    # required) and repoints that asset's cells/edges/placements to it.
    mode: str | None = None
    asset_id: str | None = None


def _check_asset(cur, asset_id: str | None) -> None:
    if asset_id is None:
        return
    cur.execute("SELECT 1 FROM assets WHERE id::text = %s", (asset_id,))
    if not cur.fetchone():
        raise Invalid([{"field": "linked_asset_id", "code": "unknown",
                        "message": "no asset has that id"}])


def _check_edge_default(cur, type_id: str | None) -> None:
    if type_id is None:
        return
    cur.execute("SELECT category FROM floorplan_object_types WHERE id::text = %s",
                (type_id,))
    row = cur.fetchone()
    if not row or row[0] != "edge":
        raise Invalid([{"field": "default_edge_type_id", "code": "category",
                        "message": "the default perimeter object must be an edge type"}])


def _type_values(body, category: str) -> dict:
    errs = []
    errs += floorplans.label_errors(body.name, "name")
    errs += floorplans.color_errors(body.color, "color")
    symbol = floorplans.normalize_label(body.symbol)
    if category == "overlay":
        if not symbol:
            errs.append({"field": "symbol", "code": "empty",
                         "message": "an in-cell type needs a glyph label"})
        errs += floorplans.symbol_errors(symbol)
    else:
        symbol = ""
    if category != "cell":
        body.auto_wall = False
        body.default_edge_type_id = None
    sem = floorplans.pin_semantics(category, {
        "passable": body.passable, "blocks_movement": body.blocks_movement,
        "blocks_sight": body.blocks_sight, "is_door": body.is_door})
    if errs:
        raise Invalid(errs)
    return {"name": floorplans.normalize_label(body.name),
            "color": body.color, "symbol": symbol,
            "auto_wall": bool(body.auto_wall),
            "default_edge_type_id": body.default_edge_type_id,
            "linked_asset_id": body.linked_asset_id, **sem}


def _uniq_conflict(exc: psycopg2.errors.UniqueViolation) -> Conflict:
    name = (exc.diag.constraint_name or "") if exc.diag else ""
    if "symbol" in name:
        return Conflict("another in-cell type already uses that glyph label")
    return Conflict("an object type with that name already exists in this category")


@router.get("/api/floorplan/object-types")
def list_types(category: str = "", q: str = ""):
    with db.get_conn() as conn, conn.cursor() as cur:
        return floorplans.list_types(cur, category, q)


@router.post("/api/floorplan/object-types", status_code=201)
def create_type(body: TypeIn):
    if body.category not in floorplans.CATEGORIES:
        raise Invalid([{"field": "category", "code": "enum",
                        "message": "category must be cell, edge or overlay"}])
    with db.get_conn() as conn, conn.cursor() as cur:
        vals = _type_values(body, body.category)
        _check_asset(cur, vals["linked_asset_id"])
        _check_edge_default(cur, vals["default_edge_type_id"])
        try:
            cur.execute(
                """INSERT INTO floorplan_object_types
                       (category, name, color, symbol, auto_wall,
                        default_edge_type_id, linked_asset_id,
                        passable, blocks_movement, blocks_sight, is_door,
                        sort_order)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                           (SELECT COALESCE(MAX(sort_order), 0) + 1000
                              FROM floorplan_object_types WHERE category = %s))
                   RETURNING id::text""",
                (body.category, vals["name"], vals["color"], vals["symbol"],
                 vals["auto_wall"], vals["default_edge_type_id"],
                 vals["linked_asset_id"], vals["passable"],
                 vals["blocks_movement"], vals["blocks_sight"], vals["is_door"],
                 body.category))
            tid = cur.fetchone()[0]
        except psycopg2.errors.UniqueViolation as exc:
            raise _uniq_conflict(exc)
        return floorplans.type_dict(floorplans._type_rows(cur, "t.id = %s", (tid,))[0])


def _fork_name(cur, category: str, old_name: str) -> str:
    """First free ``<old> N`` name in the category (§48 split-off copy)."""
    for n in range(2, 1000):
        suffix = f" {n}"
        cand = old_name[:64 - len(suffix)] + suffix
        cur.execute("""SELECT 1 FROM floorplan_object_types
                       WHERE category = %s AND lower(name) = lower(%s)""",
                    (category, cand))
        if not cur.fetchone():
            return cand
    raise Conflict("could not find a free name for the split-off copy")


def _fork_symbol(cur, old_symbol: str) -> str:
    """First free derived glyph for a split-off overlay copy."""
    for n in range(2, 100):
        cand = (old_symbol[:7] + str(n))[:8]
        cur.execute("""SELECT 1 FROM floorplan_object_types
                       WHERE category = 'overlay' AND lower(symbol) = lower(%s)""",
                    (cand,))
        if not cur.fetchone():
            return cand
    raise Conflict("could not find a free glyph for the split-off copy")


@router.patch("/api/floorplan/object-types/{type_id}")
def patch_type(type_id: str, body: TypePatch):
    supplied = body.model_fields_set
    mode = body.mode or "propagate"
    if mode not in ("propagate", "split"):
        raise Invalid([{"field": "mode", "code": "enum",
                        "message": "mode must be propagate or split"}])
    if mode == "split" and not body.asset_id:
        raise Invalid([{"field": "asset_id", "code": "required",
                        "message": "split mode needs the asset to fork for"}])
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT category, name, color, symbol, auto_wall,
                                  default_edge_type_id::text, linked_asset_id::text,
                                  passable, blocks_movement, blocks_sight, is_door
                           FROM floorplan_object_types WHERE id::text = %s FOR UPDATE""",
                        (type_id,))
            row = cur.fetchone()
            if not row:
                raise Conflict("object type not found")
            category, old_name, old_symbol = row[0], row[1], row[3]
            name = row[1] if body.name is None else floorplans.normalize_label(body.name)
            color = row[2] if body.color is None else body.color
            symbol = row[3] if body.symbol is None else floorplans.normalize_label(body.symbol)
            auto_wall = row[4] if body.auto_wall is None else bool(body.auto_wall)
            default_edge = (row[5] if "default_edge_type_id" not in supplied
                            else body.default_edge_type_id)
            linked = (row[6] if "linked_asset_id" not in supplied
                      else body.linked_asset_id)
            flags = {k: (row[7 + i] if getattr(body, k) is None
                         else bool(getattr(body, k)))
                     for i, k in enumerate(floorplans.SEMANTIC_KEYS)}
            sem = floorplans.pin_semantics(category, flags)
            errs = floorplans.label_errors(name, "name") + floorplans.color_errors(color)
            if category == "overlay":
                if not symbol:
                    errs.append({"field": "symbol", "code": "empty",
                                 "message": "an in-cell type needs a glyph label"})
                errs += floorplans.symbol_errors(symbol)
            else:
                symbol = ""
            if category != "cell":
                auto_wall, default_edge = False, None
            if errs:
                raise Invalid(errs)
            _check_asset(cur, linked)
            _check_edge_default(cur, default_edge)
            result_id, extra = type_id, {}
            if mode == "propagate":
                try:
                    cur.execute(
                        """UPDATE floorplan_object_types
                              SET name = %s, color = %s, symbol = %s, auto_wall = %s,
                                  default_edge_type_id = %s, linked_asset_id = %s,
                                  passable = %s, blocks_movement = %s,
                                  blocks_sight = %s, is_door = %s,
                                  updated_at = now()
                            WHERE id = %s""",
                        (name, color, symbol, auto_wall, default_edge, linked,
                         sem["passable"], sem["blocks_movement"],
                         sem["blocks_sight"], sem["is_door"], type_id))
                except psycopg2.errors.UniqueViolation as exc:
                    raise _uniq_conflict(exc)
                subs = floorplans.subtabs_using_type(cur, type_id)
            else:
                # split (§48): copy + edits under a new unique key, then
                # repoint only this asset's content. Palettes and every
                # other asset keep the original type untouched.
                cur.execute("SELECT subtab_id::text FROM assets WHERE id::text = %s",
                            (body.asset_id,))
                arow = cur.fetchone()
                if not arow:
                    raise Invalid([{"field": "asset_id", "code": "unknown",
                                    "message": "no asset has that id"}])
                cur.execute(
                    """SELECT EXISTS(SELECT 1 FROM floorplan_asset_types
                                      WHERE asset_id = %s AND type_id = %s)
                       OR EXISTS(SELECT 1 FROM floorplan_cells
                                  WHERE asset_id = %s AND type_id = %s)
                       OR EXISTS(SELECT 1 FROM floorplan_edges
                                  WHERE asset_id = %s AND type_id = %s)
                       OR EXISTS(SELECT 1 FROM floorplan_placements
                                  WHERE asset_id = %s AND type_id = %s)""",
                    (body.asset_id, type_id) * 4)
                if not cur.fetchone()[0]:
                    raise Invalid([{"field": "asset_id", "code": "not_using",
                                    "message": "this asset does not use that object type"}])
                new_name = (name if name.lower() != old_name.lower()
                            else _fork_name(cur, category, old_name))
                new_symbol = symbol
                if category == "overlay" and symbol.lower() == old_symbol.lower():
                    new_symbol = _fork_symbol(cur, old_symbol)
                try:
                    cur.execute(
                        """INSERT INTO floorplan_object_types
                               (category, name, color, symbol, auto_wall,
                                default_edge_type_id, linked_asset_id,
                                passable, blocks_movement, blocks_sight, is_door,
                                sort_order)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                   (SELECT COALESCE(MAX(sort_order), 0) + 1000
                                      FROM floorplan_object_types WHERE category = %s))
                           RETURNING id::text""",
                        (category, new_name, color, new_symbol, auto_wall,
                         default_edge, linked, sem["passable"],
                         sem["blocks_movement"], sem["blocks_sight"],
                         sem["is_door"], category))
                    result_id = cur.fetchone()[0]
                except psycopg2.errors.UniqueViolation as exc:
                    raise _uniq_conflict(exc)
                replaced = {}
                for key, table in (("cells", "floorplan_cells"),
                                   ("edges", "floorplan_edges"),
                                   ("placements", "floorplan_placements")):
                    cur.execute(f"UPDATE {table} SET type_id = %s "
                                "WHERE asset_id = %s AND type_id = %s",
                                (result_id, body.asset_id, type_id))
                    replaced[key] = cur.rowcount
                cur.execute("INSERT INTO floorplan_asset_types (asset_id, type_id) "
                            "VALUES (%s, %s) ON CONFLICT DO NOTHING",
                            (body.asset_id, result_id))
                cur.execute("DELETE FROM floorplan_asset_types "
                            "WHERE asset_id = %s AND type_id = %s",
                            (body.asset_id, type_id))
                cur.execute("UPDATE floorplans SET default_edge_type_id = %s "
                            "WHERE asset_id = %s AND default_edge_type_id = %s",
                            (result_id, body.asset_id, type_id))
                subs = list(dict.fromkeys(
                    floorplans.subtabs_using_type(cur, type_id) + [arow[0]]))
                extra = {"forked_from": type_id, "replaced": replaced}
    manifests.sync_subtabs(subs)
    with db.get_conn() as conn, conn.cursor() as cur:
        out = floorplans.type_dict(
            floorplans._type_rows(cur, "t.id::text = %s", (result_id,))[0])
    out.update(extra)
    return out


@router.delete("/api/floorplan/object-types/{type_id}")
def delete_type(type_id: str):
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("""SELECT name, category FROM floorplan_object_types
                       WHERE id::text = %s FOR UPDATE""", (type_id,))
        row = cur.fetchone()
        if not row:
            raise Conflict("object type not found")
        names = floorplans.plan_names_using_type(cur, type_id)
        if names:
            raise Conflict(f"'{row[0]}' is in use by {len(names)} floorplan(s): "
                           f"{', '.join(names)}")
        cur.execute("DELETE FROM floorplan_object_types WHERE id::text = %s", (type_id,))
    return {"ok": True}


# ---------------------------------------------------------------- palettes
class PaletteIn(BaseModel):
    name: str
    description: str = ""
    type_ids: list[str] | None = None


class PalettePatch(BaseModel):
    name: str | None = None
    description: str | None = None


class PaletteTypesIn(BaseModel):
    type_ids: list[str]


def _palette_types(cur, palette_ids: list[str] | None = None) -> dict:
    where, params = "TRUE", []
    if palette_ids is not None:
        where, params = "pt.palette_id::text = ANY(%s)", (palette_ids,)
    cur.execute(
        f"""SELECT pt.palette_id::text, t.id::text, t.category, t.name, t.color,
                   t.symbol, t.auto_wall, t.passable, t.blocks_movement,
                   t.blocks_sight, t.is_door, t.default_edge_type_id::text,
                   t.linked_asset_id::text, la.name, lsub.name, ltab.name,
                   t.is_builtin, t.sort_order, {floorplans.USAGE_COLS}
            FROM floorplan_palette_types pt
            JOIN floorplan_object_types t ON t.id = pt.type_id
            LEFT JOIN assets la  ON la.id = t.linked_asset_id
            LEFT JOIN subtabs lsub ON lsub.id = la.subtab_id
            LEFT JOIN tabs ltab  ON ltab.id = lsub.tab_id
            WHERE {where} ORDER BY pt.sort_order, t.category, lower(t.name)""",
        params)
    out: dict[str, list] = {}
    for r in cur.fetchall():
        out.setdefault(r[0], []).append(floorplans.type_dict(r[1:]))
    return out


def _check_type_ids(cur, type_ids: list[str]) -> list[str]:
    ids = list(dict.fromkeys(type_ids))
    cur.execute("SELECT id::text FROM floorplan_object_types WHERE id::text = ANY(%s)",
                (ids,))
    known = {r[0] for r in cur.fetchall()}
    missing = [t for t in ids if t not in known]
    if missing:
        raise Invalid([{"field": "type_ids", "code": "unknown",
                        "message": f"unknown object type(s): {', '.join(missing)}"}])
    return ids


@router.get("/api/floorplan/palettes")
def list_palettes():
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("""SELECT id::text, name, description, created_at
                       FROM floorplan_palettes ORDER BY lower(name)""")
        rows = cur.fetchall()
        members = _palette_types(cur, [r[0] for r in rows])
    return [{"id": r[0], "name": r[1], "description": r[2],
             "types": members.get(r[0], [])} for r in rows]


@router.post("/api/floorplan/palettes", status_code=201)
def create_palette(body: PaletteIn):
    errs = floorplans.label_errors(body.name, "name")
    if errs:
        raise Invalid(errs)
    name = floorplans.normalize_label(body.name)
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute("""INSERT INTO floorplan_palettes (name, description)
                           VALUES (%s, %s) RETURNING id::text""",
                        (name, body.description.strip()))
            pid = cur.fetchone()[0]
            if body.type_ids:
                ids = _check_type_ids(cur, body.type_ids)
                cur.executemany(
                    "INSERT INTO floorplan_palette_types (palette_id, type_id, sort_order) "
                    "VALUES (%s, %s, %s)", [(pid, t, i * 1000) for i, t in enumerate(ids)])
    except psycopg2.errors.UniqueViolation:
        raise Conflict(f"A palette named '{name}' already exists.")
    return next(p for p in list_palettes() if p["id"] == pid)


@router.patch("/api/floorplan/palettes/{palette_id}")
def patch_palette(palette_id: str, body: PalettePatch):
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                """UPDATE floorplan_palettes
                      SET name = COALESCE(%s, name),
                          description = COALESCE(%s, description),
                          updated_at = now()
                    WHERE id::text = %s""",
                (floorplans.normalize_label(body.name) if body.name is not None else None,
                 body.description.strip() if body.description is not None else None,
                 palette_id))
            if cur.rowcount == 0:
                raise Conflict("palette not found")
    except psycopg2.errors.UniqueViolation:
        raise Conflict("a palette with that name already exists")
    return next(p for p in list_palettes() if p["id"] == palette_id)


@router.put("/api/floorplan/palettes/{palette_id}/types")
def set_palette_types(palette_id: str, body: PaletteTypesIn):
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM floorplan_palettes WHERE id::text = %s FOR UPDATE",
                    (palette_id,))
        if not cur.fetchone():
            raise Conflict("palette not found")
        ids = _check_type_ids(cur, body.type_ids)
        cur.execute("DELETE FROM floorplan_palette_types WHERE palette_id::text = %s",
                    (palette_id,))
        cur.executemany(
            "INSERT INTO floorplan_palette_types (palette_id, type_id, sort_order) "
            "VALUES (%s, %s, %s)", [(palette_id, t, i * 1000) for i, t in enumerate(ids)])
    return next(p for p in list_palettes() if p["id"] == palette_id)


@router.delete("/api/floorplan/palettes/{palette_id}")
def delete_palette(palette_id: str):
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM floorplan_palettes WHERE id::text = %s", (palette_id,))
        if cur.rowcount == 0:
            raise Conflict("palette not found")
    return {"ok": True}


# --------------------------------------------------------------- the plan
@router.get("/api/assets/{asset_id}/floorplan")
def get_plan(asset_id: str, request: Request):
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "view")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM assets WHERE id::text = %s", (asset_id,))
        if not cur.fetchone():
            raise Conflict("asset not found")
        return floorplans.read_plan(cur, asset_id)


@router.put("/api/assets/{asset_id}/floorplan")
def put_plan(asset_id: str, request: Request, body: dict = Body(...)):
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT subtab_id FROM assets WHERE id::text = %s FOR UPDATE",
                    (asset_id,))
        row = cur.fetchone()
        if not row:
            raise Conflict("asset not found")
        out, partners = floorplans.save_plan(cur, asset_id, body)
        subtab_id = str(row[0])
    manifests.sync_subtab(subtab_id)
    manifests.sync_subtabs(partners)
    return out


# --------------------------------------------------------------- portals
class LinkIn(BaseModel):
    target_id: str
    color: str | None = None


class LinkColorIn(BaseModel):
    color: str


@router.get("/api/floorplan/portals")
def list_portals(q: str = "", unlinked: bool = False,
                 exclude_id: str = "", limit: int = 100):
    """Every portal in the library with its plan path and link state - the
    partner picker's search."""
    with db.get_conn() as conn, conn.cursor() as cur:
        return floorplans.list_portals(cur, q, unlinked, exclude_id,
                                       max(1, min(limit, 500)))


@router.post("/api/floorplan/portals/{portal_id}/link")
def link_portal(portal_id: str, body: LinkIn):
    """Pair two portals 1:1 (same plan or any other). Refused while either
    end already has a partner."""
    with db.get_conn() as conn, conn.cursor() as cur:
        ids, color = floorplans.link_portals(cur, portal_id, body.target_id,
                                            body.color)
        subs = floorplans.portal_subtabs(cur, ids)
    manifests.sync_subtabs(subs)
    return {"ok": True, "color": color, "portal_ids": ids, "subtabs": subs}


@router.patch("/api/floorplan/portals/{portal_id}/link")
def set_link_color(portal_id: str, body: LinkColorIn):
    """The pair colour is stored once on the link, so both ends change."""
    with db.get_conn() as conn, conn.cursor() as cur:
        color, ids = floorplans.set_link_color(cur, portal_id, body.color)
        subs = floorplans.portal_subtabs(cur, ids)
    manifests.sync_subtabs(subs)
    return {"ok": True, "color": color, "portal_ids": ids, "subtabs": subs}


@router.delete("/api/floorplan/portals/{portal_id}/link")
def unlink_portal(portal_id: str):
    with db.get_conn() as conn, conn.cursor() as cur:
        ids = floorplans.unlink_portal(cur, portal_id)
        subs = floorplans.portal_subtabs(cur, ids)
    manifests.sync_subtabs(subs)
    return {"ok": True, "portal_ids": ids, "subtabs": subs}

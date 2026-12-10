"""/api objects: the obj_ref read surface (docs/PLAN.md §30).

An obj_ref payload value is a single {"obj_id": uuid} pointing at a tab,
a subtab or an asset - the kind is resolved from the id, so these reads
exist for the target picker (label re-display of a stored reference) and
for search narrowing (MCP + future UI). The flow editor's cascade itself
needs nothing new: tabs/subtabs come from the already-loaded tab tree,
assets from GET /api/subtabs/{id}/assets.

Locator shape (the text/*.json export form is the same minus the ids):
  tab    -> {"id", "kind": "tab",    "ref": "Tab",        "tab"}
  subtab -> {"id", "kind": "subtab", "ref": "Tab/Sub",    "tab",
             "subtab", "tab_id"}
  asset  -> {"id", "kind": "asset",  "ref": "Tab/Sub/asset", "tab",
             "subtab", "asset", "tab_id", "subtab_id"}
plus a display `label` with spaces around the slashes (same look as the
file picker rows) and the parent uuids, so the UI cascade can re-expand
a stored id without searching by name. REST reads carry ids freely; the
export locator (exporter._obj_locators) stays uuid-free by construction.
Names never contain "/", so the ref's segment count re-encodes the kind
for uuid-free documents.
"""
from fastapi import APIRouter, Request

from .. import auth, db, scopes
from ..deps import Conflict

router = APIRouter()


def _locator(kind: str, tab: str, subtab: str | None = None,
             asset: str | None = None, **extra) -> dict:
    parts = [tab] + [p for p in (subtab, asset) if p is not None]
    out = {"kind": kind, "ref": "/".join(parts), "tab": tab}
    if subtab is not None:
        out["subtab"] = subtab
    if asset is not None:
        out["asset"] = asset
    out["label"] = " / ".join(parts)
    out.update(extra)
    return out


@router.get("/api/objects")
def search_objects(request: Request, q: str = "", limit: int = 40):
    """Tabs, subtabs and assets whose name matches q (case-insensitive
    substring; empty q lists tabs then subtabs then assets up to limit).
    Results carry kind + full ref, so a picker can label them. §41: scoped
    accounts only see objects under their tabs."""
    if limit < 1 or limit > 200:
        raise Conflict("limit must be 1-200")
    like = f"%{q}%"
    visible = scopes.visible_tab_ids(auth.current_user(request))
    if visible is not None and not visible:
        return []
    tab_clause = "" if visible is None else " AND t.id::text = ANY(%s)"
    out: list[dict] = []
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(
            f"""SELECT t.id::text AS id, t.name AS name FROM tabs t
                WHERE lower(t.name) LIKE lower(%s){tab_clause}
                ORDER BY lower(t.name) LIMIT %s""",
            (like, *([list(visible)] if visible is not None else []), limit))
        out += [_locator("tab", r["name"], id=r["id"], tab_id=r["id"])
                for r in cur.fetchall()]
        if len(out) < limit:
            cur.execute(
                f"""SELECT s.id::text AS id, t.id::text AS tid, s.name AS name,
                           t.name AS tab
                    FROM subtabs s JOIN tabs t ON t.id = s.tab_id
                    WHERE lower(s.name) LIKE lower(%s){tab_clause}
                    ORDER BY lower(t.name), lower(s.name) LIMIT %s""",
                (like, *([list(visible)] if visible is not None else []),
                 limit - len(out)))
            out += [_locator("subtab", r["tab"], r["name"], id=r["id"],
                             tab_id=r["tid"]) for r in cur.fetchall()]
        if len(out) < limit:
            cur.execute(
                f"""SELECT a.id::text AS id, s.id::text AS sid, t.id::text AS tid,
                           a.name AS name, s.name AS subtab, t.name AS tab
                    FROM assets a
                    JOIN subtabs s ON s.id = a.subtab_id
                    JOIN tabs t ON t.id = s.tab_id
                    WHERE lower(a.name) LIKE lower(%s){tab_clause}
                    ORDER BY lower(t.name), lower(s.name), lower(a.name)
                    LIMIT %s""",
                (like, *([list(visible)] if visible is not None else []),
                 limit - len(out)))
            out += [_locator("asset", r["tab"], r["subtab"], r["name"],
                             id=r["id"], tab_id=r["tid"], subtab_id=r["sid"])
                    for r in cur.fetchall()]
    return out[:limit]


@router.get("/api/objects/{obj_id}")
def get_object(obj_id: str, request: Request):
    """Resolve one obj_id to its labelled locator (tabs first - a uuid is
    unique across all three tables, so only one probe hits)."""
    visible = scopes.visible_tab_ids(auth.current_user(request))

    def hidden(loc: dict) -> dict:
        if visible is not None and loc["tab_id"] not in visible:
            raise Conflict("object not found")   # no existence leak
        return loc

    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute("SELECT id::text AS id, name FROM tabs WHERE id::text = %s",
                    (obj_id,))
        r = cur.fetchone()
        if r:
            return hidden(_locator("tab", r["name"], id=r["id"], tab_id=r["id"]))
        cur.execute(
            """SELECT s.id::text AS id, t.id::text AS tid, s.name AS name,
                      t.name AS tab
               FROM subtabs s JOIN tabs t ON t.id = s.tab_id
               WHERE s.id::text = %s""", (obj_id,))
        r = cur.fetchone()
        if r:
            return hidden(_locator("subtab", r["tab"], r["name"], id=r["id"],
                                   tab_id=r["tid"]))
        cur.execute(
            """SELECT a.id::text AS id, s.id::text AS sid, t.id::text AS tid,
                      a.name AS name, s.name AS subtab, t.name AS tab
               FROM assets a
               JOIN subtabs s ON s.id = a.subtab_id
               JOIN tabs t ON t.id = s.tab_id
               WHERE a.id::text = %s""", (obj_id,))
        r = cur.fetchone()
        if r:
            return hidden(_locator("asset", r["tab"], r["subtab"], r["name"],
                                   id=r["id"], tab_id=r["tid"],
                                   subtab_id=r["sid"]))
    raise Conflict("object not found")

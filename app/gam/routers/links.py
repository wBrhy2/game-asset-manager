"""/api links: cross-object obj_ref relationship map (docs/PLAN.md §42).

Backed by the object_links view (migrations 025/026), a derived, read-only
projection of obj_ref payloads - no stored copy. One query returns every
cross-object link in the library, with edge provenance (field_key,
field_path, segment_kind) for the relationship diagram.
"""
from fastapi import APIRouter, Request

from .. import auth, db, scopes

router = APIRouter()


def _fetch(where: list[str], params: list, *, limit: int = 500) -> list[dict]:
    if limit < 1 or limit > 2000:
        limit = 500
    sql = """SELECT source_value_id::text, source_asset_id::text, source_asset_name,
                    source_subtab_id::text, source_subtab_name, source_subtab_kind,
                    source_tab_id::text, source_tab_name,
                    source_type_id::text, source_type_name, source_type_key,
                    source_value_label,
                    target_id, target_kind,
                    target_tab_id::text, target_tab_name,
                    target_subtab_id::text, target_subtab_name, target_subtab_kind,
                    target_asset_id::text, target_asset_name,
                    target_ref, dangling,
                    field_key, field_path, segment_kind
             FROM object_links"""
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += """ ORDER BY source_tab_name, source_subtab_name, source_asset_name,
                        source_type_name, source_value_label LIMIT %s"""
    params.append(limit)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(sql, tuple(params))
        return [dict(r) for r in cur.fetchall()]


def _visible_clause(request: Request, where: list[str], params: list) -> None:
    visible = scopes.visible_tab_ids(auth.current_user(request))
    if visible is None:
        return
    if not visible:
        # no visible tabs -> no rows
        where.append("FALSE")
        return
    where.append("source_tab_id::text = ANY(%s)")
    params.append(list(visible))


@router.get("/api/links")
def list_links(request: Request,
               asset_id: str = "",
               source_asset_id: str = "",
               target_id: str = "",
               tab_id: str = "",
               source_tab_id: str = "",
               target_tab_id: str = "",
               source_type_key: str = "",
               source_type_name: str = "",
               segment_kind: str = "",
               target_kind: str = "",
               dangling: str = "",
               limit: int = 500):
    """Every obj_ref cross-object link. Filters narrow the result; asset_id /
    tab_id match either side (source or target). segment_kind filters Event
    flow rows (effect, requirement, choice, ...); use "field" for plain
    custom obj_ref fields with no enclosing segment kind."""
    where: list[str] = []
    params: list = []
    _visible_clause(request, where, params)

    if asset_id:
        where.append("(source_asset_id::text = %s OR target_id = %s)")
        params += [asset_id, asset_id]
    if source_asset_id:
        where.append("source_asset_id::text = %s")
        params.append(source_asset_id)
    if target_id:
        where.append("target_id = %s")
        params.append(target_id)
    if tab_id:
        where.append("(source_tab_id::text = %s OR target_tab_id::text = %s)")
        params += [tab_id, tab_id]
    if source_tab_id:
        where.append("source_tab_id::text = %s")
        params.append(source_tab_id)
    if target_tab_id:
        where.append("target_tab_id::text = %s")
        params.append(target_tab_id)
    if source_type_key:
        where.append("source_type_key = %s")
        params.append(source_type_key)
    if source_type_name:
        where.append("source_type_name = %s")
        params.append(source_type_name)
    if segment_kind:
        if segment_kind == "field":
            where.append("segment_kind IS NULL")
        else:
            where.append("segment_kind = %s")
            params.append(segment_kind)
    if target_kind:
        where.append("target_kind = %s")
        params.append(target_kind)
    if dangling.lower() in ("true", "1", "yes"):
        where.append("dangling = true")
    elif dangling.lower() in ("false", "0", "no"):
        where.append("dangling = false")

    return {"links": _fetch(where, params, limit=limit)}

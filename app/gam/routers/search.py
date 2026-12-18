"""/api/search - one global search across every name/label-bearing table
(PLAN §60), plus the field catalog that drives the UI's filter rows."""
from fastapi import APIRouter, Query, Request

from .. import auth, search

router = APIRouter()


@router.get("/api/search/fields")
def search_fields():
    """The searchable-field catalog: stable dotted keys, labels, groups,
    which fields the plain q box covers by default, and the result kinds
    each field narrows. The UI builds its target and + filter selects from
    this - adding a field is one registry line in gam/search.py."""
    return search.catalog()


@router.get("/api/search")
def search_library(request: Request, q: str = "", target: str = "everything",
                   f: list[str] = Query(default=[]), limit: int = 20):
    """Global library search over names, labels, paths, descriptions and
    notes (each field flagged default in the catalog), case-insensitive.
    A value is a substring match; '*' is a wildcard (glob mode). f rows
    ('field:value', repeatable) add AND-ed constraints that NARROW the
    result set to the kinds they apply to - any catalog field can be
    targeted, including capability payload JSON. target scopes the search
    to one level (everything | tab | subtab | asset | file | capability |
    capability_type | template | vocab | floorplan_object_type |
    floorplan_palette | portal); child levels return their owning asset.
    Rows: {kind, id, label, path, tab_id?, subtab_id?, asset_id?, vocab?}."""
    return search.run(auth.current_user(request), q=q, target=target,
                      raw_filters=f, limit=limit)

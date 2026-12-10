"""Cross-domain hooks between the catalog and the capability engine
(docs/PLAN.md §4.6, §15): blank subtabs always own an entries type;
image/text subtabs own a fields type only when a schema is supplied (a
template or explicit entry_fields) — creating a subtab asks no fields.
Assets seed Tags (+ text_body for text kind) and the owned-fields singleton
when one exists. Lives apart from the routers so all callers share one impl."""
from psycopg2.extras import Json

from . import capschema
from .deps import Invalid


def owned_type_name(tab_name: str, sub_name: str, kind: str) -> str:
    return f"{tab_name}/{sub_name} {'entries' if kind == 'blank' else 'fields'}"


def ensure_entry_type(cur, tab_name: str, sub_id: str, sub_name: str,
                      schema: list | None, kind: str = "blank") -> str | None:
    """Create the subtab's owned capability type; None when it gets none:
    image/text with no schema stay field-less until a template or explicit
    fields define them (PLAN §15). Validation happens BEFORE any insert so
    the caller's tx stays clean."""
    if kind == "blank":
        schema = schema if isinstance(schema, list) else []
    else:
        if not schema:
            return None
    problems = capschema.validate_schema(schema)
    if problems:
        raise Invalid([{"field": "entry_fields", "code": "schema", "message": p}
                       for p in problems])
    cardinality = "many" if kind == "blank" else "one"
    name = owned_type_name(tab_name, sub_name, kind)
    # global lower(name) uniqueness: disambiguate against stale owned types
    # left behind by renames of other subtabs
    cur.execute("SELECT 1 FROM capability_types WHERE lower(name) = lower(%s)", (name,))
    if cur.fetchone():
        name = f"{name} {str(sub_id)[:8]}"
    cur.execute(
        """INSERT INTO capability_types (name, cardinality, field_schema, owner_subtab_id)
           VALUES (%s, %s, %s::jsonb, %s) RETURNING id""",
        (name, cardinality, Json(schema), sub_id),
    )
    return cur.fetchone()[0]


def get_owned_type(cur, sub_id: str) -> tuple | None:
    """(type_id, cardinality, field_schema) of the subtab's owned type."""
    cur.execute(
        "SELECT id, cardinality, field_schema FROM capability_types "
        "WHERE owner_subtab_id = %s ORDER BY created_at",
        (sub_id,),
    )
    return cur.fetchone()


def seed_entry_instance(cur, type_id: str, schema: list, asset_id: str) -> None:
    """One defaults-filled instance of a singleton type on an asset. Existence
    is pre-checked: a BEFORE-INSERT trigger still fires on ON CONFLICT skips."""
    cur.execute(
        "SELECT 1 FROM capability_values WHERE asset_id = %s AND type_id = %s AND label = ''",
        (asset_id, type_id),
    )
    if cur.fetchone():
        return
    payload = capschema.apply_defaults(schema or [], {})
    cur.execute(
        """INSERT INTO capability_values (asset_id, type_id, label, payload)
           VALUES (%s, %s, '', %s::jsonb)""",
        (asset_id, type_id, Json(payload)),
    )


def seed_text_body(cur, asset_id: str) -> None:
    """Every asset in a kind=text subtab starts with an empty text body."""
    cur.execute("SELECT id FROM capability_types WHERE builtin_key = 'text_body'")
    row = cur.fetchone()
    if not row:
        return
    cur.execute(
        """INSERT INTO capability_values (asset_id, type_id, label, payload)
           VALUES (%s, %s, '', '{"body":"","format":"markdown"}'::jsonb)
           ON CONFLICT (asset_id, type_id, label) DO NOTHING""",
        (asset_id, row[0]),
    )


def ensure_anim_strip(cur, asset_id: str) -> None:
    """Animation clips index into a sprite strip grid: adding one to an asset
    without a strip definition seeds a defaults-filled one (PLAN §15)."""
    cur.execute(
        """SELECT 1 FROM capability_values cv
           JOIN capability_types ct ON ct.id = cv.type_id
           WHERE cv.asset_id = %s AND ct.builtin_key = 'sprite_strip'""",
        (asset_id,),
    )
    if cur.fetchone():
        return
    cur.execute(
        "SELECT id, field_schema FROM capability_types WHERE builtin_key = 'sprite_strip'")
    row = cur.fetchone()
    if row:
        seed_entry_instance(cur, row[0], row[1], asset_id)


def seed_asset_defaults(cur, sub_id: str, kind: str, asset_id: str) -> None:
    """Lightweight starters at asset creation (PLAN §15): text bodies, tags on
    image/text, and the owned-fields singleton when the subtab has one."""
    if kind == "floorplan":
        from . import floorplans
        floorplans.seed_asset(cur, asset_id)
        return
    if kind == "text":
        seed_text_body(cur, asset_id)
    if kind in ("image", "text"):
        cur.execute("SELECT id FROM capability_types WHERE builtin_key = 'tags'")
        tags_type = cur.fetchone()
        if tags_type:
            cur.execute(
                """INSERT INTO capability_values (asset_id, type_id, label, payload)
                   VALUES (%s, %s, '', '{"values":[]}'::jsonb)
                   ON CONFLICT (asset_id, type_id, label) DO NOTHING""",
                (asset_id, tags_type[0]),
            )
        owned = get_owned_type(cur, sub_id)
        if owned and owned[1] == "one":
            seed_entry_instance(cur, owned[0], owned[2], asset_id)

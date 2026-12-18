"""Global library search (PLAN §60).

One query over every name/label-bearing table, driven by an explicit field
catalog: each entry names the SQL expression it searches, so request text
never reaches an identifier. Matching is case-insensitive per column:

- a plain value is a substring match (%value%)
- '*' switches to glob mode: escape, then '*' -> '%' (LIKE is anchored to
  the whole value, so *ont.* means "contains ont followed immediately by
  a dot", not "contains ont and a dot somewhere")

Filters compose with AND and NARROW the result set: a field only applies to
the result kinds its ENTITY_KINDS entry lists (a capability payload filter
keeps asset rows only, a tab field keeps every tab-scoped kind). The q box
searches each field the catalog flags default=True, restricted to the
selected target's own level when one is picked.
"""
import re

from . import db, scopes
from .deps import Invalid

MAX_FILTERS = 8

# ---------------------------------------------------------------- catalog
# entity -> result kinds a field of that entity applies to. Explicit on
# purpose: the filter must narrow to the entity's owner rows, never leak a
# child match into its ancestors (payload -> asset, but not subtab/tab).
ENTITY_KINDS = {
    "tab": ["tab", "subtab", "asset"],
    "subtab": ["subtab", "asset"],
    "asset": ["asset"],
    "file": ["asset"],
    "capability": ["asset"],
    "cap_type": ["capability_type"],
    "template": ["template"],
    "vocab": ["vocab"],
    "fp_type": ["floorplan_object_type"],
    "fp_palette": ["floorplan_palette"],
    "portal": ["portal"],
}

# Every searchable field. key is the stable wire contract (UI + MCP); expr
# uses the aliases declared per source below. default=True means the plain q
# box covers it; payload/json fields stay opt-in filter rows.
FIELDS: list[dict] = [
    {"key": "tab.name", "label": "Tab name", "group": "Tab", "entity": "tab",
     "expr": "t.name", "default": True},
    {"key": "tab.notes", "label": "Tab notes", "group": "Tab", "entity": "tab",
     "expr": "t.notes", "default": True},
    {"key": "subtab.name", "label": "Subtab name", "group": "Subtab",
     "entity": "subtab", "expr": "s.name", "default": True},
    {"key": "subtab.kind", "label": "Subtab kind", "group": "Subtab",
     "entity": "subtab", "expr": "s.kind", "default": False},
    {"key": "subtab.display", "label": "Subtab display", "group": "Subtab",
     "entity": "subtab", "expr": "s.display", "default": False},
    {"key": "subtab.config", "label": "Subtab config", "group": "Subtab",
     "entity": "subtab", "expr": "s.config::text", "default": False},
    {"key": "asset.name", "label": "Asset name", "group": "Asset",
     "entity": "asset", "expr": "a.name", "default": True},
    {"key": "asset.description", "label": "Asset description", "group": "Asset",
     "entity": "asset", "expr": "a.description", "default": True},
    {"key": "file.path", "label": "File path", "group": "File", "entity": "file",
     "expr": "f.path", "default": True},
    {"key": "file.role", "label": "File role", "group": "File", "entity": "file",
     "expr": "f.role", "default": False},
    {"key": "file.ext", "label": "File extension", "group": "File",
     "entity": "file", "expr": "f.ext", "default": False},
    {"key": "capability.label", "label": "Capability label", "group": "Capability",
     "entity": "capability", "expr": "cv.label", "default": True},
    {"key": "capability.payload", "label": "Capability data", "group": "Capability",
     "entity": "capability", "expr": "cv.payload::text", "default": False},
    {"key": "capability_type.name", "label": "Type name",
     "group": "Capability type", "entity": "cap_type", "expr": "ct.name",
     "default": True},
    {"key": "capability_type.cardinality", "label": "Type cardinality",
     "group": "Capability type", "entity": "cap_type", "expr": "ct.cardinality",
     "default": False},
    {"key": "capability_type.runner", "label": "Type runner",
     "group": "Capability type", "entity": "cap_type", "expr": "ct.runner",
     "default": False},
    {"key": "template.name", "label": "Template name", "group": "Template",
     "entity": "template", "expr": "st.name", "default": True},
    {"key": "template.kind", "label": "Template kind", "group": "Template",
     "entity": "template", "expr": "st.kind", "default": False},
    {"key": "vocab.namespace", "label": "Namespace", "group": "Values",
     "entity": "vocab", "expr": "ve.vocab", "default": True},
    {"key": "vocab.value", "label": "Value", "group": "Values",
     "entity": "vocab", "expr": "ve.value", "default": True},
    {"key": "vocab.note", "label": "Value note", "group": "Values",
     "entity": "vocab", "expr": "ve.note", "default": True},
    {"key": "vocab.description", "label": "Namespace description",
     "group": "Values", "entity": "vocab",
     "expr": "(SELECT vd.description FROM vocab_descriptions vd WHERE vd.vocab = ve.vocab)",
     "default": True},
    {"key": "floorplan_type.name", "label": "Object type name",
     "group": "Floorplan", "entity": "fp_type", "expr": "fot.name",
     "default": True},
    {"key": "floorplan_type.category", "label": "Object category",
     "group": "Floorplan", "entity": "fp_type", "expr": "fot.category",
     "default": False},
    {"key": "floorplan_type.symbol", "label": "Overlay glyph",
     "group": "Floorplan", "entity": "fp_type", "expr": "fot.symbol",
     "default": False},
    {"key": "floorplan_palette.name", "label": "Palette name",
     "group": "Floorplan", "entity": "fp_palette", "expr": "fp.name",
     "default": True},
    {"key": "portal.name", "label": "Portal name", "group": "Floorplan",
     "entity": "portal", "expr": "p.name", "default": True},
    {"key": "portal.label", "label": "Portal label", "group": "Floorplan",
     "entity": "portal", "expr": "p.label", "default": True},
]
FIELD_BY_KEY = {f["key"]: f for f in FIELDS}

# ---------------------------------------------------------------- sources
# One query per result kind. direct: entity -> alias joined 1:1 (the row IS
# that entity or one of its ancestors). exists: entity -> (FROM fragment,
# join predicate) for child entities, evaluated as EXISTS.
SOURCES: list[dict] = [
    {
        "kind": "tab",
        "from": "tabs t",
        "direct": {"tab": "t"},
        "exists": {},
        "select": "t.id::text AS id, t.name AS label, '' AS path, "
                  "t.id::text AS tab_id, NULL::text AS subtab_id, "
                  "NULL::text AS asset_id, NULL::text AS vocab",
        "order": "lower(t.name)",
        "scope": "t.id::text = ANY(%s)",
    },
    {
        "kind": "subtab",
        "from": "subtabs s JOIN tabs t ON t.id = s.tab_id",
        "direct": {"subtab": "s", "tab": "t"},
        "exists": {},
        "select": "s.id::text AS id, s.name AS label, t.name AS path, "
                  "t.id::text AS tab_id, s.id::text AS subtab_id, "
                  "NULL::text AS asset_id, NULL::text AS vocab",
        "order": "lower(t.name), lower(s.name)",
        "scope": "t.id::text = ANY(%s)",
    },
    {
        "kind": "asset",
        "from": "assets a JOIN subtabs s ON s.id = a.subtab_id "
                "JOIN tabs t ON t.id = s.tab_id",
        "direct": {"asset": "a", "subtab": "s", "tab": "t"},
        "exists": {"file": ("files f", "f.asset_id = a.id"),
                   "capability": ("capability_values cv", "cv.asset_id = a.id")},
        "select": "a.id::text AS id, a.name AS label, "
                  "t.name || ' / ' || s.name AS path, t.id::text AS tab_id, "
                  "s.id::text AS subtab_id, a.id::text AS asset_id, "
                  "NULL::text AS vocab",
        "order": "lower(t.name), lower(s.name), lower(a.name)",
        "scope": "t.id::text = ANY(%s)",
    },
    {
        "kind": "capability_type",
        "from": "capability_types ct "
                "LEFT JOIN subtabs s ON s.id = ct.owner_subtab_id "
                "LEFT JOIN tabs t ON t.id = s.tab_id",
        "direct": {"cap_type": "ct"},
        "exists": {},
        "select": "ct.id::text AS id, ct.name AS label, "
                  "COALESCE(t.name || ' / ' || s.name, 'Capability types') AS path, "
                  "t.id::text AS tab_id, s.id::text AS subtab_id, "
                  "NULL::text AS asset_id, NULL::text AS vocab",
        "order": "lower(ct.name)",
        # global types stay readable to tab-scoped accounts, owned ones follow
        # their subtab's tab
        "scope": "(t.id IS NULL OR t.id::text = ANY(%s))",
    },
    {
        "kind": "template",
        "from": "subtab_templates st",
        "direct": {"template": "st"},
        "exists": {},
        "select": "st.id::text AS id, st.name AS label, 'Templates' AS path, "
                  "NULL::text AS tab_id, NULL::text AS subtab_id, "
                  "NULL::text AS asset_id, NULL::text AS vocab",
        "order": "lower(st.name)",
        "scope": None,
    },
    {
        "kind": "vocab",
        "from": "vocab_entries ve",
        "direct": {"vocab": "ve"},
        "exists": {},
        "select": "ve.id::text AS id, ve.value AS label, "
                  "'Values / ' || ve.vocab AS path, NULL::text AS tab_id, "
                  "NULL::text AS subtab_id, NULL::text AS asset_id, "
                  "ve.vocab AS vocab",
        "order": "lower(ve.vocab), lower(ve.value)",
        "scope": None,
    },
    {
        "kind": "floorplan_object_type",
        "from": "floorplan_object_types fot",
        "direct": {"fp_type": "fot"},
        "exists": {},
        "select": "fot.id::text AS id, fot.name AS label, "
                  "'Floorplan objects / ' || fot.category AS path, "
                  "NULL::text AS tab_id, NULL::text AS subtab_id, "
                  "NULL::text AS asset_id, NULL::text AS vocab",
        "order": "lower(fot.name)",
        "scope": None,
    },
    {
        "kind": "floorplan_palette",
        "from": "floorplan_palettes fp",
        "direct": {"fp_palette": "fp"},
        "exists": {},
        "select": "fp.id::text AS id, fp.name AS label, "
                  "'Floorplan palettes' AS path, NULL::text AS tab_id, "
                  "NULL::text AS subtab_id, NULL::text AS asset_id, "
                  "NULL::text AS vocab",
        "order": "lower(fp.name)",
        "scope": None,
    },
    {
        "kind": "portal",
        "from": "floorplan_portals p JOIN assets a ON a.id = p.asset_id "
                "JOIN subtabs s ON s.id = a.subtab_id "
                "JOIN tabs t ON t.id = s.tab_id",
        "direct": {"portal": "p"},
        "exists": {},
        "select": "p.id::text AS id, p.name AS label, "
                  "t.name || ' / ' || s.name || ' / ' || a.name AS path, "
                  "t.id::text AS tab_id, s.id::text AS subtab_id, "
                  "a.id::text AS asset_id, NULL::text AS vocab",
        "order": "lower(t.name), lower(s.name), lower(a.name), lower(p.name)",
        "scope": "t.id::text = ANY(%s)",
    },
]
SOURCE_BY_KIND = {s["kind"]: s for s in SOURCES}

# Target selector: which result kinds each level returns. Child levels still
# return their owning asset (the row a user acts on); the target only scopes
# q's default fields and the filter catalog the UI offers.
TARGET_KINDS = {
    "tab": ["tab"],
    "subtab": ["subtab"],
    "asset": ["asset"],
    "file": ["asset"],
    "capability": ["asset"],
    "capability_type": ["capability_type"],
    "template": ["template"],
    "vocab": ["vocab"],
    "floorplan_object_type": ["floorplan_object_type"],
    "floorplan_palette": ["floorplan_palette"],
    "portal": ["portal"],
}

# ----------------------------------------------------------------- helpers
_LIKE_ESC = re.compile(r"([\\%_])")


def like_pattern(text: str) -> str | None:
    """SQL LIKE pattern for one search value (None = match nothing).

    No '*': substring. With '*': glob mode - the value is escaped first,
    then each '*' widens to '%'; LIKE anchors the pattern to the whole
    column value, which gives the glob its exact semantics. A bare '*'
    (no literal left) is refused: it would match every row.
    """
    text = (text or "").strip()
    if not text:
        return None
    esc = _LIKE_ESC.sub(r"\\\1", text)
    if "*" in text:
        if not text.replace("*", "").strip():
            return None
        return esc.replace("*", "%")
    return f"%{esc}%"


def catalog() -> list[dict]:
    """The field catalog the UI builds its selects from (stable contract)."""
    return [{"key": f["key"], "label": f["label"], "group": f["group"],
             "default": bool(f["default"]),
             "applies_to": ENTITY_KINDS[f["entity"]]} for f in FIELDS]


def parse_filters(raw: list[str]) -> list[tuple[dict, str]]:
    """'field:value' rows -> [(field, pattern)]; unknown keys are 422,
    blank values are dropped (a + row exists before it is typed into)."""
    if len(raw) > MAX_FILTERS:
        raise Invalid([{"field": "f", "code": "too_many",
                        "message": f"at most {MAX_FILTERS} filters"}])
    out = []
    for item in raw:
        key, sep, value = (item or "").partition(":")
        f = FIELD_BY_KEY.get(key)
        if f is None or not sep:
            raise Invalid([{"field": "f", "code": "unknown",
                            "message": f"unknown filter field '{key}' "
                                       "(see /api/search/fields)"}])
        pat = like_pattern(value)
        if pat is not None:
            out.append((f, pat))
    return out


def _field_cond(src: dict, field: dict, pattern: str) -> tuple[str, list]:
    """One field filter as SQL against a source query (FALSE = the source
    cannot satisfy it, which narrows it away)."""
    ent = field["entity"]
    if ent in src["direct"]:
        return f"lower({field['expr']}) LIKE lower(%s)", [pattern]
    if ent in src["exists"]:
        table, join = src["exists"][ent]
        return (f"EXISTS (SELECT 1 FROM {table} WHERE {join} "
                f"AND lower({field['expr']}) LIKE lower(%s))", [pattern])
    return "FALSE", []


def _q_fields(target: str) -> list[dict]:
    if target == "everything":
        return [f for f in FIELDS if f["default"]]
    return [f for f in FIELDS if f["default"] and f["entity"] == target]


def _query(cur, kind: str, q_pat: str | None, filters: list, target: str,
           visible: set | None, limit: int) -> list[dict]:
    src = SOURCE_BY_KIND[kind]
    conds: list[str] = []
    params: list = []
    select_params: list = []
    if q_pat is not None:
        ors, or_params = [], []
        for f in _q_fields(target):
            if kind not in ENTITY_KINDS[f["entity"]]:
                continue
            c, p = _field_cond(src, f, q_pat)
            if c == "FALSE":
                continue
            ors.append(c)
            or_params.extend(p)
        if not ors:
            return []          # nothing at this level can match q
        conds.append("(" + " OR ".join(ors) + ")")
        params.extend(or_params)
    for f, pat in filters:
        c, p = _field_cond(src, f, pat)
        conds.append(c)
        params.extend(p)
    # append the matched capability's type name to the asset path: only when
    # a capability filter is active, one lateral lookup per row
    cap_pat = next((pat for f, pat in filters if f["entity"] == "capability"),
                   None)
    select = src["select"]
    if kind == "asset" and cap_pat is not None:
        select += (", (SELECT ct2.name FROM capability_values cv2 "
                   "JOIN capability_types ct2 ON ct2.id = cv2.type_id "
                   "WHERE cv2.asset_id = a.id "
                   "AND lower(cv2.payload::text) LIKE lower(%s) "
                   "ORDER BY ct2.name LIMIT 1) AS cap_hit")
        select_params.append(cap_pat)
    sql = f"SELECT {select} FROM {src['from']}"
    where = list(conds)
    if visible is not None and src["scope"]:
        where.append(src["scope"])
        params.append(list(visible))
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += f" ORDER BY {src['order']} LIMIT %s"
    cur.execute(sql, (*select_params, *params, limit))
    out = []
    for r in cur.fetchall():
        row = dict(r)
        hit = row.pop("cap_hit", None)
        if hit:
            row["path"] = f"{row['path']} · {hit}"
        row.pop("kind", None)
        out.append(row)
    return out


def _merge(groups: list[list[dict]], kinds: list[str], limit: int) -> list[dict]:
    """Round-robin across kinds so one noisy source cannot starve the rest."""
    out = []
    while len(out) < limit and any(groups):
        for kind, g in zip(kinds, groups):
            if g and len(out) < limit:
                out.append({"kind": kind, **g.pop(0)})
    return out


def run(user, q: str = "", target: str = "everything",
        raw_filters: list[str] | None = None, limit: int = 20) -> list[dict]:
    limit = max(1, min(int(limit or 20), 100))
    q_pat = like_pattern(q)
    filters = parse_filters(raw_filters or [])
    if q_pat is None and not filters:
        return []
    if target != "everything" and target not in TARGET_KINDS:
        raise Invalid([{"field": "target", "code": "unknown",
                        "message": "target must be everything or one of: "
                                   + ", ".join(TARGET_KINDS)}])
    kinds = list(SOURCE_BY_KIND) if target == "everything" else TARGET_KINDS[target]
    # tab scopes only prune tab-scoped sources; the global registries stay
    # readable (same as their REST reads), so an empty scope is no early exit
    visible = scopes.visible_tab_ids(user)
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        groups = [_query(cur, kind, q_pat, filters, target, visible, limit)
                  for kind in kinds]
    return _merge(groups, kinds, limit)

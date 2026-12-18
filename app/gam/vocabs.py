"""Vocabulary namespaces as the game-side value registry (docs/PLAN.md §24).

vocab_entries is the small normalized key+value table the whole product
shares: one row per (vocab, value), UNIQUE (vocab, value), membership
enforced by capschema (the one validation path). This module adds what a
registry needs on top of the CRUD already in routers/caps.py:

- namespaces(): the Values screen view: every namespace (declared by a
  capability type or subtab template schema, holding rows, or carrying a
  description row), its values with usage counts + notes, the namespace
  description, and where the namespace is declared (PLAN §29).
- rename(): change a registered value and cascade into every payload that
  references it, guided by the declaring schemas (exact, not text search).
- usage() / count_in(): how many payload occurrences still reference a
  value: the deletion guard (in-use entries cannot be deleted).
- kinds() / set_kind(): the §25 value typing: an optional kind row
  (int | string | bool) per entry, and check_var_payloads(): the payload
  hook that makes every game_var param paired with an amount honour the
  variable's registered type.

The walker is schema-guided: a "vocab"/"tags" field only matches when the
field actually declares that namespace, and groups recurse to their items,
so same-named keys elsewhere in a payload never false-positive.
"""
from __future__ import annotations

from psycopg2.extras import Json

from . import db

VAR_VOCAB = "game_var"
VAR_KINDS = ("int", "string", "bool")

# Vocabularies that are app machinery: the built-in rows below them are
# fixed options of the built-in capability schemas (sprite strip /
# animation clip direction, text body format, event segment kind), not
# game data. The Values screen (?manageable=1) hides those built-in rows,
# and a structural namespace with nothing left disappears from the
# listing - custom values minted into event_segment_kind by event forms
# still show and stay manageable there. A hard-coded trio, not derived
# from declared_by: game_var is also declared only by the Event built-in
# yet is the registry the screen exists for. The raw listing (and the
# MCP view) stays complete; dropdowns and inline minting resolve through
# GET /api/vocab/{name}, which is never filtered.
STRUCTURAL_VOCABS = frozenset({"event_segment_kind", "play_direction",
                               "text_format"})


def iter_vocab_fields(schema, _depth=0):
    """Yield (kind, vocab_name) for every vocab/tags field in a schema,
    recursing into group subfields. kind is 'vocab' | 'tags'."""
    if _depth > 8:
        return
    for f in schema or []:
        if not isinstance(f, dict):
            continue
        t = f.get("type")
        if t in ("vocab", "tags") and f.get("vocab"):
            yield t, f["vocab"]
        elif t == "group":
            yield from iter_vocab_fields(f.get("fields"), _depth + 1)


def declares(schema, vocab: str) -> bool:
    return any(v == vocab for _, v in iter_vocab_fields(schema))


def _rewrite(obj, fields, vocab: str, old: str, new: str) -> int:
    """Mutate obj (a payload dict) in place where `fields` (schema) declare
    `vocab`; return the number of replaced occurrences."""
    n = 0
    for f in fields or []:
        if not isinstance(f, dict):
            continue
        k = f.get("key")
        if not k or k not in obj:
            continue
        t, v = f.get("type"), obj[k]
        if t in ("vocab", "tags") and f.get("vocab") == vocab:
            if t == "vocab" and v == old:
                obj[k] = new
                n += 1
            elif t == "tags" and isinstance(v, list):
                hits = sum(1 for x in v if x == old)
                if hits:
                    obj[k] = [new if x == old else x for x in v]
                    n += hits
        elif t == "group" and isinstance(v, list):
            sub = f.get("fields") or []
            for item in v:
                if isinstance(item, dict):
                    n += _rewrite(item, sub, vocab, old, new)
    return n


def _count(obj, fields, vocab: str, value: str) -> int:
    """Occurrences of `value` in obj at fields declaring `vocab`."""
    n = 0
    for f in fields or []:
        if not isinstance(f, dict):
            continue
        k = f.get("key")
        if not k or k not in obj:
            continue
        t, v = f.get("type"), obj[k]
        if t in ("vocab", "tags") and f.get("vocab") == vocab:
            if t == "vocab":
                n += 1 if v == value else 0
            elif isinstance(v, list):
                n += sum(1 for x in v if x == value)
        elif t == "group" and isinstance(v, list):
            sub = f.get("fields") or []
            for item in v:
                if isinstance(item, dict):
                    n += _count(item, sub, vocab, value)
    return n


def namespaces(manageable: bool = False) -> list[dict]:
    """Full Values-screen listing: every namespace, its declared usage, and
    each registered value with an instance count.

    manageable=True is the curated Values-screen view: built-in rows of
    structural namespaces are dropped and emptied structural cards are
    omitted (see STRUCTURAL_VOCABS above)."""
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(
            """SELECT id, name, builtin_key, field_schema FROM capability_types""")
        types = [dict(r) for r in cur.fetchall()]
        cur.execute("""SELECT id, name, field_schema FROM subtab_templates
                       WHERE field_schema <> '[]'::jsonb""")
        templates = [dict(r) for r in cur.fetchall()]
        cur.execute(
            """SELECT e.id, e.vocab, e.value, e.is_builtin, e.note, t.kind
               FROM vocab_entries e
               LEFT JOIN vocab_entry_types t ON t.entry_id = e.id
               ORDER BY e.vocab, e.is_builtin DESC, lower(e.value)""")
        rows = [dict(r) for r in cur.fetchall()]
        cur.execute("SELECT vocab, description FROM vocab_descriptions")
        descs = {r["vocab"]: r["description"] for r in cur.fetchall()}
        cur.execute(
            """SELECT ct.field_schema AS schema, cv.payload AS payload
               FROM capability_values cv JOIN capability_types ct ON ct.id = cv.type_id""")
        payloads = [(r["schema"], r["payload"]) for r in cur.fetchall()]
        # spawn mechanisms are the second payload carrier (PLAN §59)
        cur.execute("SELECT field_schema FROM capability_types WHERE builtin_key = 'event'")
        ev = cur.fetchone()
        if ev:
            cur.execute("SELECT mechanism FROM floorplan_spawns")
            payloads += [(ev["field_schema"], r["mechanism"]) for r in cur.fetchall()]

    ns: dict[str, dict] = {}

    def slot(name: str) -> dict:
        if name not in ns:
            ns[name] = {"vocab": name, "values": [], "declared_by": [],
                        "instances": 0, "description": ""}
        return ns[name]

    def declare(name: str, entry: dict) -> None:
        # nested group levels yield the same namespace once per level (the
        # Event schema declares game_var four times): one row per declarer,
        # order preserved, keyed on (kind, name)
        d = slot(name)
        for e in d["declared_by"]:
            if e["kind"] == entry["kind"] and e["name"] == entry["name"]:
                return
        d["declared_by"].append(entry)

    for t in types:
        for _kind, v in iter_vocab_fields(t["field_schema"]):
            declare(v, {"kind": "capability_type", "name": t["name"],
                        "builtin_key": t["builtin_key"]})
    for tpl in templates:
        for _kind, v in iter_vocab_fields(tpl["field_schema"]):
            declare(v, {"kind": "template", "name": tpl["name"],
                        "builtin_key": None})
    for r in rows:
        slot(r["vocab"])["values"].append(
            {"id": str(r["id"]), "value": r["value"],
             "is_builtin": r["is_builtin"], "kind": r["kind"],
             "note": r["note"], "uses": 0, "occurrences": 0})
    # §29: a description row keeps a namespace listed even with no values
    # yet (that is how the Values screen "new namespace" form works); an
    # empty stored description means nothing to keep alive.
    for name, text in descs.items():
        if text:
            slot(name)["description"] = text

    # usage: schema-guided count of every registered value's occurrences
    for schema, payload in payloads:
        if not isinstance(payload, dict):
            continue
        # the flow schema yields each namespace once per nesting level and
        # _count re-walks the whole schema per yield: count each namespace
        # once per payload, not once per declaration site
        for v in {v for _kind, v in iter_vocab_fields(schema)}:
            d = slot(v)
            for ent in d["values"]:
                n = _count(payload, schema, v, ent["value"])
                if n:
                    ent["occurrences"] += n
                    ent["uses"] += 1
                    d["instances"] += 1

    # the delete guard (in-use values cannot be deleted) keeps registered
    # namespaces complete, so every payload reference is visible here
    out = sorted(ns.values(), key=lambda d: d["vocab"])
    if manageable:
        kept = []
        for d in out:
            if d["vocab"] in STRUCTURAL_VOCABS:
                # a custom-minted value keeps the card alive (and its
                # instances count refers to the namespace, not just the
                # shown rows); a built-ins-only card disappears
                d["values"] = [v for v in d["values"] if not v["is_builtin"]]
                if not d["values"]:
                    continue
            kept.append(d)
        out = kept
    return out


def count_in(payload: dict, schema, vocab: str, value: str) -> int:
    """Public single-payload occurrence count (deletion guard)."""
    return _count(payload, schema, vocab, value)


# ------------------------------------------------------------ value typing
# PLAN §25: a game_var's registered kind decides what an amount referencing
# it may hold. Entries without a type row (non-game_var namespaces, or a
# value minted without kind) read as "int": the pre-§25 amount behaviour,
# which 020 also backfills for every existing game_var row.
_VAR_AMOUNT_SHAPE = {
    "int": (lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "a number"),
    "string": (lambda v: isinstance(v, str), "text"),
    "bool": (lambda v: isinstance(v, bool), "true/false"),
}


def kinds(vocab_name: str) -> dict[str, str]:
    """value -> kind for one namespace (untyped entries default to int)."""
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT e.value, t.kind
               FROM vocab_entries e
               LEFT JOIN vocab_entry_types t ON t.entry_id = e.id
               WHERE e.vocab = %s""", (vocab_name,))
        return {v: (k or "int") for v, k in cur.fetchall()}


def set_kind(entry_id: str, kind: str | None) -> None:
    """Upsert an entry's type row; kind=None deletes it (back to the int
    default). The kind travels with the row on rename (vocabs.rename never
    touches it)."""
    if kind is not None and kind not in VAR_KINDS:
        raise ValueError(f"kind must be one of: {', '.join(VAR_KINDS)}")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM vocab_entries WHERE id = %s", (entry_id,))
        if not cur.fetchone():
            raise LookupError("vocab entry not found")
        if kind is None:
            cur.execute("DELETE FROM vocab_entry_types WHERE entry_id = %s",
                        (entry_id,))
        else:
            cur.execute(
                """INSERT INTO vocab_entry_types (entry_id, kind)
                   VALUES (%s, %s)
                   ON CONFLICT (entry_id) DO UPDATE SET kind = EXCLUDED.kind""",
                (entry_id, kind))


def _check_vars(obj, fields, table, path, errors, _depth=0) -> None:
    """_rewrite-style walk: only group ITEMS are inspected; an item whose
    sub-schema pairs a game_var vocab field with an amount field gets its
    amount checked against that variable's registered kind."""
    if _depth > 8:
        return
    for f in fields or []:
        if not isinstance(f, dict) or f.get("type") != "group":
            continue
        k = f.get("key")
        v = obj.get(k) if k else None
        if not k or not isinstance(v, list):
            continue
        sub = f.get("fields") or []
        param_key = amount_key = None
        for sf in sub:
            if not isinstance(sf, dict):
                continue
            if sf.get("type") == "vocab" and sf.get("vocab") == VAR_VOCAB:
                param_key = sf.get("key")
            elif sf.get("key") == "amount":
                amount_key = "amount"
        for i, item in enumerate(v):
            if not isinstance(item, dict):
                continue
            ipath = f"{path}.{k}[{i}]" if path else f"{k}[{i}]"
            if param_key and amount_key:
                var, amt = item.get(param_key), item.get(amount_key)
                # empty (absent/null amount) stays valid: a draft row; an
                # unregistered var gets no error here (vocab_unknown does)
                if isinstance(var, str) and var and amt is not None:
                    kind = table.get(var)
                    shape = _VAR_AMOUNT_SHAPE.get(kind or "")
                    if shape and not shape[0](amt):
                        errors.append({
                            "field": f"{ipath}.{amount_key}",
                            "code": "var_type",
                            "message": f"amount for '{var}' must be "
                                       f"{shape[1]} (variable type: {kind})"})
            _check_vars(item, sub, table, ipath, errors, _depth + 1)


def check_var_payloads(schema, payload) -> list[dict]:
    """Payload type hook (PLAN §25), run after capschema.validate_payload:
    [{field, code, message}, ...] for amounts that contradict the kind of
    the game_var they move. Schemas not declaring game_var cost one cheap
    walk and no query."""
    if not isinstance(payload, dict) or not declares(schema, VAR_VOCAB):
        return []
    table = kinds(VAR_VOCAB)
    if not table:
        return []
    errors: list[dict] = []
    _check_vars(payload, schema, table, "", errors)
    return errors


def _spawn_mechanisms(cur, vocab: str):
    """(schema, [(spawn id, subtab id, mechanism)]) for spawns whose Event
    schema declares `vocab`. The second payload carrier beside
    capability_values (PLAN §59). A plain sibling cursor keeps the rows
    tuples whatever cursor factory the caller used."""
    with cur.connection.cursor() as plain:
        plain.execute("SELECT field_schema FROM capability_types "
                      "WHERE builtin_key = 'event'")
        row = plain.fetchone()
        if not row:
            return None, []
        schema = row[0]
        if not declares(schema, vocab):
            return schema, []
        plain.execute("""SELECT sp.id::text, a.subtab_id::text, sp.mechanism
                         FROM floorplan_spawns sp
                         JOIN assets a ON a.id = sp.asset_id""")
        return schema, plain.fetchall()


def usage(vocab: str, value: str) -> dict:
    """{"occurrences": int, "instances": int} for one registered value."""
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(
            """SELECT ct.field_schema AS schema, cv.payload AS payload
               FROM capability_values cv
               JOIN capability_types ct ON ct.id = cv.type_id
               WHERE ct.field_schema::text LIKE %s""",
            (f'%"{vocab}"%',))
        occurrences = instances = 0
        for r in cur.fetchall():
            if not isinstance(r["payload"], dict) or not declares(r["schema"], vocab):
                continue
            n = _count(r["payload"], r["schema"], vocab, value)
            occurrences += n
            instances += 1 if n else 0
        schema, spawns = _spawn_mechanisms(cur, vocab)
        for _sid, _sub, payload in spawns:
            if not isinstance(payload, dict):
                continue
            n = _count(payload, schema, vocab, value)
            occurrences += n
            instances += 1 if n else 0
    return {"occurrences": occurrences, "instances": instances}


def rename(entry_id: str, new_value: str) -> dict:
    """Rename a registered value and cascade into every payload that
    references it (one transaction), then re-sync the touched subtabs'
    manifests (M6 rule: every committed mutation re-syncs)."""
    new_value = (new_value or "").strip()
    if not new_value or len(new_value) > 64:
        raise ValueError("1-64 chars required")
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT vocab, value, is_builtin FROM vocab_entries "
                        "WHERE id = %s FOR UPDATE", (entry_id,))
            row = cur.fetchone()
            if not row:
                raise LookupError("vocab entry not found")
            vocab, old = row[0], row[1]
            # constitution (PLAN §0): per-namespace uniqueness is
            # case-insensitive; the db UNIQUE(vocab, value) is byte-exact,
            # so the CI rule lives in the API layer (mirrors add_vocab)
            cur.execute("SELECT 1 FROM vocab_entries WHERE vocab = %s "
                        "AND lower(value) = lower(%s) AND id <> %s",
                        (vocab, new_value, entry_id))
            if cur.fetchone():
                raise FileExistsError(
                    f"'{new_value}' is already registered in {vocab}")
            cur.execute("UPDATE vocab_entries SET value = %s WHERE id = %s",
                        (new_value, entry_id))
            cur.execute(
                """SELECT ct.id, cv.id, a.subtab_id, cv.payload
                   FROM capability_types ct
                   JOIN capability_values cv ON cv.type_id = ct.id
                   JOIN assets a ON a.id = cv.asset_id
                   WHERE ct.field_schema::text LIKE %s""",
                (f'%"{vocab}"%',))
            value_rows = cur.fetchall()
            cur.execute("SELECT id, field_schema FROM capability_types "
                        "WHERE field_schema::text LIKE %s", (f'%"{vocab}"%',))
            schemas = {str(t): s for t, s in cur.fetchall()}
            touched_subtabs: set[str] = set()
            renamed_instances = occurrences = 0
            for type_id, value_id, subtab_id, payload in value_rows:
                schema = schemas.get(str(type_id))
                if not isinstance(payload, dict) or not declares(schema, vocab):
                    continue
                n = _rewrite(payload, schema, vocab, old, new_value)
                if n:
                    cur.execute(
                        "UPDATE capability_values SET payload = %s::jsonb, "
                        "updated_at = now() WHERE id = %s",
                        (Json(payload), value_id))
                    touched_subtabs.add(str(subtab_id))
                    renamed_instances += 1
                    occurrences += n
            schema, spawns = _spawn_mechanisms(cur, vocab)
            for sid, subtab_id, payload in spawns:
                if not isinstance(payload, dict):
                    continue
                n = _rewrite(payload, schema, vocab, old, new_value)
                if n:
                    cur.execute(
                        "UPDATE floorplan_spawns SET mechanism = %s::jsonb, "
                        "updated_at = now() WHERE id = %s",
                        (Json(payload), sid))
                    touched_subtabs.add(str(subtab_id))
                    renamed_instances += 1
                    occurrences += n
    return {"vocab": vocab, "old": old, "value": new_value,
            "instances": renamed_instances, "occurrences": occurrences,
            "subtabs": sorted(touched_subtabs)}

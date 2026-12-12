"""/api capability types + instances + vocab (docs/PLAN.md §4.5–4.8, §6, §16)."""
import psycopg2
from fastapi import APIRouter, Request, Response
from psycopg2.extras import Json
from pydantic import BaseModel

from .. import (approvals, auth, capschema, capxml, caphooks, db, manifests,
                scopes, vocabs)
from ..deps import Conflict, Invalid

router = APIRouter()

RUNNERS = ("godot", "pil", "python")
OUTPUT_KINDS = ("image", "json")


class TypeIn(BaseModel):
    name: str
    cardinality: str = "many"
    field_schema: list
    output_kind: str | None = None
    runner: str | None = None
    shows_on: list | None = None  # subset of subtab kinds


class TypePatch(BaseModel):
    name: str | None = None
    cardinality: str | None = None
    field_schema: list | None = None
    output_kind: str | None = None
    runner: str | None = None
    shows_on: list | None = None
    # §48: "propagate" (default) edits the shared type in place; "copy"
    # saves the edits as a NEW type (same scope), leaving this type and
    # every instance on it untouched.
    mode: str | None = None


class ValueIn(BaseModel):
    label: str = ""
    payload: dict = {}


class ValuePatch(BaseModel):
    label: str | None = None
    payload: dict | None = None
    approved: bool | None = None
    sort_order: int | None = None


class VocabIn(BaseModel):
    vocab: str
    value: str
    kind: str | None = None  # int|string|bool (PLAN §25; allowed on any namespace)
    note: str | None = None            # per-value comment (PLAN §29)
    description: str | None = None     # namespace comment, set at first mint


ANNOTATION_MAX = 200   # description/note length cap (PLAN §29)


def _check_annotation(text: str | None, field: str) -> str:
    """Shared 422 gate for descriptions/notes: trim + length."""
    t = (text or "").strip()
    if len(t) > ANNOTATION_MAX:
        raise Invalid([{"field": field, "code": "too_long",
                        "message": f"{field} must be at most "
                                   f"{ANNOTATION_MAX} chars"}])
    return t


def _check_ns_name(ns: str) -> str:
    """Namespace name rules (PLAN §24 review finding 13): the name must
    stay routable via GET /api/vocab/{vocab} and safe in the dropdown's
    CSS/query selectors."""
    if not ns or len(ns) > 64 or any(c in ns for c in '/"%\''):
        raise Invalid([{"field": "vocab", "code": "name",
                        "message": "namespace must be 1-64 chars and contain "
                                   "none of / \" % '"}])
    return ns


def _set_description(conn, vocab: str, description: str) -> None:
    """Upsert-or-delete a namespace description row (PLAN §29): an empty
    description is a DELETE, so a cleared card with no values and no
    declaring schema drops out of the listing."""
    with conn.cursor() as cur:
        if description:
            cur.execute(
                """INSERT INTO vocab_descriptions (vocab, description, updated_at)
                   VALUES (%s, %s, now())
                   ON CONFLICT (vocab) DO UPDATE
                     SET description = EXCLUDED.description,
                         updated_at = now()""", (vocab, description))
        else:
            cur.execute("DELETE FROM vocab_descriptions WHERE vocab = %s",
                        (vocab,))


def _gval(raw: str | None) -> str:
    if raw is None:
        raise Invalid([{"field": "_", "code": "required", "message": "value required"}])
    return raw


def _vocab_lookup():
    cache: dict[str, set[str]] = {}

    def lookup(name: str) -> set[str]:
        if name not in cache:
            with db.get_conn() as conn, conn.cursor() as cur:
                cur.execute("SELECT value FROM vocab_entries WHERE vocab = %s", (name,))
                cache[name] = {r[0] for r in cur.fetchall()}
        return cache[name]

    return lookup


def _type_rows(where: str, params: tuple) -> list[dict]:
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(
            f"""SELECT ct.id, ct.name, ct.is_builtin, ct.owner_subtab_id,
                       ct.cardinality, ct.field_schema, ct.output_kind, ct.runner,
                       ct.builtin_key, ct.shows_on,
                       (SELECT count(*) FROM capability_values cv
                         WHERE cv.type_id = ct.id) AS instance_count
                FROM capability_types ct WHERE {where}
                ORDER BY ct.is_builtin DESC, lower(ct.name)""",
            params,
        )
        return [dict(r) for r in cur.fetchall()]


# ------------------------------------------------------------------- types
@router.get("/api/capability-types")
def list_types(include_owned: bool = False):
    where = "TRUE" if include_owned else "ct.owner_subtab_id IS NULL"
    return _type_rows(where, ())


@router.get("/api/capability-types.xml")
def types_xml():
    """All global capability type definitions as one portable XML
    document (PLAN §16)."""
    return Response(
        content=capxml.build_export(), media_type="application/xml",
        headers={"Content-Disposition": 'attachment; filename="gam-capability-types.xml"'})


@router.get("/api/capability-types/{type_id}/xml")
def type_xml(type_id: str):
    """ONE capability type as a portable XML document (PLAN §16). Owned
    types included: importing such a file creates a global copy (the
    promotion path)."""
    out = capxml.build_type_export(type_id)
    if out is None:
        raise Conflict("type not found")
    body, name = out
    return Response(
        content=body, media_type="application/xml",
        headers={"Content-Disposition":
                 f'attachment; filename="{capxml.export_filename("gam-type", name)}"'})


class ImportIn(BaseModel):
    xml: str
    on_conflict: str | None = None  # replace | rename (required if names collide)


@router.post("/api/capability-types/import")
def types_import(body: ImportIn):
    """Create/update capability types (`<gam-capability-types>`) or subtab
    templates (`<gam-subtab-templates>`) from an XML document, dispatched on
    the root tag. Overwriting existing names returns 409 with conflict_names
    until on_conflict is chosen. Type updates report (never rewrite)
    instances that stop fitting the schema."""
    out = capxml.import_xml(body.xml, body.on_conflict)
    manifests.sync_all()
    return out


def _valid_shows_on(raw: list | None) -> list | None:
    if raw is None:
        return None
    from .subtabs import KINDS
    if not isinstance(raw, list) or not all(k in KINDS for k in raw) or not raw:
        raise Invalid([{"field": "shows_on", "code": "enum",
                        "message": "shows_on must be a non-empty subset of "
                                   + "/".join(KINDS)}])
    return sorted(set(raw), key=KINDS.index)


def _clean_choice(value: str | None, allowed: tuple, field: str) -> str | None:
    """'' means "explicitly clear to none"; None means "not supplied"."""
    if value in (None, ""):
        return None
    if value not in allowed:
        raise Invalid([{"field": field, "code": "enum",
                        "message": f"{field} must be one of: {', '.join(allowed)}"}])
    return value


@router.post("/api/capability-types", status_code=201)
def create_type(body: TypeIn):
    name = _gval(body.name).strip()
    if not name:
        raise Invalid([{"field": "name", "code": "empty", "message": "name required"}])
    if body.cardinality not in ("one", "many"):
        raise Invalid([{"field": "cardinality", "code": "enum", "message": "one|many"}])
    problems = capschema.validate_schema(body.field_schema)
    if problems:
        raise Invalid([{"field": "field_schema", "code": "schema", "message": p} for p in problems])
    runner = _clean_choice(body.runner, RUNNERS, "runner")
    output_kind = _clean_choice(body.output_kind, OUTPUT_KINDS, "output_kind")
    shows_on = _valid_shows_on(body.shows_on) or ["image", "text", "blank", "floorplan"]
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO capability_types (name, cardinality, field_schema, output_kind, runner, shows_on)
                   VALUES (%s, %s, %s::jsonb, %s, %s, %s::jsonb) RETURNING id""",
                (name, body.cardinality, Json(body.field_schema), output_kind,
                 runner, Json(shows_on)),
            )
            tid = cur.fetchone()[0]
    except psycopg2.errors.UniqueViolation:
        raise Conflict(f"A capability type named '{name}' already exists.")
    return _type_rows("ct.id = %s", (tid,))[0]


@router.patch("/api/capability-types/{type_id}")
def patch_type(type_id: str, body: TypePatch):
    """Editing field_schema re-validates every existing instance and reports —
    never silently rewrites — invalid payloads. ``mode="copy"`` (§48) saves
    the edits as a new type in the same scope instead: the original type
    and all its instances stay untouched."""
    mode = body.mode or "propagate"
    if mode not in ("propagate", "copy"):
        raise Invalid([{"field": "mode", "code": "enum",
                        "message": "mode must be propagate or copy"}])
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT is_builtin, owner_subtab_id, field_schema, name,
                                  cardinality, output_kind, runner, shows_on
                           FROM capability_types WHERE id = %s FOR UPDATE""",
                        (type_id,))
            row = cur.fetchone()
            if not row:
                raise Conflict("type not found")
            (is_builtin, owned, old_schema, old_name, old_card,
             old_output, old_runner, old_shows) = row
            schema = body.field_schema if body.field_schema is not None else old_schema
            if body.field_schema is not None:
                problems = capschema.validate_schema(body.field_schema)
                if problems:
                    raise Invalid([{"field": "field_schema", "code": "schema", "message": p}
                                   for p in problems])
            if body.cardinality is not None and body.cardinality not in ("one", "many"):
                raise Invalid([{"field": "cardinality", "code": "enum", "message": "one|many"}])
            shows_on = _valid_shows_on(body.shows_on)
            runner = _clean_choice(body.runner, RUNNERS, "runner")
            output_kind = _clean_choice(body.output_kind, OUTPUT_KINDS, "output_kind")
            copy_id = None
            if mode == "copy":
                # §48: new row in the same scope with the edited definition;
                # builtin_key/is_builtin never carry over to a copy.
                eff_name = body.name.strip() if body.name else ""
                if not eff_name or eff_name.lower() == old_name.lower():
                    n = 2
                    while True:
                        cand = f"{old_name} {n}"
                        if owned is not None:
                            cur.execute("SELECT 1 FROM capability_types WHERE owner_subtab_id = %s AND lower(name) = lower(%s)",
                                        (owned, cand))
                        else:
                            cur.execute("SELECT 1 FROM capability_types WHERE owner_subtab_id IS NULL AND lower(name) = lower(%s)",
                                        (cand,))
                        if not cur.fetchone():
                            eff_name = cand
                            break
                        n += 1
                eff_output = old_output if body.output_kind is None else output_kind
                eff_runner = old_runner if body.runner is None else runner
                try:
                    cur.execute(
                        """INSERT INTO capability_types
                               (name, cardinality, field_schema, output_kind, runner,
                                shows_on, owner_subtab_id)
                           VALUES (%s, %s, %s::jsonb, %s, %s, %s::jsonb, %s)
                           RETURNING id""",
                        (eff_name, body.cardinality or old_card, Json(schema),
                         eff_output, eff_runner,
                         Json(shows_on) if shows_on is not None else Json(old_shows),
                         owned))
                    copy_id = cur.fetchone()[0]
                except psycopg2.errors.UniqueViolation:
                    raise Conflict("a capability type with that name already exists")
            invalid = []
            if copy_id is None:
                try:
                    # raw param NULL = field not supplied (keep old value);
                    # '' supplied = clear to none; otherwise set the value
                    cur.execute(
                        """UPDATE capability_types SET name = COALESCE(%s, name),
                                  cardinality = COALESCE(%s, cardinality),
                                  field_schema = COALESCE(%s::jsonb, field_schema),
                                  output_kind = CASE WHEN %s IS NULL THEN output_kind ELSE %s END,
                                  runner = CASE WHEN %s IS NULL THEN runner ELSE %s END,
                                  shows_on = COALESCE(%s::jsonb, shows_on), updated_at = now()
                           WHERE id = %s""",
                        (body.name, body.cardinality,
                         Json(body.field_schema) if body.field_schema is not None else None,
                         body.output_kind, output_kind,
                         body.runner, runner,
                         Json(shows_on) if shows_on is not None else None, type_id),
                    )
                except psycopg2.errors.UniqueViolation:
                    raise Conflict("a capability type with that name already exists")
                cur.execute("SELECT cv.id, cv.label, cv.payload FROM capability_values cv WHERE type_id = %s",
                            (type_id,))
                lookup = _vocab_lookup()
                for vid, label, payload in cur.fetchall():
                    errs = capschema.validate_payload(schema, payload, vocab_lookup=lookup)
                    if errs:
                        invalid.append({"value_id": vid, "label": label, "errors": errs})
        affected = (manifests.affected_subtabs_for_type(conn, type_id)
                    if copy_id is None else [])
    if copy_id is not None:
        out = _type_rows("ct.id = %s", (copy_id,))[0]
        out["invalid_instances"] = []
        out["copied_from"] = type_id
        return out
    manifests.sync_subtabs(affected)
    out = _type_rows("ct.id = %s", (type_id,))[0]
    out["invalid_instances"] = invalid
    return out


@router.delete("/api/capability-types/{type_id}")
def delete_type(type_id: str):
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT is_builtin, owner_subtab_id, name FROM capability_types WHERE id = %s FOR UPDATE",
                    (type_id,))
        row = cur.fetchone()
        if not row:
            raise Conflict("type not found")
        is_builtin, owned, name = row
        if is_builtin:
            raise Conflict(f"'{name}' is a built-in type: editable but not deletable.")
        if owned:
            raise Conflict("this type is owned by a subtab; delete the subtab instead")
        cur.execute("SELECT count(*) FROM capability_values WHERE type_id = %s", (type_id,))
        n = cur.fetchone()[0]
        if n:
            raise Conflict(f"in use by {n} asset instance(s) — remove them first")
        cur.execute("DELETE FROM capability_types WHERE id = %s", (type_id,))
    return {"ok": True}


# ----------------------------------------------------------------- values
def _payload_or_422(cur, type_row, payload: dict) -> dict:
    schema, _ = type_row
    p = capschema.apply_defaults(schema, payload)

    def file_lookup(fid: str) -> bool:
        # library-wide since PLAN §22: a file_ref may point at ANY file row;
        # renames stay safe because the path is re-resolved from the id.
        cur.execute("SELECT 1 FROM files WHERE id::text = %s", (fid,))
        return cur.fetchone() is not None

    def obj_lookup(oid: str) -> bool:
        # PLAN §30: an obj_ref may point at any tab, subtab or asset row.
        # The three probes stop at the first hit; ids are uuid PKs.
        for tb in ("assets", "subtabs", "tabs"):
            cur.execute(f"SELECT 1 FROM {tb} WHERE id::text = %s", (oid,))
            if cur.fetchone():
                return True
        return False

    errs = capschema.validate_payload(schema, p, vocab_lookup=_vocab_lookup(),
                                      file_lookup=file_lookup,
                                      obj_lookup=obj_lookup)
    if errs:
        raise Invalid(errs)
    # PLAN §25: shape passed, now the game-var types: an amount must match
    # the kind of the variable it moves. Kept separate from capschema so the
    # rebuild's schema-only validate_payload call stays lenient by design.
    var_errs = vocabs.check_var_payloads(schema, p)
    if var_errs:
        raise Invalid(var_errs)
    return p


@router.post("/api/assets/{asset_id}/capabilities/{type_id}", status_code=201)
def add_capability(asset_id: str, type_id: str, body: ValueIn, request: Request):
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT subtab_id FROM assets WHERE id = %s FOR UPDATE", (asset_id,))
            arow = cur.fetchone()
            if not arow:
                raise Conflict("asset not found")
            cur.execute("""SELECT field_schema, cardinality, name, builtin_key,
                                  owner_subtab_id
                           FROM capability_types WHERE id = %s""", (type_id,))
            tr = cur.fetchone()
            if not tr:
                raise Conflict("capability type not found")
            schema, cardinality, tname = tr[0], tr[1], tr[2]
            # owned field-types belong to their subtab only (PLAN §24 hardening:
            # a foreign owned type would leak keys into text/*.json)
            if tr[4] is not None and str(tr[4]) != str(arow[0]):
                raise Conflict(f"'{tname}' is owned by another subtab; "
                               f"only the owning subtab's entries may use it")
            label = body.label.strip()
            if len(label) > 64:
                raise Invalid([{"field": "label", "code": "max_length",
                                "message": "label must be 64 characters or fewer"}])
            if cardinality == "one":
                label = ""
                cur.execute("SELECT 1 FROM capability_values WHERE asset_id = %s AND type_id = %s",
                            (asset_id, type_id))
                if cur.fetchone():
                    raise Conflict(f"'{tname}' is single-instance; the asset already has one")
            elif cardinality == "many" and not label:
                raise Invalid([{"field": "label", "code": "required",
                                "message": "named instances need a label (clip name etc)"}])
            payload = _payload_or_422(cur, (schema, cardinality), body.payload)
            cur.execute(
                """SELECT COALESCE(MAX(sort_order), 0) + 1000 FROM capability_values
                   WHERE asset_id = %s""", (asset_id,))
            sort = int(cur.fetchone()[0])
            try:
                cur.execute(
                    """INSERT INTO capability_values (asset_id, type_id, label, payload, sort_order)
                       VALUES (%s, %s, %s, %s::jsonb, %s) RETURNING id""",
                    (asset_id, type_id, label, Json(payload), sort),
                )
            except psycopg2.errors.UniqueViolation:
                raise Conflict(f"an instance '{label}' of '{tname}' already exists on this asset")
            except psycopg2.errors.RaiseException as e:
                msg = str(e)
                raise Invalid([{"field": "_", "code": "schema",
                                "message": msg.split("GAM_PAYLOAD")[-1].strip()[:200]}])
            vid = cur.fetchone()[0]
            if tr[3] == "animation_clip":
                caphooks.ensure_anim_strip(cur, asset_id)
    manifests.sync_for_asset(asset_id)
    return {"id": vid, "label": label, "payload": payload, "type_name": tname}


@router.patch("/api/capability-values/{value_id}")
def patch_capability(value_id: str, body: ValuePatch, request: Request):
    scopes.require_request(request, scopes.tab_of_cap(value_id), "view")
    content = any(v is not None for v in
                  (body.label, body.payload, body.sort_order))
    if content:
        auth.require(request, "caps.write")
        scopes.require_request(request, scopes.tab_of_cap(value_id), "edit")
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT cv.asset_id, cv.type_id, ct.field_schema, ct.name,
                          cv.approved, s.tab_id, a.subtab_id
                   FROM capability_values cv
                   JOIN capability_types ct ON ct.id = cv.type_id
                   JOIN assets a ON a.id = cv.asset_id
                   JOIN subtabs s ON s.id = a.subtab_id
                   WHERE cv.id = %s FOR UPDATE OF cv""",
                (value_id,),
            )
            row = cur.fetchone()
            if not row:
                raise Conflict("capability instance not found")
            asset_id, type_id, schema, tname, cur_approved = row[:5]
            if body.payload is not None:
                payload = _payload_or_422(cur, (schema, None), body.payload)
                try:
                    cur.execute("UPDATE capability_values SET payload = %s::jsonb, updated_at = now() WHERE id = %s",
                                (Json(payload), value_id))
                except psycopg2.errors.RaiseException as e:
                    raise Invalid([{"field": "_", "code": "schema",
                                    "message": str(e).split("GAM_PAYLOAD")[-1].strip()[:200]}])
            if body.label is not None:
                lbl = body.label.strip()
                if len(lbl) > 64:
                    raise Invalid([{"field": "label", "code": "max_length",
                                    "message": "label must be 64 characters or fewer"}])
                cur.execute("UPDATE capability_values SET label = %s, updated_at = now() WHERE id = %s",
                            (lbl, value_id))
            if body.approved is not None and body.approved != cur_approved:
                auth.require(request, "review.approve")   # §41
                who = auth.current_user(request)["username"]
                cur.execute(
                    """UPDATE capability_values SET approved = %s,
                              approved_by = %s, updated_at = now() WHERE id = %s""",
                    (body.approved, who if body.approved else None, value_id))
                approvals.record(cur, "capability", value_id, body.approved,
                                 who, tab_id=row[5], subtab_id=row[6],
                                 asset_id=asset_id, cap_type_id=type_id)
            if body.sort_order is not None:
                cur.execute("UPDATE capability_values SET sort_order = %s WHERE id = %s",
                            (body.sort_order, value_id))
    manifests.sync_for_asset(str(asset_id))
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(
            """SELECT cv.id, cv.asset_id, cv.type_id, cv.label, cv.payload,
                      cv.approved, cv.approved_by, cv.sort_order,
                      ct.name AS type_name, ct.builtin_key
               FROM capability_values cv JOIN capability_types ct ON ct.id = cv.type_id
               WHERE cv.id = %s""", (value_id,))
        return dict(cur.fetchone())


@router.delete("/api/capability-values/{value_id}")
def delete_capability(value_id: str, request: Request):
    scopes.require_request(request, scopes.tab_of_cap(value_id), "edit")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT asset_id FROM capability_values WHERE id = %s",
                    (value_id,))
        owner = cur.fetchone()
        cur.execute("DELETE FROM capability_values WHERE id = %s", (value_id,))
        if cur.rowcount == 0:
            raise Conflict("capability instance not found")
    if owner:
        manifests.sync_for_asset(str(owner[0]))
    return {"ok": True}


# ------------------------------------------------------------------ vocab
@router.get("/api/vocab")
def list_vocab(manageable: bool = False):
    """Every namespace with its description, registered values (with notes
    and usage counts), and where each namespace is declared (capability
    types + templates, PLAN §24/§29). ?manageable=1 is the curated
    Values-screen view: built-in rows of the structural namespaces
    (event_segment_kind, play_direction, text_format) are hidden and their
    empty cards omitted; the default listing stays complete for API/MCP
    consumers."""
    return vocabs.namespaces(manageable=manageable)


@router.get("/api/vocab/{vocab}")
def get_vocab(vocab: str):
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("""SELECT e.id, e.value, e.is_builtin, e.note, t.kind
                       FROM vocab_entries e
                       LEFT JOIN vocab_entry_types t ON t.entry_id = e.id
                       WHERE e.vocab = %s
                       ORDER BY e.is_builtin DESC, e.value""", (vocab,))
        return [{"id": i, "value": v, "is_builtin": b, "note": n, "kind": k}
                for i, v, b, n, k in cur.fetchall()]


@router.post("/api/vocab", status_code=201)
def add_vocab(body: VocabIn):
    v = body.value.strip()
    ns = _check_ns_name(body.vocab.strip())
    note = _check_annotation(body.note, "note")
    desc = _check_annotation(body.description, "description")
    if not v or len(v) > 64:
        raise Invalid([{"field": "value", "code": "empty", "message": "1–64 chars required"}])
    if body.kind is not None and body.kind not in vocabs.VAR_KINDS:
        raise Invalid([{"field": "kind", "code": "bad_kind",
                        "message": f"kind must be one of: {', '.join(vocabs.VAR_KINDS)}"}])
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            # constitution (PLAN §0): uniqueness is case-insensitive per
            # namespace; the db UNIQUE(vocab, value) is byte-exact, so the
            # CI rule is enforced in the API layer (rename: vocabs.rename)
            cur.execute("SELECT 1 FROM vocab_entries WHERE vocab = %s "
                        "AND lower(value) = lower(%s)",
                        (ns, v))
            if cur.fetchone():
                raise Conflict("that value already exists in this vocabulary")
            cur.execute(
                "INSERT INTO vocab_entries (vocab, value, is_builtin, note) "
                "VALUES (%s, %s, false, %s) RETURNING id",
                (ns, v, note))
            vid = cur.fetchone()[0]
            if body.kind is not None:
                # typed at mint (PLAN §25): kind is allowed for any namespace,
                # the payload hook only reads it back for game_var
                cur.execute("INSERT INTO vocab_entry_types (entry_id, kind) "
                            "VALUES (%s, %s)", (vid, body.kind))
            if desc:
                # §29: describing the namespace while seeding its first value
                _set_description(conn, ns, desc)
    except psycopg2.errors.UniqueViolation:
        raise Conflict("that value already exists in this vocabulary")
    return {"id": vid, "vocab": ns, "value": v,
            "is_builtin": False, "kind": body.kind, "note": note}


class VocabPatch(BaseModel):
    value: str | None = None
    note: str | None = None          # §29: set/clear the value's comment


class VocabDescIn(BaseModel):
    description: str


@router.put("/api/vocab/description/{vocab}")
def set_vocab_description(vocab: str, body: VocabDescIn):
    """Set (or clear, with an empty string) a namespace's description
    (PLAN §29). Upsert by name: describing a namespace that does not exist
    yet keeps its card alive in the listing, which is how the Values
    screen's manual creation flow works."""
    ns = _check_ns_name(vocab.strip())
    desc = _check_annotation(body.description, "description")
    with db.get_conn() as conn:
        _set_description(conn, ns, desc)
    return {"ok": True, "vocab": ns, "description": desc}


@router.put("/api/vocab/{entry_id}")
def rename_vocab(entry_id: str, body: VocabPatch):
    """Rename a registered value; every payload that references it is
    rewritten in the same transaction and the affected subtabs' manifests
    re-sync (PLAN §24). A `note` (PLAN §29) is accepted alone or together
    with the rename; empty string clears it. No manifest re-sync is needed
    for the note itself - it lives in the registry, not in payloads."""
    if body.value is None and body.note is None:
        raise Invalid([{"field": "_", "code": "empty",
                        "message": "value or note required"}])
    out: dict = {}
    note = _check_annotation(body.note, "note") if body.note is not None else None
    with db.get_conn() as conn:
        if body.value is not None:
            try:
                out = vocabs.rename(entry_id, body.value)
            except ValueError as e:
                raise Invalid([{"field": "value", "code": "empty",
                                "message": str(e)}])
            except LookupError:
                raise Conflict("vocab entry not found")
            except FileExistsError as e:
                raise Conflict(str(e))
        if note is not None:
            with conn.cursor() as cur:
                cur.execute("UPDATE vocab_entries SET note = %s WHERE id = %s "
                            "RETURNING id", (note, entry_id))
                if not cur.fetchone():
                    raise Conflict("vocab entry not found")
            out["note"] = note
    if "subtabs" in out:
        manifests.sync_subtabs(out["subtabs"])
    return out or {"ok": True}


class VocabTypeIn(BaseModel):
    kind: str | None = None


@router.put("/api/vocab/{entry_id}/type")
def set_vocab_type(entry_id: str, body: VocabTypeIn):
    """Re-type a registered value (PLAN §25). Refuses while payloads still
    reference it: existing amounts may contradict the new kind. No manifest
    re-sync: the type lives in vocab_entry_types, not in payloads, so no
    mirrored document changes (the M6 re-sync rule covers payload writes)."""
    if body.kind not in vocabs.VAR_KINDS:
        raise Invalid([{"field": "kind", "code": "bad_kind",
                        "message": f"kind must be one of: {', '.join(vocabs.VAR_KINDS)}"}])
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT vocab, value FROM vocab_entries WHERE id = %s",
                    (entry_id,))
        row = cur.fetchone()
    if not row:
        raise Conflict("vocab entry not found")
    use = vocabs.usage(*row)
    if use["occurrences"]:
        raise Conflict(f"'{row[1]}' is in use by {use['occurrences']} "
                       f"occurrence(s) - clear or move those usages first")
    try:
        vocabs.set_kind(entry_id, body.kind)
    except LookupError:
        raise Conflict("vocab entry not found")
    return {"ok": True, "kind": body.kind}


@router.delete("/api/vocab/{entry_id}")
def delete_vocab(entry_id: str):
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT vocab, value, is_builtin FROM vocab_entries WHERE id = %s FOR UPDATE", (entry_id,))
        row = cur.fetchone()
        if not row:
            raise Conflict("not found")
        vocab, value, builtin = row
        if builtin:
            raise Conflict("built-in values cannot be deleted")
        cur.execute(
            """SELECT ct.field_schema, cv.payload
               FROM capability_types ct
               JOIN capability_values cv ON cv.type_id = ct.id
               WHERE ct.field_schema::text LIKE %s""",
            (f'%"{vocab}"%',))
        in_use = sum(vocabs.count_in(p, s, vocab, value)
                     for s, p in cur.fetchall()
                     if isinstance(p, dict) and vocabs.declares(s, vocab))
        if in_use:
            raise Conflict(f"'{value}' is in use by {in_use} field "
                           f"occurrence(s) - rename it instead of deleting")
        cur.execute("DELETE FROM vocab_entries WHERE id = %s", (entry_id,))
    return {"ok": True}

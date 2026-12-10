"""Capability type + subtab template XML portability (docs/PLAN.md §16).

Two file formats, dispatched by root tag on import:

- `<gam-capability-types>` - type definitions. The bulk export holds all
  global types (built-ins included, never subtab-owned types); the per-type
  export (`GET /api/capability-types/{id}/xml`) holds exactly one `<type>`
  and works for owned types too - importing such a file creates a global
  copy under that name (the promotion path). Never instances.
- `<gam-subtab-templates>` - subtab templates (`GET /api/templates/{id}/xml`),
  one `<template name kind>` element each with the same recursive `<field>`
  children. Importing creates/updates TEMPLATES, never types; templates never
  mutate existing subtabs.

Import matches by name (case-insensitive). When the file would OVERWRITE an
existing global type or template the import is refused with 409 +
`conflict_names` until the caller picks a policy: `on_conflict: "replace"`
(full redefine - built-ins included, they are editable by design;
`builtin_key`/`is_builtin` are never changed) or `on_conflict: "rename"`
(import as new rows under "Name (N)", renamed types lose their builtin_key).
Owned names are skipped with a reason either way. Nothing is ever deleted;
instances that stop fitting a replaced schema are counted and reported,
never rewritten.

Format (version="1"):

  <gam-capability-types version="1" generated="...">
    <type name="Palette" cardinality="one" output_kind="json"
          shows_on="image,text,blank" builtin_key="palette"
          runner="godot">
      <field key="colors" label="Colors" type="text" required="true"
             min="0" max="64" default='120' vocab="..." item_label="..."/>
      <field key="choices" type="group">          <!-- nested fields recurse -->
        <field key="text" type="text"/>
      </field>
      <field key="moods" type="vocab" vocab="moods">
        <options><option value="calm"/></options>
      </field>
    </type>
  </gam-capability-types>

  <gam-subtab-templates version="1" generated="...">
    <template name="Dialog events" kind="blank">
      <field key="choices" type="group">...</field>
    </template>
  </gam-subtab-templates>

`required` appears only when true; min/max/default are JSON-encoded so
numbers, booleans and objects round-trip exactly."""
from __future__ import annotations

import json
import re
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import psycopg2
from fastapi import HTTPException
from psycopg2.extras import Json

from . import capschema, db

ROOT_TAG = "gam-capability-types"
TEMPLATE_ROOT = "gam-subtab-templates"
VERSION = "1"
RUNNERS = ("godot", "pil", "python")
OUTPUT_KINDS = ("image", "json")
CARDINALITIES = ("one", "many")

_STR_ATTRS = ("key", "label", "type", "vocab", "format_hint", "item_label")
DEFAULT_SHOWS_ON = ["image", "text", "blank", "floorplan"]


def export_filename(prefix: str, name: str) -> str:
    """Attachment filename from a display name (owned type names contain
    slashes and spaces; slugs stay ASCII-safe)."""
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:48]
    return f"{prefix}-{slug or 'item'}.xml"


# ----------------------------------------------------------------- serialize
def _field_to_et(f: dict, parent) -> None:
    fe = ET.SubElement(parent, "field")
    for a in _STR_ATTRS:
        if f.get(a) is not None:
            fe.set(a, str(f[a]))
    if f.get("required"):
        fe.set("required", "true")
    for a in ("min", "max"):
        if f.get(a) is not None:
            fe.set(a, json.dumps(f[a]))
    if "default" in f:
        fe.set("default", json.dumps(f["default"]))
    opts = f.get("options")
    if isinstance(opts, list):
        oe = ET.SubElement(fe, "options")
        for o in opts:
            ET.SubElement(oe, "option", {"value": str(o)})
    for sub in (f.get("fields") or []):
        if isinstance(sub, dict):
            _field_to_et(sub, fe)


def _stamped(root_tag: str) -> ET.Element:
    return ET.Element(root_tag, {
        "version": VERSION,
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds")})


def _doc(root: ET.Element) -> str:
    ET.indent(root)
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'{ET.tostring(root, encoding="unicode")}\n')


def _type_element(r: dict, parent) -> None:
    attrs = {"name": r["name"], "cardinality": r["cardinality"]}
    if r["output_kind"]:
        attrs["output_kind"] = r["output_kind"]
    if r["runner"]:
        attrs["runner"] = r["runner"]
    if r["builtin_key"]:
        attrs["builtin_key"] = r["builtin_key"]
    shows = r["shows_on"] or DEFAULT_SHOWS_ON
    if sorted(shows) != sorted(DEFAULT_SHOWS_ON):
        attrs["shows_on"] = ",".join(shows)
    te = ET.SubElement(parent, "type", attrs)
    for f in (r["field_schema"] or []):
        if isinstance(f, dict):
            _field_to_et(f, te)


_TYPE_COLS = """SELECT name, cardinality, field_schema, output_kind, runner,
                        builtin_key, shows_on"""


def build_export() -> str:
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(
            f"""{_TYPE_COLS}
               FROM capability_types
               WHERE owner_subtab_id IS NULL
               ORDER BY is_builtin DESC, lower(name)""")
        rows = [dict(r) for r in cur.fetchall()]
    root = _stamped(ROOT_TAG)
    for r in rows:
        _type_element(r, root)
    return _doc(root)


def build_type_export(type_id: str) -> tuple[str, str] | None:
    """(document, display name) for ONE type - global or subtab-owned.
    None when the id is not a uuid or the type is missing."""
    try:
        tid = str(uuid.UUID(str(type_id)))
    except ValueError:
        return None
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(f"{_TYPE_COLS} FROM capability_types WHERE id = %s", (tid,))
        r = cur.fetchone()
    if r is None:
        return None
    r = dict(r)
    root = _stamped(ROOT_TAG)
    _type_element(r, root)
    return _doc(root), r["name"]


def build_template_export(template_id: str) -> tuple[str, str] | None:
    """(document, display name) for ONE subtab template."""
    try:
        tid = str(uuid.UUID(str(template_id)))
    except ValueError:
        return None
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT name, kind, field_schema FROM subtab_templates "
                    "WHERE id = %s", (tid,))
        row = cur.fetchone()
    if row is None:
        return None
    name, kind, schema = row
    root = _stamped(TEMPLATE_ROOT)
    te = ET.SubElement(root, "template", {"name": name, "kind": kind or ""})
    for f in (schema or []):
        if isinstance(f, dict):
            _field_to_et(f, te)
    return _doc(root), name


# ----------------------------------------------------------------- deserialize
def _json_num_attr(raw, field, key, problems):
    if raw in (None, ""):
        return None
    try:
        v = json.loads(raw)
    except ValueError:
        problems.append(f"field {key}: {field} must be a number")
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        problems.append(f"field {key}: {field} must be a number")
        return None
    return v


def _parse_field(fe, problems) -> dict | None:
    key = (fe.get("key") or "").strip()
    ftype = (fe.get("type") or "").strip()
    if not key or not ftype:
        problems.append("every field needs key and type")
        return None
    spec: dict = {"key": key, "type": ftype}
    for a in _STR_ATTRS:
        if fe.get(a) is not None:
            spec[a] = fe.get(a)
    if (fe.get("required") or "").strip().lower() in ("1", "true", "yes"):
        spec["required"] = True
    for a in ("min", "max"):
        v = _json_num_attr(fe.get(a), a, key, problems)
        if v is not None:
            spec[a] = v
    if fe.get("default") is not None:
        try:
            spec["default"] = json.loads(fe.get("default"))
        except ValueError:
            spec["default"] = fe.get("default")  # plain string default
    oe = fe.find("options")
    if oe is not None:
        spec["options"] = [(o.get("value") if o.get("value") is not None
                            else (o.text or "")) for o in oe.findall("option")]
    subs = fe.findall("field")
    if subs:
        sub_problems: list[str] = []
        fields = [f for f in (_parse_field(s, sub_problems) for s in subs) if f]
        problems.extend(f"{key}.{p}" for p in sub_problems)
        spec["fields"] = fields
    return spec


def _parse_type(te) -> tuple[dict, list[str]]:
    problems: list[str] = []
    name = (te.get("name") or "").strip()
    if not name:
        problems.append("type needs a name")
    card = (te.get("cardinality") or "many").strip() or "many"
    if card not in CARDINALITIES:
        problems.append(f"cardinality must be one|many, got {card!r}")
    runner = (te.get("runner") or "").strip() or None
    if runner is not None and runner not in RUNNERS:
        problems.append(f"unknown runner {runner!r} (godot|pil|python)")
    output_kind = (te.get("output_kind") or "").strip() or None
    if output_kind is not None and output_kind not in OUTPUT_KINDS:
        problems.append(f"unknown output_kind {output_kind!r} (image|json)")
    raw_shows = te.get("shows_on")
    if raw_shows is None:
        shows_on = list(DEFAULT_SHOWS_ON)
    else:
        from .routers.subtabs import KINDS
        # pre-012 files may still carry the old kind name for blank subtabs
        shows_on = ["blank" if k.strip() == "structured" else k.strip()
                    for k in raw_shows.split(",") if k.strip()]
        if not shows_on or not set(shows_on) <= set(KINDS):
            problems.append("shows_on must be a comma list of " + "/".join(KINDS))
        else:
            shows_on = sorted(set(shows_on), key=list(KINDS).index)
    fields = []
    for fe in te.findall("field"):
        f = _parse_field(fe, problems)
        if f:
            fields.append(f)
    if not problems:
        problems = capschema.validate_schema(fields)
    spec = {"name": name, "cardinality": card, "field_schema": fields,
            "output_kind": output_kind, "runner": runner, "shows_on": shows_on,
            "builtin_key": (te.get("builtin_key") or "").strip() or None}
    return spec, problems


def _parse_template(te) -> tuple[dict, list[str]]:
    from .routers.subtabs import KINDS

    problems: list[str] = []
    name = (te.get("name") or "").strip()
    if not name:
        problems.append("template needs a name")
    kind = (te.get("kind") or "").strip()
    if kind == "structured":  # pre-012 files carry the old kind name
        kind = "blank"
    if kind not in KINDS:
        problems.append(f"kind must be one of {'/'.join(KINDS)}, got {kind!r}")
    fields = []
    for fe in te.findall("field"):
        f = _parse_field(fe, problems)
        if f:
            fields.append(f)
    if not problems:
        problems = capschema.validate_schema(fields)
    return {"name": name, "kind": kind, "field_schema": fields}, problems


# ------------------------------------------------------------------- import
class ImportConflict(HTTPException):
    """409: the file would overwrite existing rows. The caller must re-post
    with on_conflict replace|rename (the UI pops a dialog on this)."""

    def __init__(self, mode: str, names: list[str]):
        super().__init__(status_code=409, detail={
            "message": f"{len(names)} existing {mode} would be replaced: "
                       + ", ".join(names),
            "import_mode": mode,
            "conflict_names": names})


def _empty_result(mode: str) -> dict:
    return {"mode": mode, "created": [], "updated": [], "renamed": [],
            "skipped": [], "errors": [], "invalid_instances": []}


def _unique_name(base: str, used: set[str]) -> str:
    n = 2
    while f"{base} ({n})".lower() in used:
        n += 1
    out = f"{base} ({n})"
    used.add(out.lower())
    return out


def _import_one(cur, result: dict, spec: dict) -> None:
    name = spec["name"]
    cur.execute("SAVEPOINT capimport")
    try:
        cur.execute("SELECT id, owner_subtab_id FROM capability_types "
                    "WHERE lower(name) = lower(%s)", (name,))
        row = cur.fetchone()
        if row and row[1]:
            cur.execute("ROLLBACK TO SAVEPOINT capimport")
            cur.execute("RELEASE SAVEPOINT capimport")
            result["skipped"].append({"name": name, "reason": "owned by a subtab"})
            return
        if row:
            tid = row[0]
            cur.execute(
                """UPDATE capability_types SET name = %s, cardinality = %s,
                          field_schema = %s::jsonb, output_kind = %s,
                          runner = %s, shows_on = %s::jsonb, updated_at = now()
                   WHERE id = %s""",
                (name, spec["cardinality"], Json(spec["field_schema"]),
                 spec["output_kind"], spec["runner"], Json(spec["shows_on"]), tid))
            result["updated"].append(name)
        else:
            cur.execute(
                """INSERT INTO capability_types (name, cardinality, field_schema,
                          output_kind, runner, shows_on, builtin_key, is_builtin)
                   VALUES (%s, %s, %s::jsonb, %s, %s, %s::jsonb, %s, %s)
                   RETURNING id""",
                (name, spec["cardinality"], Json(spec["field_schema"]),
                 spec["output_kind"], spec["runner"], Json(spec["shows_on"]),
                 spec["builtin_key"], bool(spec["builtin_key"])))
            tid = cur.fetchone()[0]
            result["created"].append(name)
        # report (never rewrite) instances that stopped fitting
        cur.execute("SELECT label, payload FROM capability_values WHERE type_id = %s",
                    (tid,))
        insts = cur.fetchall()
        vcache: dict[str, set] = {}

        def lookup(vocab: str) -> set:
            if vocab not in vcache:
                cur.execute("SELECT value FROM vocab_entries WHERE vocab = %s",
                            (vocab,))
                vcache[vocab] = {r[0] for r in cur.fetchall()}
            return vcache[vocab]

        for label, payload in insts:
            if capschema.validate_payload(spec["field_schema"], payload or {},
                                          vocab_lookup=lookup):
                result["invalid_instances"].append({"name": name, "label": label})
        cur.execute("RELEASE SAVEPOINT capimport")
    except psycopg2.Error as exc:
        cur.execute("ROLLBACK TO SAVEPOINT capimport")
        cur.execute("RELEASE SAVEPOINT capimport")
        line = [l for l in str(exc).strip().splitlines() if l]
        result["errors"].append({"name": name, "messages": [line[-1][:200]]})


def _import_types(root, on_conflict: str | None) -> dict:
    result = _empty_result("types")
    specs = []
    for te in root.findall("type"):
        spec, problems = _parse_type(te)
        if problems:
            result["errors"].append(
                {"name": spec["name"] or "(unnamed)", "messages": problems})
            continue
        specs.append(spec)
    if not specs:
        return result
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT lower(name), owner_subtab_id FROM capability_types")
            rows = cur.fetchall()
            owned = {r[0] for r in rows if r[1]}
            glob = {r[0] for r in rows if not r[1]}
            conflicts = [s for s in specs if s["name"].lower() in glob]
            if conflicts and on_conflict is None:
                raise ImportConflict("types", [s["name"] for s in conflicts])
            if on_conflict == "rename" and conflicts:
                used = glob | owned
                for s in conflicts:
                    old = s["name"]
                    s["name"] = _unique_name(old, used)
                    s["builtin_key"] = None  # copies are not built-ins
                    result["renamed"].append({"from": old, "to": s["name"]})
            for spec in specs:
                _import_one(cur, result, spec)
    return result


def _import_template_one(cur, result: dict, spec: dict) -> None:
    name = spec["name"]
    cur.execute("SAVEPOINT tplimport")
    try:
        cur.execute("SELECT id FROM subtab_templates WHERE lower(name) = lower(%s)",
                    (name,))
        row = cur.fetchone()
        if row:
            cur.execute(
                """UPDATE subtab_templates SET name = %s, kind = %s,
                          field_schema = %s::jsonb, updated_at = now()
                   WHERE id = %s""",
                (name, spec["kind"], Json(spec["field_schema"]), row[0]))
            result["updated"].append(name)
        else:
            cur.execute(
                """INSERT INTO subtab_templates (name, kind, field_schema)
                   VALUES (%s, %s, %s::jsonb)""",
                (name, spec["kind"], Json(spec["field_schema"])))
            result["created"].append(name)
        cur.execute("RELEASE SAVEPOINT tplimport")
    except psycopg2.Error as exc:
        cur.execute("ROLLBACK TO SAVEPOINT tplimport")
        cur.execute("RELEASE SAVEPOINT tplimport")
        line = [l for l in str(exc).strip().splitlines() if l]
        result["errors"].append({"name": name, "messages": [line[-1][:200]]})


def _import_templates(root, on_conflict: str | None) -> dict:
    result = _empty_result("templates")
    specs = []
    for te in root.findall("template"):
        spec, problems = _parse_template(te)
        if problems:
            result["errors"].append(
                {"name": spec["name"] or "(unnamed)", "messages": problems})
            continue
        specs.append(spec)
    if not specs:
        return result
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT lower(name) FROM subtab_templates")
            existing = {r[0] for r in cur.fetchall()}
            conflicts = [s for s in specs if s["name"].lower() in existing]
            if conflicts and on_conflict is None:
                raise ImportConflict("templates", [s["name"] for s in conflicts])
            if on_conflict == "rename" and conflicts:
                used = set(existing)
                for s in conflicts:
                    old = s["name"]
                    s["name"] = _unique_name(old, used)
                    result["renamed"].append({"from": old, "to": s["name"]})
            for spec in specs:
                _import_template_one(cur, result, spec)
    return result


def import_xml(text: str, on_conflict: str | None = None) -> dict:
    """Create/update capability types OR subtab templates from an XML
    document body - dispatched on the root tag. Never deletes anything;
    instance data is untouched. Returns {mode, created, updated, renamed,
    skipped, errors, invalid_instances}, or raises ImportConflict (409) when
    the file would overwrite existing rows and no policy was chosen."""
    from .deps import Invalid

    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise Invalid([{"field": "xml", "code": "parse",
                        "message": f"not valid XML: {exc}"}])
    if root.tag == TEMPLATE_ROOT:
        importer = _import_templates
    elif root.tag == ROOT_TAG:
        importer = _import_types
    else:
        raise Invalid([{"field": "xml", "code": "root",
                        "message": f"root element must be <{ROOT_TAG}> or "
                                   f"<{TEMPLATE_ROOT}>"}])
    if (root.get("version") or VERSION) != VERSION:
        raise Invalid([{"field": "xml", "code": "version",
                        "message": f"unsupported version {root.get('version')!r}"}])
    if on_conflict not in (None, "replace", "rename"):
        raise Invalid([{"field": "on_conflict", "code": "enum",
                        "message": "on_conflict must be \"replace\" or \"rename\""}])
    return importer(root, on_conflict)

"""Capability payload validation — the authoritative schema engine
(docs/PLAN.md §4.7). The DB trigger is a shape backstop; this module does
full per-type checking and returns per-field errors like the name validator.

Field spec: {key,label,type,required,default,min,max,options,vocab,format_hint,
fields,item_label}
Types: text, long, int, num, bool, color ([r,g,b,a] 0..1), size ({w,h}),
range (number or [min,max]), file_ref ({file_id}), obj_ref ({obj_id}: a
tab, subtab or asset, PLAN §30), vocab (string), tags (array of strings),
group (array of objects, validated against the nested `fields`
recursively), scalar (number, string or boolean: the shape-checked half
of typed game-var amounts, PLAN §25).
"""
from __future__ import annotations

# group nesting ceiling - the type designer refuses deeper (PLAN §24: the
# server enforces what the UI enforces, so REST/MCP cannot outgrow it)
MAX_GROUP_DEPTH = 4


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _default_problem(f: dict) -> str | None:
    """Coherence of a declared default with its field type (PLAN §24: the
    field designer used to save every edited default as a string, silently
    corrupting typed defaults)."""
    t, d = f["type"], f["default"]
    if t in ("text", "long", "vocab"):
        return None if isinstance(d, str) else "default must be text"
    if t == "int":
        return None if isinstance(d, int) and not isinstance(d, bool) else "default must be an integer"
    if t == "num":
        return None if _is_num(d) else "default must be a number"
    if t == "bool":
        return None if isinstance(d, bool) else "default must be true/false"
    if t == "scalar":
        ok = isinstance(d, (int, float, str, bool))
        return None if ok else "default must be a number, text or true/false"
    if t == "color":
        ok = isinstance(d, list) and len(d) == 4 and all(_is_num(x) for x in d)
        return None if ok else "default must be [r,g,b,a]"
    if t == "size":
        ok = isinstance(d, dict) and _is_num(d.get("w")) and _is_num(d.get("h"))
        return None if ok else "default must be {w,h}"
    if t == "range":
        ok = _is_num(d) or (isinstance(d, list) and len(d) == 2
                            and all(_is_num(x) for x in d))
        return None if ok else "default must be a number or [min,max]"
    if t == "tags":
        return None if isinstance(d, list) else "default must be a list of tags"
    if t == "file_ref":
        return None if isinstance(d, dict) else "default must point at a file"
    if t == "obj_ref":
        return None if isinstance(d, dict) else "default must point at an object"
    if t == "group":
        return None if isinstance(d, list) else "default must be a list of records"
    return None


def validate_schema(schema: list, *, _depth: int = 1) -> list[str]:
    """Validate a field_schema definition itself (used on type create/PATCH)."""
    problems = []
    seen = set()
    for f in schema if isinstance(schema, list) else []:
        if not isinstance(f, dict) or not f.get("key") or not f.get("type"):
            problems.append("every field needs key and type")
            continue
        if f["key"] in seen:
            problems.append(f"duplicate key {f['key']}")
        seen.add(f["key"])
        if f["type"] not in ("text", "long", "int", "num", "bool", "scalar",
                             "color", "size", "range", "file_ref", "obj_ref",
                             "vocab", "tags", "group"):
            problems.append(f"unknown field type {f['type']}")
        if f["type"] in ("vocab", "tags") and not f.get("vocab"):
            problems.append(f"vocab field {f['key']} needs a vocab namespace")
        if "default" in f and f["type"] in ("text", "long", "int", "num", "bool",
                                            "scalar", "color", "size", "range",
                                            "file_ref", "obj_ref", "vocab",
                                            "tags", "group"):
            p = _default_problem(f)
            if p:
                problems.append(f"{f['key']}: {p}")
        if f["type"] == "group":
            # a group may exist AT level <= MAX_GROUP_DEPTH (the Event schema
            # is segments + 3 children levels = exactly 4); only a group one
            # level past the ceiling is a problem
            if _depth > MAX_GROUP_DEPTH:
                problems.append(f"groups nest at most {MAX_GROUP_DEPTH} deep")
            sub = f.get("fields")
            if sub is None:
                problems.append(f"group field {f['key']} needs a fields list")
            elif not isinstance(sub, list):
                problems.append(f"group field {f['key']} fields must be a list")
            else:
                problems.extend(f"{f['key']}.{p}" for p in validate_schema(sub, _depth=_depth + 1))
    return problems


def validate_payload(schema: list, payload: dict, *, vocab_lookup=None,
                     file_lookup=None, obj_lookup=None) -> list[dict]:
    """Return [] when valid, else [{field, code, message}, ...].

    vocab_lookup(name) -> set of allowed values (None = skip membership)
    file_lookup(id) -> bool (existence check for file_ref; None = skip)
    obj_lookup(id) -> bool (existence check for obj_ref: a tab, subtab or
    asset row with that uuid; None = skip, PLAN §30)
    """
    errors: list[dict] = []

    def err(field, code, message):
        errors.append({"field": field, "code": code, "message": message})

    if not isinstance(payload, dict):
        return [{"field": "_", "code": "shape", "message": "payload must be an object"}]
    by_key = {f["key"]: f for f in schema if isinstance(f, dict) and f.get("key")}
    for k in payload:
        if k not in by_key:
            err(k, "unknown_field", f"unknown field {k!r}")

    for key, f in by_key.items():
        t = f["type"]
        v = payload.get(key)
        missing = v is None or (t in ("text", "long") and v == "" and f.get("required"))
        if missing or key not in payload:
            if f.get("required"):
                err(key, "required", f"{f.get('label', key)} is required")
            continue
        if v is None:
            continue

        if t in ("text", "long", "vocab"):
            if not isinstance(v, str):
                err(key, "type", f"{f.get('label', key)} must be text")
            elif t == "vocab" and f.get("vocab") and vocab_lookup is not None:
                if v and v not in vocab_lookup(f["vocab"]):
                    err(key, "vocab_unknown",
                        f"'{v}' is not in {f['vocab']}; add it first (custom allowed)")
        elif t == "int":
            if not isinstance(v, int) or isinstance(v, bool):
                err(key, "type", f"{f.get('label', key)} must be an integer")
            else:
                _bounds(key, v, f, errors)
        elif t == "num":
            if not _is_num(v):
                err(key, "type", f"{f.get('label', key)} must be a number")
            else:
                _bounds(key, v, f, errors)
        elif t == "bool":
            if not isinstance(v, bool):
                err(key, "type", f"{f.get('label', key)} must be true/false")
        elif t == "scalar":
            # any JSON scalar passes shape validation; the game-var hook
            # (vocabs.check_var_payloads) is what ties it to a var's kind
            if not isinstance(v, (int, float, str, bool)):
                err(key, "type",
                    f"{f.get('label', key)} must be a number, text or true/false")
        elif t == "color":
            if (not isinstance(v, list) or len(v) != 4
                    or not all(_is_num(x) and 0 <= x <= 1 for x in v)):
                err(key, "type", f"{f.get('label', key)} must be [r,g,b,a] 0..1")
        elif t == "size":
            if (not isinstance(v, dict) or not _is_num(v.get("w")) or not _is_num(v.get("h"))
                    or v["w"] <= 0 or v["h"] <= 0 or v["w"] > 16384 or v["h"] > 16384):
                err(key, "type", f"{f.get('label', key)} must be a positive {{w,h}}")
        elif t == "range":
            ok = _is_num(v) or (isinstance(v, list) and len(v) == 2
                                and all(_is_num(x) for x in v) and v[0] <= v[1])
            if not ok:
                err(key, "type", f"{f.get('label', key)} must be a number or [min,max]")
        elif t == "file_ref":
            # wire shape is {"file_id": uuid}. The rebuild's mirror form
            # {"file_path": "<library path>"} is accepted only when no
            # file_lookup was supplied (schema-only validation), which is
            # exactly how rebuild re-adopts payloads before ids exist
            # (PLAN §22).
            ok_id = (isinstance(v, dict) and set(v) == {"file_id"}
                     and isinstance(v["file_id"], str) and v["file_id"])
            ok_path = (file_lookup is None and isinstance(v, dict)
                       and set(v) == {"file_path"}
                       and isinstance(v["file_path"], str) and v["file_path"])
            if not ok_id and not ok_path:
                err(key, "type", f"{f.get('label', key)} must point at a file")
            elif ok_id and file_lookup is not None and not file_lookup(v["file_id"]):
                err(key, "ownership", f"{f.get('label', key)}: file not found in the library")
        elif t == "obj_ref":
            # {"obj_id": uuid} (any of tabs/subtabs/assets; the kind is
            # resolved from the id when read) - and like file_ref the
            # mirror form {"obj_path": "<name>[/<name>[/<name>]]"} passes
            # only under schema-only validation, which is how rebuild
            # re-adopts payloads before the id rows exist (PLAN §30).
            ok_id = (isinstance(v, dict) and set(v) == {"obj_id"}
                     and isinstance(v["obj_id"], str) and v["obj_id"])
            ok_path = (obj_lookup is None and isinstance(v, dict)
                       and set(v) == {"obj_path"}
                       and isinstance(v["obj_path"], str) and v["obj_path"])
            if not ok_id and not ok_path:
                err(key, "type",
                    f"{f.get('label', key)} must point at a tab, subtab or asset")
            elif ok_id and obj_lookup is not None and not obj_lookup(v["obj_id"]):
                err(key, "ownership",
                    f"{f.get('label', key)}: no tab, subtab or asset with that id")
        elif t == "group":
            if not isinstance(v, list) or not all(isinstance(o, dict) for o in v):
                err(key, "type", f"{f.get('label', key)} must be a list of records")
            else:
                for i, item in enumerate(v):
                    sub_errs = validate_payload(f.get("fields") or [], item,
                                                vocab_lookup=vocab_lookup,
                                                file_lookup=file_lookup,
                                                obj_lookup=obj_lookup)
                    for se in sub_errs:
                        se["field"] = f"{key}[{i}].{se['field']}"
                        errors.append(se)
        elif t == "tags":
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                err(key, "type", f"{f.get('label', key)} must be a list of tags")
            elif f.get("vocab") and vocab_lookup is not None:
                allowed = vocab_lookup(f["vocab"])
                for x in v:
                    if x and x not in allowed:
                        err(key, "vocab_unknown", f"tag '{x}' not registered in {f['vocab']}")
    return errors


def _bounds(key, v, f, errors):
    lo, hi = f.get("min"), f.get("max")
    if lo is not None and v < lo:
        errors.append({"field": key, "code": "min",
                       "message": f"{f.get('label', key)} ≥ {lo}"})
    if hi is not None and v > hi:
        errors.append({"field": key, "code": "max",
                       "message": f"{f.get('label', key)} ≤ {hi}"})


def apply_defaults(schema: list, payload: dict) -> dict:
    """Fill in declared defaults for absent keys (server-side, on create).
    Recurses into group items so nested defaults actually apply (PLAN §24:
    flow outcomes carry their weight default whatever client authored them)."""

    def fill(fields, obj):
        out = dict(obj)
        for f in fields:
            if not isinstance(f, dict):
                continue
            k = f.get("key")
            if not k:
                continue
            if k not in out:
                if "default" in f:
                    out[k] = f["default"]
            elif f.get("type") == "group" and isinstance(out[k], list):
                sub = f.get("fields") or []
                out[k] = [fill(sub, item) if isinstance(item, dict) else item
                          for item in out[k]]
        return out

    return fill(schema, payload)

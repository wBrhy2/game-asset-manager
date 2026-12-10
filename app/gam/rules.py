"""Greying rules: registry + server evaluator (docs/PLAN.md §4.9, §24).
The SERVER is authoritative: asset rows carry verdicts from verdict() so
every client renders identically; frontend/js/rules.js only displays them."""

PREDICATES = {
    "file_role_present",     # {"file_role_present": "final", "equals": false}
    "capability_present",    # {"capability_present": "sprite_strip"} (builtin key or type name)
    "capability_unapproved", # {"capability_unapproved": "animation_clip"}
    "field_null",            # {"field_null": "target_w"}
    "field_empty",           # {"field_empty": "description"}
    "field_equals",          # {"field_equals": {"field": "done", "value": true}}
    "tag_in",                # {"tag_in": "boss-fight"}
}

EFFECTS = ("grey", "collapse")


def _is_bool(v) -> bool:
    """Strict for JSON: real booleans, or the 'true'/'false' strings the
    evaluator lowercases; numbers (even 0/1) are not booleans."""
    return isinstance(v, bool) or (isinstance(v, str) and v.lower() in ("true", "false"))


def validate_rules(rules) -> list[str]:
    problems = []
    if not isinstance(rules, list):
        return ["rules must be a list"]
    for i, r in enumerate(rules):
        if not isinstance(r, dict) or not isinstance(r.get("when"), dict):
            problems.append(f"rule {i}: missing 'when' predicate object")
            continue
        keys = set(r["when"])
        if not keys & PREDICATES:
            problems.append(f"rule {i}: no known predicate in {sorted(keys)}")
        # PLAN §24: the saved JSON must only ever hold what the evaluator
        # understands - unknown keys are rejected, not silently dropped
        # (the Settings builder used to lose predicates this way).
        unknown = keys - PREDICATES - {"equals"}
        if unknown:
            problems.append(f"rule {i}: unknown predicate(s) {sorted(unknown)}")
        if "equals" in keys and "file_role_present" not in keys:
            problems.append(f"rule {i}: 'equals' only modifies file_role_present")
        # PLAN §24: the PARAMS are validated too, not just the keys.
        # match_rule runs inside GET /api/subtabs/{id}/assets (via verdict),
        # so a saved malformed param (dict where a string is read, unhashable
        # .get key, ...) would 500 the whole asset list on every row render.
        for key in sorted(keys & PREDICATES):
            param = r["when"][key]
            if key == "field_equals":
                if (not isinstance(param, dict)
                        or not isinstance(param.get("field"), str)
                        or not param["field"].strip()):
                    problems.append(f"rule {i}: field_equals needs an object "
                                    f"with a non-empty 'field' string")
            elif not isinstance(param, str) or not param.strip():
                if key == "file_role_present":
                    problems.append(f"rule {i}: file_role_present needs "
                                    f"a non-empty role string")
                else:
                    problems.append(f"rule {i}: {key} needs a non-empty string")
        if "equals" in keys and not _is_bool(r["when"]["equals"]):
            problems.append(f"rule {i}: 'equals' must be a boolean or 'true'/'false'")
        if r.get("effect", "grey") not in EFFECTS:
            problems.append(f"rule {i}: effect must be grey|collapse")
    return problems


def describe(rule: dict) -> str:
    """Short human label for the grey-out tooltip (mirrors rules.js, which
    now renders this server-sent verdict instead of re-evaluating)."""
    w = rule.get("when", {})
    parts = []
    for k, v in w.items():
        if k == "equals":
            continue
        if k == "file_role_present":
            role = v if isinstance(v, str) else (v or {}).get("role")
            # match_rule defaults a missing 'equals' to True (presence), so
            # the label must read "has X" for legacy presence rules
            parts.append(f"has {role}" if w.get("equals", True) else f"no {role}")
        elif k == "capability_unapproved":
            parts.append(f"{v} unapproved")
        elif k == "capability_present":
            parts.append(f"has {v}")
        elif k == "field_null":
            parts.append(f"missing {v}")
        elif k == "field_empty":
            parts.append(f"empty {v}")
        elif k == "field_equals":
            parts.append(f"{v.get('field')}={v.get('value')}")
        elif k == "tag_in":
            parts.append(f"tag: {v}")
    return " and ".join(parts) or rule.get("name", "rule")


def verdict(asset: dict, rules_list: list) -> dict:
    """The single source of truth for row presentation (PLAN §24): the asset
    rows carry {grey: label|null, collapse: bool} so every client - the web
    UI, MCP, REST - greys identically instead of mirroring match_rule."""
    out = {"grey": None, "collapse": False}
    for r in rules_list or []:
        if match_rule(r, asset):
            if r.get("effect", "grey") == "collapse":
                out["collapse"] = True
            elif not out["grey"]:
                out["grey"] = describe(r)
    return out


def match_rule(rule: dict, asset: dict) -> bool:
    """asset: {name, description, done, target_w, target_h,
    files: [...], caps: [{builtin_key, type_name, approved, payload}...]}"""
    when = rule.get("when", {})
    for key, param in when.items():
        if key == "file_role_present":
            role = param if isinstance(param, str) else (param or {}).get("role")
            present = any(f["role"] == role for f in asset["files"])
            want = when.get("equals", True)
            if isinstance(want, str):
                want = want.lower() != "false"
            if present != bool(want):
                return False
        elif key == "capability_present":
            if not any(c["builtin_key"] == param or c["type_name"] == param
                       for c in asset["caps"]):
                return False
        elif key == "capability_unapproved":
            hit = [c for c in asset["caps"]
                   if c["builtin_key"] == param or c["type_name"] == param]
            if not hit or not any(not c["approved"] for c in hit):
                return False
        elif key == "field_null":
            if asset.get(param) is not None:
                return False
        elif key == "field_empty":
            if (asset.get(param) or "").strip():
                return False
        elif key == "field_equals":
            field, value = param.get("field"), param.get("value")
            if asset.get(field) != value:
                return False
        elif key == "tag_in":
            tags = next((c for c in asset["caps"] if c["builtin_key"] == "tags"), None)
            vals = (tags or {}).get("payload", {}).get("values", []) if tags else []
            if param not in vals:
                return False
        # 'equals' is a modifier handled inside file_role_present, never alone
    return True

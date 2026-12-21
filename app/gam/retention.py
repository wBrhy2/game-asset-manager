"""Version retention (PLAN §68): one policy shape applied to the -vN trail.

The SAME object is used globally (app_settings key ``version_retention``) and
as a per-asset override (``assets.version_retention``). An override is merged
key by key over the global policy, so a NULL column inherits everything::

    {"enabled": true,
     "logic": "any",                    # how the KEEP rules combine
     "rules": [{"kind": "count", "keep": 10, "types": []},
               {"kind": "age", "days": 30, "types": ["source"]}],
     "max_mb": 0}                       # 0 = no storage cap

Rules are KEEP predicates. A count rule keeps the N newest versions it
governs; an age rule keeps versions younger than D days. ``types`` limits a
rule to versions holding that content ([] governs every version). With
``logic`` "any" a version survives when any governing rule keeps it, with
"all" it must satisfy every governing rule. A version no rule governs is
kept (a source-scoped rule says nothing about final-only versions).

``max_mb`` is a hard ceiling on the asset's own storage: game art, archived
original, editable source and every version - reference art is excluded by
construction (it lives under refs/ and other file rows). Oldest versions are
purged until the total fits; the newest version is never purged by the cap.
Rules can still purge it, exactly like any other version.

Purging moves files to ``library/.deleted/`` (the product never hard-erases);
the cap governs the asset's live footprint, not the trash folder.
"""
from __future__ import annotations

import time

from . import db, fsstore, uploads

DEFAULT: dict = {"enabled": True, "logic": "any", "rules": [], "max_mb": 0}
KEYS = ("enabled", "logic", "rules", "max_mb")
TYPES = ("final", "source")


def validate(cfg) -> list[str]:
    """Error strings for a policy object ([] = valid). Partial objects are
    valid: they are overrides or updates of the default policy."""
    if not isinstance(cfg, dict):
        return ["retention must be an object"]
    errs: list[str] = []
    unknown = set(cfg) - set(KEYS)
    if unknown:
        errs.append("unknown keys: " + ", ".join(sorted(unknown)))
    if "enabled" in cfg and not isinstance(cfg["enabled"], bool):
        errs.append("enabled must be true or false")
    if "logic" in cfg and cfg["logic"] not in ("any", "all"):
        errs.append("logic must be 'any' or 'all'")
    if "max_mb" in cfg:
        v = cfg["max_mb"]
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            errs.append("max_mb must be a whole number of megabytes, 0 = no cap")
    rules = cfg.get("rules", [])
    if not isinstance(rules, list):
        errs.append("rules must be a list")
        rules = []
    for i, r in enumerate(rules):
        n = i + 1
        if not isinstance(r, dict):
            errs.append(f"rule {n}: must be an object")
            continue
        extra = set(r) - {"kind", "keep", "days", "types"}
        if extra:
            errs.append(f"rule {n}: unknown keys: " + ", ".join(sorted(extra)))
        if r.get("kind") == "count":
            v = r.get("keep")
            if isinstance(v, bool) or not isinstance(v, int) or v < 1:
                errs.append(f"rule {n}: keep must be a whole number >= 1")
        elif r.get("kind") == "age":
            v = r.get("days")
            if isinstance(v, bool) or not isinstance(v, int) or v < 1:
                errs.append(f"rule {n}: days must be a whole number >= 1")
        else:
            errs.append(f"rule {n}: kind must be 'count' or 'age'")
        types = r.get("types", [])
        if (not isinstance(types, list)
                or any(t not in TYPES for t in types)):
            errs.append(f"rule {n}: types must be a list of final/source")
    return errs


def normalize(cfg: dict) -> dict:
    """Fill the defaults; keeps only known keys and canonical rule shapes."""
    out = dict(DEFAULT)
    for k in KEYS:
        if k in cfg:
            out[k] = cfg[k]
    out["enabled"] = bool(out["enabled"])
    out["logic"] = out["logic"] if out["logic"] in ("any", "all") else "any"
    out["max_mb"] = int(out["max_mb"] or 0)
    rules = []
    for r in out["rules"] or []:
        if not isinstance(r, dict):
            continue
        if r.get("kind") == "count":
            rules.append({"kind": "count", "keep": int(r["keep"]),
                          "types": list(r.get("types") or [])})
        elif r.get("kind") == "age":
            rules.append({"kind": "age", "days": int(r["days"]),
                          "types": list(r.get("types") or [])})
    out["rules"] = rules
    return out


def merge(global_cfg: dict, override) -> dict:
    """The effective policy: override keys replace global ones. A non-dict
    override (NULL column) inherits the global policy wholesale."""
    out = normalize(global_cfg)
    if isinstance(override, dict):
        for k in KEYS:
            if k in override:
                out[k] = override[k]
        out = normalize(out)
    return out


def load_global(cur) -> dict:
    cur.execute("SELECT value::text FROM app_settings WHERE key = 'version_retention'")
    row = cur.fetchone()
    if not row:
        return dict(DEFAULT)
    import json
    try:
        return normalize(json.loads(row[0]))
    except (ValueError, TypeError):
        return dict(DEFAULT)


def effective_for(cur, asset_id: str) -> dict:
    cur.execute("SELECT version_retention::text FROM assets WHERE id = %s",
                (asset_id,))
    row = cur.fetchone()
    override = None
    if row and row[0]:
        import json
        try:
            override = json.loads(row[0])
        except ValueError:
            override = None
    return merge(load_global(cur), override)


def _scope_covers(old_rule: dict, new_rule: dict) -> bool:
    """True when the new rule's type scope covers the old rule's ([] = all)."""
    nt = set(new_rule.get("types") or [])
    if not nt:
        return True
    return set(old_rule.get("types") or TYPES) <= nt


def may_reduce(old: dict, new: dict) -> bool:
    """True unless the change is provably looser (keeps at least as much).

    Loosening is what the write permission covers; anything that could purge
    more needs the delete permission. Conservative by design: an unprovable
    change counts as reducing."""
    if not new.get("enabled", True):
        return False            # turned off: keeps everything
    if not old.get("enabled", True):
        return True             # turned on
    oc, nc = int(old.get("max_mb") or 0), int(new.get("max_mb") or 0)
    if nc != 0 and (oc == 0 or nc < oc):
        return True
    orules, nrules = old.get("rules") or [], new.get("rules") or []
    if not nrules:
        return False            # no rule: every version is ungoverned and kept
    if new.get("logic") == "all" and old.get("logic") != "all":
        return True
    if new.get("logic") == "all":
        # intersection: a new rule narrows unless an old rule is at least
        # as narrow
        for r in nrules:
            want = int(r.get("keep") or r.get("days") or 0)
            if not any(o.get("kind") == r.get("kind")
                       and int(o.get("keep") or o.get("days") or 0) <= want
                       and _scope_covers(o, r) for o in orules):
                return True
        return False
    # "any": the union must not lose an old protection
    for o in orules:
        want = int(o.get("keep") or o.get("days") or 0)
        if not any(r.get("kind") == o.get("kind")
                   and int(r.get("keep") or r.get("days") or 0) >= want
                   and _scope_covers(o, r) for r in nrules):
            return True
    return False


def _types(entry: dict) -> set:
    out = set()
    if entry.get("path") or entry.get("original_path"):
        out.add("final")
    if entry.get("source_path"):
        out.add("source")
    return out


def purge_plan(entries: list[dict], cfg: dict, base_bytes: int = 0,
               now: float | None = None) -> list[dict]:
    """The versions a policy removes, oldest-first. Pure: no disk writes."""
    now = time.time() if now is None else now
    if not cfg.get("enabled", True) or not entries:
        return []
    newest_first = list(reversed(entries))
    rules = [r for r in (cfg.get("rules") or []) if isinstance(r, dict)]
    protected: list[set] = []
    for r in rules:
        types = set(r.get("types") or [])
        matching = [e for e in newest_first
                    if not types or _types(e) & types]
        if r.get("kind") == "count":
            protected.append({e["n"] for e in
                              matching[:max(0, int(r.get("keep") or 0))]})
        elif r.get("kind") == "age":
            horizon = now - int(r.get("days") or 0) * 86400
            protected.append({e["n"] for e in matching
                              if (e.get("mtime") or 0) >= horizon})
        else:
            protected.append(set())
    keep: set = set()
    any_logic = (cfg.get("logic") or "any") != "all"
    for e in newest_first:
        etypes = _types(e)
        governing = [i for i, r in enumerate(rules)
                     if not (r.get("types") or []) or etypes & set(r["types"])]
        if not governing:
            keep.add(e["n"])
            continue
        verdicts = [e["n"] in protected[i] for i in governing]
        if (any(verdicts) if any_logic else all(verdicts)):
            keep.add(e["n"])
    purge = [e for e in entries if e["n"] not in keep]
    cap = int(cfg.get("max_mb") or 0)
    if cap > 0:
        cap_bytes = cap * 1024 * 1024
        total = int(base_bytes) + sum(int(e.get("bytes") or 0) for e in entries)
        purge_ns = {e["n"] for e in purge}
        newest_n = entries[-1]["n"]
        for e in entries:                       # oldest first
            if total <= cap_bytes:
                break
            if e["n"] in purge_ns or e["n"] == newest_n:
                continue
            purge.append(e)
            purge_ns.add(e["n"])
            total -= int(e.get("bytes") or 0)
    return purge


def enforce_asset(asset_id: str) -> dict:
    """Apply the effective policy to one asset: decide, then trash. Takes the
    asset row lock so a concurrent save cannot archive a file mid-purge."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM assets WHERE id = %s FOR UPDATE",
                        (asset_id,))
            if not cur.fetchone():
                return {"purged": [], "trashed_to": None}
            ctx, entries = uploads.versions_for_asset(cur, asset_id)
            if ctx is None:
                return {"purged": [], "trashed_to": None}
            cfg = effective_for(cur, asset_id)
            cur.execute("""SELECT path, original_path FROM files
                           WHERE asset_id = %s AND role = 'final'""", (asset_id,))
            base = 0
            for r in cur.fetchall():
                for rel in r:
                    if rel and fsstore.resolve(rel).is_file():
                        base += fsstore.resolve(rel).stat().st_size
            if ctx.get("source_path") and fsstore.resolve(ctx["source_path"]).is_file():
                base += fsstore.resolve(ctx["source_path"]).stat().st_size
            purge = purge_plan(entries, cfg, base_bytes=base)
            paths = []
            for e in purge:
                for k in ("path", "original_path", "source_path"):
                    if e.get(k):
                        paths.append(fsstore.resolve(e[k]))
            trashed = fsstore.trash_paths(paths, f"retention-{ctx['name']}") if paths else None
            if purge:
                conn.commit()
    return {"purged": [e["label"] for e in purge],
            "trashed_to": str(trashed) if trashed else None}


def sweep(heartbeat=None) -> dict:
    """Apply retention to every asset (the job behind a global policy change)."""
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT id::text FROM assets ORDER BY sort_order, name")
        ids = [r[0] for r in cur.fetchall()]
    assets = versions = 0
    for i, aid in enumerate(ids):
        if heartbeat and i % 25 == 0:
            heartbeat()
        r = enforce_asset(aid)
        if r["purged"]:
            assets += 1
            versions += len(r["purged"])
    return {"assets_scanned": len(ids), "assets_purged": assets,
            "versions_purged": versions}

"""One payload validation path for capability values and spawn mechanisms.

capability_values.payload and floorplan_spawns.mechanism store the same
Event flow JSON, so the shape and lookup checks (PLAN §25/§30) live here
once. Callers own the transaction and pass the schema they validate against.
"""
from . import capschema, db, vocabs
from .deps import Invalid


def vocab_lookup(extra: dict[str, set] | None = None):
    """name -> registered values. `extra` unions caller-supplied values in
    (a floorplan spawn flow may reference its plan's spawn tags)."""
    cache: dict[str, set[str]] = {}
    extra = extra or {}

    def lookup(name: str) -> set[str]:
        if name not in cache:
            with db.get_conn() as conn, conn.cursor() as cur:
                cur.execute("SELECT value FROM vocab_entries WHERE vocab = %s",
                            (name,))
                cache[name] = {r[0] for r in cur.fetchall()} | set(extra.get(name, ()))
        return cache[name]

    return lookup


def _prefixed(errs: list[dict], prefix: str) -> list[dict]:
    if not prefix:
        return errs
    return [{**e, "field": f"{prefix}.{e.get('field', '_')}"} for e in errs]


def payload_or_422(cur, schema, payload, *, extra_vocab=None,
                   prefix: str = "") -> dict:
    """Apply defaults, validate shape + lookups, then the game-var type hook.
    Returns the normalized payload or raises 422 with the shared error shape."""
    p = capschema.apply_defaults(schema, payload)

    def file_lookup(fid: str) -> bool:
        cur.execute("SELECT 1 FROM files WHERE id::text = %s", (fid,))
        return cur.fetchone() is not None

    def obj_lookup(oid: str) -> bool:
        # a tab, subtab or asset row with that uuid (ids are uuid PKs)
        for tb in ("assets", "subtabs", "tabs"):
            cur.execute(f"SELECT 1 FROM {tb} WHERE id::text = %s", (oid,))
            if cur.fetchone():
                return True
        return False

    errs = capschema.validate_payload(schema, p,
                                      vocab_lookup=vocab_lookup(extra_vocab),
                                      file_lookup=file_lookup,
                                      obj_lookup=obj_lookup)
    if errs:
        raise Invalid(_prefixed(errs, prefix))
    var_errs = vocabs.check_var_payloads(schema, p)
    if var_errs:
        raise Invalid(_prefixed(var_errs, prefix))
    return p

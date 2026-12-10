"""Startup schema migrations: never edit applied files, add a new one."""
import hashlib
import logging
from pathlib import Path

from . import config, db

log = logging.getLogger("gam.migrations")

_ENSURE = """
CREATE TABLE IF NOT EXISTS schema_version (
    name        text PRIMARY KEY,
    checksum    text NOT NULL,
    applied_at  timestamptz NOT NULL DEFAULT now()
);
"""


def _checksum(sql: str) -> str:
    return hashlib.sha256(sql.encode("utf-8")).hexdigest()[:16]


def run() -> list[str]:
    """Apply unapplied app/migrations/*.sql in filename order.

    Each file runs in its own transaction. Rehashing an already-applied
    file is a hard error (the constitution: applied migrations are frozen).
    Returns the list of newly applied names.
    """
    files: list[Path] = sorted(config.MIGRATIONS_DIR.glob("*.sql"))
    applied_now: list[str] = []
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_ENSURE)
            cur.execute("SELECT name, checksum FROM schema_version ORDER BY name")
            known = dict(cur.fetchall())
        for path in files:
            sql = path.read_text(encoding="utf-8")
            digest = _checksum(sql)
            if path.name in known:
                if known[path.name] != digest:
                    raise RuntimeError(
                        f"migration {path.name} changed after being applied "
                        f"(recorded {known[path.name]}, file {digest})"
                    )
                continue
            log.info("applying migration %s", path.name)
            with conn.cursor() as cur:
                cur.execute(sql)
                cur.execute(
                    "INSERT INTO schema_version (name, checksum) VALUES (%s, %s)",
                    (path.name, digest),
                )
            conn.commit()
            applied_now.append(path.name)
    return applied_now

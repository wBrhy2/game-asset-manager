"""The MCP mode switch (Settings > Agent / MCP): off, read_only or full.

One app_settings row (key mcp_mode) decides how much of the MCP surface an
agent may use. The /mcp edge reads it, and the auth middleware reads it for
the in-process REST calls MCP tools make, which carry one marker header.

- off: /mcp answers 503 for every request.
- read_only: MCP callers may read, every mutation is refused with 403.
- full: the tools act with the caller's own permissions (the default).

Reads are best effort. A missing row or a database outage means full, so
the endpoint never closes because of a settings read.
"""
import json

from . import db

KEY = "mcp_mode"
DEFAULT = "full"
MODES = ("off", "read_only", "full")

# Set by the MCP tool client (mcpserver._client) on every in-process REST
# call. The auth middleware uses it to tell MCP traffic from a plain client.
MARKER_HEADER = "x-gam-mcp"


def mode() -> str:
    """The effective mode, falling back to full when it cannot be read."""
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT value::text FROM app_settings WHERE key = %s",
                        (KEY,))
            row = cur.fetchone()
        value = json.loads(row[0]) if row else DEFAULT
        return value if value in MODES else DEFAULT
    except Exception:  # noqa: BLE001 - a settings read must never break a request
        return DEFAULT


def validate(value) -> list[dict]:
    """Problems with an incoming mode value ([] = ok), Invalid-shaped."""
    if not isinstance(value, str):
        return [{"field": KEY, "code": "type", "message": "must be a string"}]
    if value not in MODES:
        return [{"field": KEY, "code": "enum",
                 "message": "must be one of: " + ", ".join(MODES)}]
    return []

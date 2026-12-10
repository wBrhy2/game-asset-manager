"""Instance display name for the top banner (docs/PLAN.md §44).

The banner shows one centered string: the name of this GAM instance, used
as the game/project label. Out of the box it is the mDNS service name
(``GAM-<stack>`` from ``GAM_NAME``, PLAN §23); an admin can override it in
Settings with a free-form display string (the game name, a project title).
Stored server-side in ``app_settings`` under key ``instance_display`` as
``{"display_name": "..."}``, so every account and browser sees the same
banner. An empty/absent value means "fall back to the instance name" -
clearing the field in Settings is the reset.

Reads are best-effort by design: ``/api/meta`` is public and must answer
before login and even with the DB down, so a failed read falls back to the
env-derived default instead of failing the shell boot.
"""
import json

from . import db, mdns

KEY = "instance_display"
MAX_LEN = 80


def default_name() -> str:
    """The env-derived instance name (``GAM-<stack>``): what the banner
    shows until an override is saved."""
    return mdns.build_spec()["service_name"]


def validate(value) -> list[str]:
    """Problems with a proposed ``instance_display`` value ([] = valid).
    Shared by the settings endpoint so REST and the UI agree."""
    if not isinstance(value, dict):
        return ["instance display must be an object"]
    problems = []
    for k in value:
        if k != "display_name":
            problems.append(f"unknown field {k!r}")
    name = value.get("display_name")
    if name is not None:
        if not isinstance(name, str):
            problems.append("display_name must be text")
        else:
            stripped = name.strip()
            if len(stripped) > MAX_LEN:
                problems.append(f"display_name is at most {MAX_LEN} characters")
            if any(ord(c) < 32 or ord(c) == 127 for c in stripped):
                problems.append("display_name must not contain control characters")
    return problems


def normalize(value) -> dict:
    """Stored form of a validated value: trimmed, empty override dropped
    (so the effective name falls back to the instance name)."""
    name = (value.get("display_name") or "").strip() if isinstance(value, dict) else ""
    return {"display_name": name} if name else {}


def stored_name() -> str:
    """The saved override ("" when none, or when the DB cannot be read)."""
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT value::text FROM app_settings WHERE key = %s", (KEY,))
            r = cur.fetchone()
        if not r:
            return ""
        data = json.loads(r[0])
        name = data.get("display_name") if isinstance(data, dict) else None
        return name.strip() if isinstance(name, str) else ""
    except Exception:  # noqa: BLE001 - meta must never fail on this read
        return ""


def effective_name() -> str:
    """What the banner shows: the override when set, else the instance name."""
    return stored_name() or default_name()

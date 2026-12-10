"""Tailscale sidecar gate + status for the Settings wizard
(docs/PLAN.md §35/§37/§39).

Two consents must both hold before any tunnel can exist:

1. every account password is real - no users row carries must_change
   (PLAN §33 seeds the bootstrap admin with the default pair),
2. an admin turned on the switch - app_settings key remote_enroll.

The app enforces both by writing (or removing) the sentinel file
RUNTIME_DIR/remote/allow-enroll. The sidecar's wrapper is a resident
supervisor: with no sentinel it logs a reason (gate.txt) and waits, so
nothing dials tailscale.com; the moment the sentinel appears it starts the
tunnel, and the moment it disappears it runs `tailscale logout` and stops.
There is no host file to create and no restart step (PLAN §39). The
boundaries that still hold are mounts and networks: the app mounts neither
the sidecar state bind nor the payload volume, and the sidecar shares no
Docker network with app or db.

The status reader is pure file I/O behind GET /api/remote/status, which
the policy table restricts to users.manage (PLAN §37): enrollment is an
admin act, not a browsing detail. Never keys, never raw file content.
GET /api/remote/banner is the one narrow exception for every signed-in
account: it reports only whether a tunnel is live and its node address, so
an unexpected claim is visible to everyone in the app shell.
"""
import json
import re
import time
from pathlib import Path

from fastapi import APIRouter
from psycopg2.extras import Json
from pydantic import BaseModel

from .. import config, db
from ..deps import Conflict

router = APIRouter()

STALE_S = 90          # status.json older than this: sidecar is not running
MAX_DETAIL = 200
LOGIN_URL = re.compile(r"^https://login\.tailscale\.com/a/[A-Za-z0-9]+$")
TOGGLE_KEY = "remote_enroll"

# UI states: off | gated | waiting | needs-login | enrolled | error
# (waiting = sidecar up but no login URL parsed yet, or unknown backend state)


def _report_dir() -> Path:
    return Path(config.RUNTIME_DIR) / "remote"


def read_status(report: Path) -> dict:
    """Pure file reader, unit-testable with any directory."""
    out = {"state": "off", "url": None, "hostname": None, "login_url": None,
           "version": None, "age_s": None, "detail": "", "reason": None}

    gate = report / "gate.txt"
    if gate.is_file():
        try:
            reason = gate.read_text(encoding="utf-8").strip()
        except OSError:
            reason = ""
        if reason in ("marker", "enroll-flag"):
            # "marker" is the retired §37 host-file tier: an old state
            # folder may still carry it, and the UI treats it as the
            # toggle state. Never written again.
            out["state"] = "gated"
            out["reason"] = reason
            return out

    nl = report / "needs-login.txt"
    if nl.is_file():
        try:
            candidate = nl.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            candidate = ""
        if LOGIN_URL.match(candidate):
            out["login_url"] = candidate

    sj = report / "status.json"
    if sj.is_file():
        try:
            out["age_s"] = int(time.time() - sj.stat().st_mtime)
            data = json.loads(sj.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            out["state"] = "error"
            out["detail"] = "status.json is not readable yet"
            return out
        if out["age_s"] > STALE_S:
            out["detail"] = ("the sidecar stopped reporting - check that "
                             "the tailscale container is running")
            return out  # state stays off: the container is gone or frozen
        if not isinstance(data, dict):
            out["state"] = "error"
            out["detail"] = "status.json has an unexpected shape"
            return out

        out["version"] = str(data.get("Version") or "")[:32] or None
        self_info = data.get("Self") or {}
        domains = [d for d in (self_info.get("CertDomains") or [])
                   if isinstance(d, str)]
        dns = self_info.get("DNSName")
        if isinstance(dns, str) and dns:
            out["hostname"] = dns.strip().rstrip(".").lower()[:253] or None
        cert_url = None
        if domains:
            first = domains[0].strip().rstrip("/.").lower()
            if first:
                cert_url = "https://" + first[:253] + "/"
        out["url"] = cert_url or (
            "https://" + out["hostname"] + "/" if out["hostname"] else None)

        backend = data.get("BackendState")
        if backend == "Running":
            out["state"] = "enrolled"
            if not cert_url:
                out["detail"] = ("logged in, but HTTPS is not issued yet - "
                                 "enable MagicDNS + HTTPS in the tailnet admin")
        elif backend == "NeedsLogin":
            out["state"] = "needs-login" if out["login_url"] else "waiting"
        else:
            out["state"] = "waiting"
    elif out["login_url"]:
        out["state"] = "needs-login"   # URL surfaced before the first poll

    err = report / "error.txt"
    if err.is_file():
        try:
            detail = err.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            detail = ""
        if detail:
            out["state"] = "error"
            out["detail"] = detail[:MAX_DETAIL]
    return out


# ---------------------------------------------------------------- gate

def _hardened() -> bool:
    """True when no account still runs on a default/bootstrap password."""
    if not db.db_up():
        return False
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1 FROM users WHERE must_change LIMIT 1")
            return cur.fetchone() is None
    except Exception:
        return False


def _toggle() -> bool:
    if not db.db_up():
        return False
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT value::text FROM app_settings WHERE key = %s",
                        (TOGGLE_KEY,))
            r = cur.fetchone()
        return bool(r) and bool(json.loads(r[0]))
    except Exception:
        return False


def refresh_sentinel() -> bool:
    """Write or remove allow-enroll so it mirrors (hardened AND toggle).
    Cheap and idempotent: called by the status read, the toggle endpoint,
    every users mutation, and app startup."""
    allow = _hardened() and _toggle()
    d = _report_dir()
    f = d / "allow-enroll"
    try:
        if allow:
            d.mkdir(parents=True, exist_ok=True)
            f.write_text(f"ok {int(time.time())}\n", encoding="utf-8")
        elif f.exists():
            f.unlink()
    except OSError:
        pass
    return allow


class EnabledIn(BaseModel):
    enabled: bool


@router.get("/api/remote/status")
def remote_status():
    """Admin-only wizard view (policy table, PLAN §37): state of the
    mirrored sidecar files plus which consent tier is still missing."""
    refresh_sentinel()
    out = read_status(_report_dir())
    out["gate"] = {"password": _hardened(), "toggle": _toggle()}
    return out


@router.get("/api/remote/banner")
def remote_banner():
    """A tunnel flag for every signed-in account (PLAN §39). Deliberately
    narrow: enrolled/live address, or pending-claim when enrollment was
    started but the node has not joined a tailnet yet. No login URL, no
    gate tiers, no sidecar internals."""
    refresh_sentinel()
    s = read_status(_report_dir())
    enrolled = s["state"] == "enrolled"
    # "enabled but not linked": consent is on and the sidecar is trying to
    # enroll (waiting for / showing a login URL) but no node is claimed yet.
    pending = (_hardened() and _toggle()
               and s["state"] in ("needs-login", "waiting", "off"))
    return {"active": enrolled,
            "pending": pending,
            "hostname": s["hostname"] if enrolled else None,
            "url": s["url"] if enrolled else None}


@router.get("/api/remote/enabled")
def get_enabled():
    return {"enabled": _toggle()}


@router.post("/api/remote/enabled")
def set_enabled(body: EnabledIn):
    """Toggle remote enrollment (users.manage per the policy table). The
    resident sidecar reacts within ~5 s; no service restart is needed."""
    if not db.db_up():
        raise Conflict("database down")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO app_settings (key, value, updated_at)
               VALUES (%s, %s::jsonb, now())
               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value,
                   updated_at = now()""",
            (TOGGLE_KEY, Json(bool(body.enabled))))
    return {"ok": True, "enabled": bool(body.enabled),
            "sidecar_may_start": refresh_sentinel()}

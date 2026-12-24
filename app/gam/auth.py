"""Multi-user auth (docs/PLAN.md §33): session cookie for the browser, HTTP
Basic / Bearer for API and MCP clients, and a per-account permission set the
middleware enforces for the whole /api/ surface (REST and MCP alike, since
the MCP tools loop back through this ASGI app).

Accounts live in the users table. GAM_USER/GAM_PASSWORD only seed the first
admin on an empty database. Sessions stay stateless-looking for clients: the
cookie/bearer value is derived from the credentials (raw password never sits
in browser storage), and the users.sess column stores the same derivation so
a password change or rename invalidates that account's live sessions."""
import base64
import hashlib
import hmac
import secrets
from typing import Optional

import psycopg2
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from . import config, db, mcp_mode, perms

COOKIE_NAME = "gam_session"
COOKIE_MAX_AGE = 30 * 24 * 3600
PBKDF2_ITERATIONS = 100_000   # modest on purpose: every Basic-auth API call
                              # re-verifies, and this is a LAN threat model

# Guarded prefixes and their exemptions. Everything else (frontend assets) is
# public; data only ever flows through guarded endpoints. /api/users/me is a
# GET that answers null when anonymous: the shell needs the banner + button
# gating before login has happened.
GUARDED_PREFIX = "/api/"
PUBLIC_PATHS = {"/api/health", "/api/login", "/api/meta", "/api/users/me"}


# ------------------------------------------------------------------ passwords
def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                             bytes.fromhex(salt), PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt, hexhash = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                 bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(dk.hex(), hexhash)
    except (ValueError, AttributeError):
        return False


def session_token(user: str, password: str) -> str:
    """Opaque cookie/bearer value derived from the credentials. Kept stable
    with the pre-§33 format; verification now matches it against users.sess
    (written at login/password-set time) instead of a single env account."""
    return hashlib.sha256(f"gam-session|{user}|{password}".encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ user lookup
_COLS = "id, username, perms, must_change, all_tabs"


def get_user_by_name(username: str) -> Optional[dict]:
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT {_COLS}, pass_hash FROM users "
                        "WHERE lower(username) = lower(%s)", (username,))
            r = cur.fetchone()
    except psycopg2.Error:
        return None          # DB down: nobody can sign in (401), never a bypass
    if not r:
        return None
    return {"id": str(r[0]), "username": r[1], "perms": list(r[2] or []),
            "must_change": r[3], "all_tabs": bool(r[4]), "pass_hash": r[5]}


def get_user_by_token(token: str) -> Optional[dict]:
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT {_COLS} FROM users WHERE sess = %s", (token,))
            r = cur.fetchone()
    except psycopg2.Error:
        return None
    if not r:
        return None
    return {"id": str(r[0]), "username": r[1], "perms": list(r[2] or []),
            "must_change": r[3], "all_tabs": bool(r[4])}


def get_user_by_id(user_id: str) -> Optional[dict]:
    """Resolve an account by uuid. Worker connections act for a named user
    (GAM_EDITOR_WORKER_TOKEN), so their scopes are checked against this row."""
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT {_COLS} FROM users WHERE id::text = %s",
                        (str(user_id),))
            r = cur.fetchone()
    except psycopg2.Error:
        return None
    if not r:
        return None
    return {"id": str(r[0]), "username": r[1], "perms": list(r[2] or []),
            "must_change": r[3], "all_tabs": bool(r[4])}


def authenticate(user: str, password: str) -> Optional[dict]:
    """Verify plaintext credentials, refresh the row's live session token,
    return the user (without pass_hash). None on failure."""
    row = get_user_by_name(user)
    if not row or not verify_password(password, row["pass_hash"]):
        return None
    tok = session_token(row["username"], password)
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute("UPDATE users SET sess = %s, updated_at = now() "
                        "WHERE id = %s", (tok, row["id"]))
    except psycopg2.Error:
        return None
    row.pop("pass_hash", None)
    row["token"] = tok
    return row


def ensure_bootstrap_admin() -> bool:
    """Seed the env admin once (empty table). Returns True if it inserted."""
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1 FROM users LIMIT 1")
            if cur.fetchone():
                return False
            cur.execute(
                """INSERT INTO users (username, pass_hash, perms, must_change)
                   VALUES (%s, %s, ARRAY['*'], true)""",
                (config.ADMIN_USER, hash_password(config.ADMIN_PASSWORD)))
    except psycopg2.Error:
        return False
    return True


# ------------------------------------------------------------------ enforcement
class Forbidden(HTTPException):
    """403 with the missing permission key in the body (API contract §33)."""

    def __init__(self, perm: str):
        self.perm = perm
        super().__init__(status_code=403,
                         detail={"message": "Insufficient permissions.",
                                 "permission": perm})


def _forbidden(perm: str) -> JSONResponse:
    return JSONResponse(status_code=403,
                        content={"detail": {"message": "Insufficient permissions.",
                                            "permission": perm}})


def _presented_token(request: Request) -> Optional[str]:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.cookies.get(COOKIE_NAME)


def resolve_user(request: Request) -> Optional[dict]:
    """Identify the caller from Basic credentials or the session token."""
    header = request.headers.get("authorization", "")
    if header.lower().startswith("basic "):
        try:
            raw = base64.b64decode(header[6:].strip()).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None
        user, _, password = raw.partition(":")
        return authenticate(user, password)
    tok = _presented_token(request)
    return get_user_by_token(tok) if tok else None


def is_authorized(request: Request) -> bool:
    """Public edge check (used by the /mcp ASGI bridge). Fine-grained
    enforcement happens on the in-process REST calls it forwards."""
    return resolve_user(request) is not None


def current_user(request: Request) -> Optional[dict]:
    """The middleware-resolved user, or a fresh resolve (ASGI-transport
    calls and non-middleware paths)."""
    user = getattr(request.state, "user", None)
    return user if user is not None else resolve_user(request)


def require(request: Request, perm: str) -> None:
    """Router-side check for body-dependent permissions (runner kind,
    export prune). Raises 403 shaped like the middleware's."""
    user = current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not perms.has(user["perms"], perm):
        raise Forbidden(perm)


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if not path.startswith(GUARDED_PREFIX) or path in PUBLIC_PATHS:
            return await call_next(request)
        user = resolve_user(request)
        if user is None:
            return JSONResponse(
                status_code=401,
                content={"detail": "Authentication required."},
            )
        # MCP mode read_only (Settings > Agent / MCP): tools keep their reads
        # but every mutation is refused, whoever the account is. Only the
        # marker mcpserver._client sets is affected, so plain REST clients
        # are untouched.
        if (mcp_mode.MARKER_HEADER in request.headers
                and request.method not in ("GET", "HEAD")
                and mcp_mode.mode() == "read_only"):
            return JSONResponse(
                status_code=403,
                content={"detail": "MCP is in read-only mode"},
            )
        needed = perms.required_perm(request.method, path)
        if needed is not None and not perms.covers(user["perms"], needed):
            key = needed if isinstance(needed, str) else " | ".join(needed)
            return _forbidden(key)
        request.state.user = user
        return await call_next(request)


router = APIRouter()


class LoginBody(BaseModel):
    user: str
    password: str


@router.post("/api/login")
def login(body: LoginBody, response: Response):
    out = authenticate(body.user, body.password)
    if out is None:
        return JSONResponse(status_code=401,
                            content={"detail": "Invalid username or password."})
    response.set_cookie(
        COOKIE_NAME, out["token"],
        max_age=COOKIE_MAX_AGE, httponly=True, samesite="lax", path="/",
    )
    return {"ok": True}


@router.post("/api/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}

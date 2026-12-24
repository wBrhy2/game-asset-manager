"""/api/users — account administration (docs/PLAN.md §33). Everything here
needs the users.manage permission except GET /api/users/me (auth-only,
answers null when anonymous so the login shell can render) and
PUT /api/users/me/password (self-service, needs the current password).

The last holder of users.manage can never be deleted or demoted: no lockout
by construction. A password change or rename always kills that account's
live cookie/bearer (the token derivation embeds both); the client re-logs in.
Admins changing someone else's password never need their own password: LAN
trust model, the permission check is the enforcement."""
import json
import re

import psycopg2
from fastapi import APIRouter, Request
from pydantic import BaseModel

from .. import auth, db, perms, scopes
from ..deps import Conflict, Invalid
from .remote import refresh_sentinel

router = APIRouter()

USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@-]{0,63}$")


def _bad(field: str, code: str, message: str) -> Invalid:
    return Invalid([{"field": field, "code": code, "message": message}])


def _check_username(raw: str) -> str:
    name = (raw or "").strip()
    if not USERNAME_RE.match(name):
        raise _bad("username", "name",
                   "letters/digits/._@- only, 1-64 chars, must start with a "
                   "letter or digit")
    return name


def _check_perms(lst) -> list[str]:
    errs = perms.validate_keys(lst)
    if errs:
        raise Invalid([{"field": "perms", "code": "perm", "message": e}
                       for e in errs])
    return sorted(set(lst))  # de-dup, deterministic stored order


def _check_password(pw: str):
    if len(pw or "") < 4:
        raise _bad("password", "short", "passwords need at least 4 characters")


def _manage_holders(cur) -> int:
    cur.execute("SELECT count(*) FROM users WHERE '*' = ANY(perms) "
                "OR 'users.manage' = ANY(perms)")
    return int(cur.fetchone()[0])


def _loses_manage(perms_old: list[str], perms_new: list[str]) -> bool:
    return (perms.has(perms_old, "users.manage")
            and not perms.has(perms_new, "users.manage"))


@router.get("/api/perms")
def registry():
    """The permission registry (order + labels for the Users screen grid)."""
    return perms.PERMS


@router.get("/api/users/me")
def me(request: Request):
    user = auth.current_user(request)
    if user is None:
        return None
    effective_all = (perms.has(user["perms"], perms.WILDCARD)
                     or bool(user["all_tabs"]))
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT prefs FROM users WHERE id = %s", (user["id"],))
        prefs = (cur.fetchone() or [{}])[0] or {}
    return {"username": user["username"], "perms": user["perms"],
            "must_change": user["must_change"],
            # per-account preferences (PLAN §65): the editor default today
            "prefs": prefs,
            # effective: '*' covers every tab, now and future (PLAN §41)
            "all_tabs": effective_all,
            # the UI disables edits on view-only tabs; server decides anyway
            "tab_access": {} if effective_all
            else (scopes.access_map(user) or {})}


class MePrefs(BaseModel):
    editor: str | None = None


EDITOR_PREFS = ("prompt", "piskel", "pixelorama", "libresprite")


@router.patch("/api/users/me/prefs")
def my_prefs(request: Request, body: MePrefs):
    """Per-account preferences (PLAN §65). Any signed-in account edits its
    own only; the allowlist lives here so users.prefs stays a generic bag."""
    actor = auth.current_user(request)
    if not actor:
        raise Conflict("not signed in")
    patch: dict = {}
    if body.editor is not None:
        if body.editor not in EDITOR_PREFS:
            raise _bad("editor", "value",
                       f"editor must be one of {list(EDITOR_PREFS)}")
        patch["editor"] = body.editor
    if not patch:
        raise _bad("prefs", "empty", "nothing to update")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE users SET prefs = prefs || %s::jsonb, updated_at = now()
               WHERE id = %s RETURNING prefs""",
            (json.dumps(patch), actor["id"]))
        prefs = cur.fetchone()[0]
    return {"ok": True, "prefs": prefs}


class MePassword(BaseModel):
    current: str
    new: str


@router.put("/api/users/me/password")
def my_password(request: Request, body: MePassword):
    """Self-service password change (works without users.manage). Clears the
    must_change flag. The old cookie dies with the old derivation, so the
    caller re-logs in afterwards."""
    actor = auth.current_user(request)
    if not actor:
        raise Conflict("not signed in")
    row = auth.get_user_by_name(actor["username"])
    if not row or not auth.verify_password(body.current, row["pass_hash"]):
        raise _bad("current", "wrong", "current password is incorrect")
    _check_password(body.new)
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE users SET pass_hash = %s, must_change = false,
                       sess = NULL, updated_at = now() WHERE id = %s""",
            (auth.hash_password(body.new), row["id"]))
    refresh_sentinel()      # §37: may open the remote-enrollment gate
    return {"ok": True, "relogin": True}


def _check_tab_access(raw) -> dict[str, str]:
    """Validate {tab_id: 'view'|'edit'} (PLAN §41). Unknown ids are rejected;
    tab deletion cascades the grant away."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise _bad("tab_access", "shape", "tab_access must be an object")
    out: dict[str, str] = {}
    for tid, acc in raw.items():
        if acc not in ("view", "edit"):
            raise _bad("tab_access", "access",
                       "tab access must be 'view' or 'edit'")
        out[str(tid)] = acc
    if out:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT id::text FROM tabs WHERE id::text = ANY(%s)",
                        (list(out),))
            known = {r[0] for r in cur.fetchall()}
        missing = sorted(set(out) - known)
        if missing:
            raise _bad("tab_access", "unknown",
                       f"unknown tab id(s): {', '.join(missing[:5])}")
    return out


def _grant_map(cur) -> dict[str, dict[str, str]]:
    cur.execute("SELECT user_id::text, tab_id::text, access "
                "FROM user_tab_access")
    out: dict[str, dict[str, str]] = {}
    for uid, tid, acc in cur.fetchall():
        out.setdefault(uid, {})[tid] = acc
    return out


def _replace_grants(cur, user_id: str, grants: dict[str, str]) -> None:
    cur.execute("DELETE FROM user_tab_access WHERE user_id = %s", (user_id,))
    for tid, acc in grants.items():
        cur.execute("INSERT INTO user_tab_access (user_id, tab_id, access) "
                    "VALUES (%s, %s, %s)", (user_id, tid, acc))


class UserIn(BaseModel):
    username: str
    password: str
    perms: list[str] = []
    all_tabs: bool = False                    # PLAN §41: new accounts start scoped
    tab_access: dict[str, str] | None = None  # {tab_id: 'view'|'edit'}


@router.get("/api/users")
def list_users():
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id::text, username, perms, must_change, "
                        "all_tabs, created_at::text FROM users "
                        "ORDER BY lower(username)")
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            grants = _grant_map(cur)
    for r in rows:
        r["all_tabs"] = bool(r["all_tabs"])
        r["tab_access"] = {} if r["all_tabs"] else grants.get(r["id"], {})
    return rows


@router.post("/api/users", status_code=201)
def create_user(body: UserIn):
    name = _check_username(body.username)
    _check_password(body.password)
    plist = _check_perms(body.perms)
    grants = _check_tab_access(body.tab_access)
    all_tabs = bool(body.all_tabs) or perms.has(plist, perms.WILDCARD)
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO users (username, pass_hash, perms, all_tabs)
                   VALUES (%s, %s, %s, %s) RETURNING id::text""",
                (name, auth.hash_password(body.password), plist, all_tabs))
            uid = cur.fetchone()[0]
            if not all_tabs and grants:
                _replace_grants(cur, uid, grants)
    except psycopg2.errors.UniqueViolation:
        raise Conflict(f"username already exists: {name}")
    return {"id": uid, "username": name, "perms": plist,
            "all_tabs": all_tabs, "tab_access": {} if all_tabs else grants}


class UserPatch(BaseModel):
    username: str | None = None
    password: str | None = None
    perms: list[str] | None = None
    all_tabs: bool | None = None
    tab_access: dict[str, str] | None = None


@router.patch("/api/users/{user_id}")
def update_user(user_id: str, body: UserPatch):
    if (body.username is None and body.password is None
            and body.perms is None and body.all_tabs is None
            and body.tab_access is None):
        raise _bad("body", "empty", "nothing to change")
    plist = _check_perms(body.perms) if body.perms is not None else None
    username = _check_username(body.username) if body.username else None
    grants = (_check_tab_access(body.tab_access)
              if body.tab_access is not None else None)
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT username, perms, all_tabs FROM users WHERE id = %s",
                    (user_id,))
        r = cur.fetchone()
        if not r:
            raise Conflict("user not found")
        old_name, old_perms, old_all = r[0], list(r[1] or []), bool(r[2])
        if plist is not None and _loses_manage(old_perms, plist) \
                and _manage_holders(cur) <= 1:
            raise Conflict("cannot remove users.manage from the last admin")
        sets, args = [], []
        if username:
            sets.append("username = %s")
            args.append(username)
        if body.password is not None:
            _check_password(body.password)
            sets.append("pass_hash = %s")
            args.append(auth.hash_password(body.password))
        new_all = old_all
        if body.all_tabs is not None:
            new_all = body.all_tabs
        if plist is not None:
            sets.append("perms = %s")
            args.append(plist)
            if perms.has(plist, perms.WILDCARD):  # '*' covers every tab
                new_all = True
        if body.all_tabs is not None or (plist is not None and new_all):
            sets.append("all_tabs = %s")
            args.append(new_all)
        if body.password is not None:
            sets.append("must_change = false")
        if username or body.password is not None:  # token derivation dies
            sets.append("sess = NULL")
        sets.append("updated_at = now()")
        cur.execute(f"UPDATE users SET {', '.join(sets)} WHERE id = %s",
                    args + [user_id])
        if new_all:
            cur.execute("DELETE FROM user_tab_access WHERE user_id = %s",
                        (user_id,))
        elif grants is not None:
            _replace_grants(cur, user_id, grants)
    refresh_sentinel()
    return {"ok": True}


@router.delete("/api/users/{user_id}")
def delete_user(user_id: str):
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT username, perms FROM users WHERE id = %s", (user_id,))
        r = cur.fetchone()
        if not r:
            raise Conflict("user not found")
        if perms.has(list(r[1] or []), "users.manage") and _manage_holders(cur) <= 1:
            raise Conflict("cannot delete the last admin")
        cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
    refresh_sentinel()
    return {"ok": True, "deleted": r[0]}

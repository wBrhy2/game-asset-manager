"""Per-tab access scopes + review attribution (docs/PLAN.md §41).

All-tab accounts (`*` or `users.all_tabs`) keep the pre-§41 behavior. A scoped
account sees only the tabs listed in `user_tab_access`: `view` reads, `edit`
also writes. Area permissions (`library.write`, `files.write`, ...) still
decide WHAT a caller may do; the scope decides WHERE.

Review flags (`assets.done`, `files.approved`, `capability_values.approved`)
are a third axis: toggling one needs `review.approve` plus at least `view` on
the owning tab. A writer therefore never approves their own work, while a
reviewer needs no edit rights to sign off. Attribution (`done_by`,
`approved_by`) stores the approving username.

Routers call `require_request()` after resolving the owning tab. List routes
narrow their SQL with `access_map()` (None = all tabs) instead of checking
row by row.
"""
from fastapi import HTTPException

from . import auth, db, perms as permreg


class ScopeDenied(HTTPException):
    """403 for a tab-scope refusal (distinct from the area-perm wall)."""

    def __init__(self, all_required: bool = False):
        super().__init__(
            status_code=403,
            detail={
                "message": ("Only accounts with access to all tabs can do this."
                            if all_required else
                            "This account has no access to that tab."),
                "permission": "tab.all" if all_required else "tab.access",
            },
        )


def all_tabs(user) -> bool:
    return bool(user) and (permreg.WILDCARD in (user.get("perms") or [])
                           or bool(user.get("all_tabs")))


def access_map(user) -> dict[str, str] | None:
    """None = every tab (admin / all_tabs); else {tab_id: 'view'|'edit'}."""
    if all_tabs(user):
        return None
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT tab_id::text, access FROM user_tab_access "
                    "WHERE user_id = %s", (user["id"],))
        return {r[0]: r[1] for r in cur.fetchall()}


def visible_tab_ids(user) -> set[str] | None:
    """None = all tabs; else the set this account may read."""
    am = access_map(user)
    return None if am is None else set(am)


def visible_subtab_ids(user) -> set[str] | None:
    """None = all subtabs; else the subtabs under this account's tabs."""
    tids = visible_tab_ids(user)
    if tids is None:
        return None
    if not tids:
        return set()
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT id::text FROM subtabs "
                    "WHERE tab_id::text = ANY(%s)", (list(tids),))
        return {r[0] for r in cur.fetchall()}


def level(user, tab_id) -> str | None:
    """'edit', 'view' or None (no access)."""
    if all_tabs(user):
        return "edit"
    if not tab_id:
        return None
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT access FROM user_tab_access WHERE user_id = %s "
                    "AND tab_id::text = %s", (user["id"], str(tab_id)))
        r = cur.fetchone()
    return r[0] if r else None


def require(user, tab_id, need: str = "view") -> None:
    lv = level(user, tab_id)
    if lv is None or (need == "edit" and lv != "edit"):
        raise ScopeDenied()


def require_all(user) -> None:
    if not all_tabs(user):
        raise ScopeDenied(all_required=True)


def require_request(request, tab_id, need: str = "view") -> None:
    require(auth.current_user(request), tab_id, need)


def require_all_request(request) -> None:
    require_all(auth.current_user(request))


# ------------------------------------------------- owning-tab resolvers
_RESOLVERS = {
    "subtab": "SELECT tab_id::text FROM subtabs WHERE id::text = %s",
    "asset": ("SELECT s.tab_id::text FROM assets a JOIN subtabs s "
              "ON s.id = a.subtab_id WHERE a.id::text = %s"),
    "file": ("SELECT s.tab_id::text FROM files f JOIN assets a "
             "ON a.id = f.asset_id JOIN subtabs s ON s.id = a.subtab_id "
             "WHERE f.id::text = %s"),
    "cap": ("SELECT s.tab_id::text FROM capability_values cv "
            "JOIN assets a ON a.id = cv.asset_id JOIN subtabs s "
            "ON s.id = a.subtab_id WHERE cv.id::text = %s"),
    "owned_type": ("SELECT s.tab_id::text FROM capability_types ct "
                   "JOIN subtabs s ON s.id = ct.owner_subtab_id "
                   "WHERE ct.id::text = %s"),
}


def _resolve(kind: str, ident) -> str | None:
    if not ident:
        return None
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(_RESOLVERS[kind], (str(ident),))
        r = cur.fetchone()
    return r[0] if r else None


def tab_of_subtab(subtab_id) -> str | None:
    return _resolve("subtab", subtab_id)


def tab_of_asset(asset_id) -> str | None:
    return _resolve("asset", asset_id)


def tab_of_file(file_id) -> str | None:
    return _resolve("file", file_id)


def tab_of_cap(cap_id) -> str | None:
    return _resolve("cap", cap_id)


def tab_of_owned_type(type_id) -> str | None:
    return _resolve("owned_type", type_id)


# ----------------------------------------------------- job visibility
def job_visible(user, scope: dict | None) -> bool:
    """A scoped account sees a job only when every asset it scopes is in a
    tab they can view. Unscoped jobs (export, rebuild, sync) are admin-ish
    and hidden from tab-scoped accounts."""
    if all_tabs(user):
        return True
    ids = list((scope or {}).get("asset_ids") or [])
    if not ids:
        return False
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT count(DISTINCT a.id) FROM assets a
               JOIN subtabs s ON s.id = a.subtab_id
               WHERE a.id::text = ANY(%s)
                 AND s.tab_id IN (SELECT tab_id FROM user_tab_access
                                   WHERE user_id = %s)""",
            (ids, user["id"]))
        return int(cur.fetchone()[0]) >= len(set(ids))

"""Permission registry + route policy (docs/PLAN.md §33). ONE choke point:
the auth middleware consults required_perm(); routers consult require() only
for decisions the URL cannot express (job runner kind, export prune option).
Reads (GET/HEAD) are open to every signed-in account. Mutating routes not
listed here demand the wildcard '*': an unmapped new route fails CLOSED to
full admins instead of silently widening writer accounts.

Keys are stable strings (they sit in users.perms and db-dumps). The '*'
entry means everything, including keys added later; the bootstrap admin
holds it. Group/label/hint shape the Users screen checkboxes and ship from
GET /api/perms so the UI never hardcodes the list."""

import re
from typing import Optional

WILDCARD = "*"

# (key, label, group, hint) - ordered as shown in the Users permission grid
PERMS: list[dict] = [
    {"key": "library.write", "label": "Create & edit tabs, subtabs, assets",
     "group": "Library", "hint": "structure, names, fields, done flags, moves"},
    {"key": "library.delete", "label": "Delete tabs, subtabs, assets",
     "group": "Library", "hint": "incl. typed-name purge subtab deletes"},
    {"key": "files.write", "label": "Files: upload, approve, transform, adopt",
     "group": "Library", "hint": "incl. add-as-image and version restore"},
    {"key": "files.delete", "label": "Delete files", "group": "Library",
     "hint": "unlinks the file and its version archive"},
    {"key": "caps.write", "label": "Blueprint types, assignments, templates",
     "group": "Blueprints", "hint": "incl. XML import and payloads"},
    {"key": "caps.delete", "label": "Delete types, instances, templates",
     "group": "Blueprints", "hint": ""},
    {"key": "vocab.write", "label": "Values: mint, rename, annotate",
     "group": "Values", "hint": "variables, tags, namespace descriptions"},
    {"key": "vocab.delete", "label": "Delete value entries", "group": "Values",
     "hint": ""},
    {"key": "review.approve", "label": "Approve / mark done", "group": "Review",
     "hint": "the done and approved checkboxes; records the approving username"},
    {"key": "report.view", "label": "View the completion report", "group": "Review",
     "hint": "approval counts over time, scoped to the tabs the account can view"},
    {"key": "run.godot", "label": "Run Godot scripts", "group": "Runners",
     "hint": "arbitrary code in the container"},
    {"key": "run.python", "label": "Run Python scripts", "group": "Runners",
     "hint": "arbitrary code in the container"},
    {"key": "editor.control", "label": "Control hosted editors",
     "group": "Editors",
     "hint": "open, edit, read PNG and save through the editor relay"},
    {"key": "export.run", "label": "Run exports", "group": "Publish",
     "hint": "preview and jobs screen stay open to all"},
    {"key": "export.prune", "label": "Prune stale outputs", "group": "Publish",
     "hint": "the prune option inside an export run; deleting saved packages"},
    {"key": "settings.write", "label": "Settings & bulk un-verify",
     "group": "Admin", "hint": "greying rules, ui prefs, reset-approved"},
    {"key": "admin.rebuild", "label": "Rebuild & re-sync mirrors",
     "group": "Admin", "hint": "the disk <-> DB repair tools"},
    {"key": "admin.backup", "label": "Emit the database dump", "group": "Admin",
     "hint": "the db-dump.json export option; the dump contains the users table"},
    {"key": "users.manage", "label": "Manage users & permissions",
     "group": "Admin", "hint": "the last holder can never be locked out"},
    {"key": "codes.view", "label": "Open the Keys & codes screen", "group": "Codes",
     "hint": "key types, gifts, generated codes"},
    {"key": "codes.write", "label": "Manage key types, gifts and secrets",
     "group": "Codes", "hint": "create/edit, secret blocks, imports"},
    {"key": "codes.generate", "label": "Generate codes and secrets",
     "group": "Codes", "hint": "issue codes, make key material"},
    {"key": "codes.delete", "label": "Delete codes, gifts, secrets, key types",
     "group": "Codes", "hint": "the ledger and its key material"},
    {"key": "codes.secrets", "label": "View & export secret material",
     "group": "Codes", "hint": "the raw secrets behind every code"},
]

KEYS = {p["key"] for p in PERMS}

# Any-of alternatives where a single key cannot express the rule; the
# routers narrow further with require() once the request body is parsed.
_RUN_ANY = ("run.godot", "run.python")
_CANCEL_ANY = ("run.godot", "run.python", "export.run")

# Ordered (methods, path regex, required-perm). required None = any signed-in
# account; '*' = full admin only; tuple = any one of the listed keys.
MUTATION_RULES: list[tuple[set, re.Pattern, Optional[str] | tuple]] = [
    # POSTs that mutate nothing (previews) and the session endpoints
    ({"POST"}, re.compile(r"^/api/(login|logout)$"), None),
    ({"POST"}, re.compile(r"^/api/export/preview$"), None),
    ({"POST"}, re.compile(r"^/api/settings/greying-rules/preview$"), None),
    ({"PUT", "POST"}, re.compile(r"^/api/users/me/password$"), None),
    # per-account preferences (PLAN §65): self-service, beside the password
    ({"PATCH"}, re.compile(r"^/api/users/me/prefs$"), None),
    # user administration (the /me self-service line comes first above)
    ({"POST", "PATCH", "PUT", "DELETE"}, re.compile(r"^/api/users($|/)"), "users.manage"),
    # remote-access enrollment toggle (PLAN §37). The GET twin is in
    # required_perm
    ({"POST"}, re.compile(r"^/api/remote/enabled$"), "users.manage"),
    # admin tools
    ({"POST"}, re.compile(r"^/api/admin/(rebuild|manifests/sync-all|godot-canary)"),
     "admin.rebuild"),
    ({"POST"}, re.compile(r"^/api/bulk/reset-approved$"), "settings.write"),
    ({"POST"}, re.compile(r"^/api/export/run$"), "export.run"),
    # saved per-run package zips are export artifacts: deleting one is the
    # same "manage outputs" key as pruning
    ({"DELETE"}, re.compile(r"^/api/export/packages(/|$)"), "export.prune"),
    # runner jobs: any run key opens the route, the router demands the exact
    # runner the job actually uses
    ({"POST"}, re.compile(r"^/api/capability-values/[^/]+/run$"), _RUN_ANY),
    ({"POST"}, re.compile(r"^/api/jobs/render$"), _RUN_ANY),
    ({"POST"}, re.compile(r"^/api/jobs/[^/]+/cancel$"), _CANCEL_ANY),
    # editor relay (docs/plans/editor-mcp-plan.md): driving a connected
    # editor page. Reads (session list, PNG) stay open.
    ({"POST"}, re.compile(r"^/api/editor(/|$)"), "editor.control"),
    # Review toggles ride the same PATCH bodies as content edits. The route
    # opens for either the area writer or a reviewer; the router splits the
    # supplied fields and demands review.approve only for the flag itself
    # (PLAN §41). These entries must stay BEFORE the generic area rules.
    ({"PATCH"}, re.compile(r"^/api/assets/[^/]+$"),
     ("library.write", "review.approve")),
    ({"PATCH"}, re.compile(r"^/api/files/[^/]+$"),
     ("files.write", "review.approve")),
    ({"PATCH"}, re.compile(r"^/api/capability-values/[^/]+$"),
     ("caps.write", "review.approve")),
    # editable sources (PLAN §53) live under /api/assets but are file
    # artifacts: same keys as file writes/deletes. Must precede the generic
    # assets rules below.
    ({"PUT"}, re.compile(r"^/api/assets/[^/]+/source$"), "files.write"),
    ({"DELETE"}, re.compile(r"^/api/assets/[^/]+/source$"), "files.delete"),
    # version archives are asset-level file artifacts (PLAN §68): trash one
    # needs files.delete, restore is a files.write, and the retention override
    # is split in the router (raising the limits is a write, tightening a
    # delete). All must precede the generic assets rules.
    ({"POST"}, re.compile(r"^/api/assets/[^/]+/versions/[^/]+/restore$"), "files.write"),
    ({"DELETE"}, re.compile(r"^/api/assets/[^/]+/versions(/|$)"), "files.delete"),
    ({"PUT"}, re.compile(r"^/api/assets/[^/]+/retention$"),
     ("files.write", "files.delete")),
    # advisory edit locks (PLAN §66): a file-editing affordance
    ({"POST"}, re.compile(r"^/api/assets/[^/]+/checkout(/release)?$"), "files.write"),
    # server-side raster edits (editor-mcp plan): the same POST previews
    # (save=false, a read) or writes a new final (save=true, files.write).
    # The router splits on the body after parsing, like the review PATCHes
    # above. Must precede the generic assets write rule.
    ({"POST"}, re.compile(r"^/api/assets/[^/]+/raster$"), None),
    # codes (PLAN §61): the narrow generate rules must come before the
    # generic write rule; reads are gated in required_perm below
    ({"POST"}, re.compile(r"^/api/codes/key-types/[^/]+/issue$"), "codes.generate"),
    ({"POST"}, re.compile(r"^/api/codes/key-types/[^/]+/secrets/generate$"),
     "codes.generate"),
    ({"POST", "PATCH", "PUT"}, re.compile(r"^/api/codes(/|$)"), "codes.write"),
    ({"DELETE"}, re.compile(r"^/api/codes(/|$)"), "codes.delete"),
    # DELETEs, by area
    ({"DELETE"}, re.compile(r"^/api/(tabs|subtabs|assets)(/|$)"), "library.delete"),
    ({"DELETE"}, re.compile(r"^/api/files(/|$)"), "files.delete"),
    ({"DELETE"}, re.compile(r"^/api/(capability-types|capability-values|templates)(/|$)"),
     "caps.delete"),
    ({"DELETE"}, re.compile(r"^/api/vocab(/|$)"), "vocab.delete"),
    ({"DELETE"}, re.compile(r"^/api/floorplan(/|$)"), "library.delete"),
    # writes, by area. Rule ORDER matters: file uploads live under the
    # /api/assets/{id}/files path but belong to the files area, so the files
    # rule is listed before the generic assets rule.
    ({"POST", "PATCH", "PUT"},
     re.compile(r"^/api/files(/|$)|^/api/assets/[^/]+/files$"), "files.write"),
    ({"POST", "PATCH", "PUT"},
     re.compile(r"^/api/(tabs|subtabs|assets)(/|$)"), "library.write"),
    ({"POST", "PATCH", "PUT"},
     re.compile(r"^/api/(capability-types|capability-values|templates)(/|$)"),
     "caps.write"),
    ({"POST", "PATCH", "PUT"}, re.compile(r"^/api/vocab(/|$)"), "vocab.write"),
    ({"POST", "PATCH", "PUT"}, re.compile(r"^/api/floorplan(/|$)"), "library.write"),
    ({"POST", "PATCH", "PUT"}, re.compile(r"^/api/settings(/|$)"), "settings.write"),
]


def has(user_perms: list[str] | None, key: str) -> bool:
    """True if the permission set covers key ('*' covers everything)."""
    ps = user_perms or []
    return WILDCARD in ps or key in ps


def covers(user_perms: list[str] | None, required: Optional[str] | tuple) -> bool:
    if required is None:
        return True
    if isinstance(required, (tuple, list)):
        return any(has(user_perms, k) for k in required)
    return has(user_perms, required)


def required_perm(method: str, path: str) -> Optional[str | tuple]:
    """The permission a /api/ request needs on top of being signed in.

    Reads are free EXCEPT the account list and the remote-status view
    (username/permission enumeration and tunnel enrollment state belong to
    users.manage). Unmapped mutation routes fail
    closed to the wildcard.
    """
    if method == "GET" and path.rstrip("/") in ("/api/users",
                                                "/api/remote/status"):
        return "users.manage"
    if method == "GET" and path.rstrip("/") == "/api/reports/completion":
        return "report.view"
    # package archives can carry codes/dump material, so they follow the
    # export key instead of being an open read
    if method == "GET" and path.startswith(("/api/export/archive",
                                            "/api/export/packages")):
        return "export.run"
    # the Codes screen is gated as a whole; raw secret material is narrower
    if method == "GET" and path.startswith("/api/codes"):
        p = path.rstrip("/")
        if (re.match(r"^/api/codes/secrets/[^/]+/material$", p)
                or re.match(r"^/api/codes/key-types/[^/]+/secrets/export$", p)):
            return "codes.secrets"
        return "codes.view"
    if method in ("GET", "HEAD", "OPTIONS"):
        return None
    for methods, rx, key in MUTATION_RULES:
        if method in methods and rx.match(path):
            return key
    return WILDCARD


def validate_keys(perms: list) -> list[str]:
    """Return error strings for an incoming permission list ([] = ok)."""
    errs = []
    if not isinstance(perms, list):
        return ["perms must be a list"]
    for p in perms:
        if p != WILDCARD and p not in KEYS:
            errs.append(f"unknown permission: {p}")
    return errs

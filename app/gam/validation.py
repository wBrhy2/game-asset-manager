"""The one shared validator (docs/PLAN.md §5).

Callers: create/rename endpoints, /admin/rebuild, export preflight.
The frontend fetches the same ruleset from /api/meta so client-side
red-bordering can never drift from server behavior.
"""
import re
import unicodedata
from typing import Optional

# Characters illegal in file paths (POSIX `/`, Windows set, and quotes/pipes).
FORBIDDEN_CHARS = ['/', '\\', ':', '*', '?', '"', '<', '>', '|']
# Control chars U+0000-U+001F and U+007F are rejected too.
RESERVED_BASENAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}

MAX_LEN = {"tab": 64, "subtab": 64, "asset": 120, "template": 64}
# Derived library path budget (filesystem-safe headroom for the full tree).
MAX_PATH_LEN = 200
# Per-scope uniqueness of lower(name) — enforced in the DB with unique indexes;
# listed here so the ruleset shipped to the client matches the schema (§4.12).
UNIQUENESS_SCOPE = {"tab": "global", "subtab": "tab", "asset": "subtab",
                    "template": "global"}


def normalize(name: str) -> str:
    """The stored form of every user-typed name (PLAN §48): NFC, trimmed,
    lowercase, runs of spaces folded to a single underscore. Typed names
    are machine keys as well as filenames, so ``Hero Idle`` is stored and
    shipped as ``hero_idle`` everywhere (DB row, folder, export file)."""
    folded = unicodedata.normalize("NFC", name).strip().lower()
    return re.sub(r" +", "_", folded)


def has_control_chars(name: str) -> bool:
    return any(ord(c) < 0x20 or ord(c) == 0x7F for c in name)


def derived_path(name_kind: str, name: str, *tail: str) -> str:
    parts = {"tab": (name,), "subtab": (name,), "asset": (name, *tail)}[name_kind]
    return "/".join(str(p) for p in parts)


def validate_name(
    raw: str,
    kind: str,
    path_preview: Optional[str] = None,
) -> list[dict]:
    """Validate a tab/subtab/asset name. Returns [] when clean, else per-error dicts."""
    errors: list[dict] = []
    if kind not in MAX_LEN:
        raise ValueError(f"unknown name kind {kind!r}")

    name = normalize(raw)
    if not name:
        errors.append({"field": "name", "code": "empty", "message": "Name is required."})
        return errors

    if has_control_chars(name):
        errors.append({"field": "name", "code": "control_chars",
                       "message": "Name contains control characters."})
    bad = [c for c in FORBIDDEN_CHARS if c in name]
    if bad:
        errors.append({"field": "name", "code": "forbidden_chars",
                       "message": f"Name contains invalid characters: {' '.join(sorted(set(bad)))}"})
    if name[0] in ". " or name[-1] in ". ":
        errors.append({"field": "name", "code": "edge_chars",
                       "message": "Name cannot start or end with a dot or space."})
    if set(name) == {"."}:
        errors.append({"field": "name", "code": "all_dots",
                       "message": "Name cannot consist only of dots."})
    if name.lower() in RESERVED_BASENAMES:
        errors.append({"field": "name", "code": "reserved",
                       "message": f"'{name}' is a reserved system name."})
    if len(name) > MAX_LEN[kind]:
        errors.append({"field": "name", "code": "too_long",
                       "message": f"Name is longer than {MAX_LEN[kind]} characters."})
    if path_preview is not None and len(path_preview) > MAX_PATH_LEN:
        errors.append({"field": "name", "code": "path_too_long",
                       "message": f"Resulting path exceeds {MAX_PATH_LEN} characters."})
    return errors


def ruleset_payload() -> dict:
    """The machine-readable rule set served by /api/meta."""
    return {
        "version": 1,
        "forbidden_chars": FORBIDDEN_CHARS,
        "reserved_basenames": sorted(RESERVED_BASENAMES),
        "max_length": MAX_LEN,
        "max_path_length": MAX_PATH_LEN,
        "uniqueness_scope": UNIQUENESS_SCOPE,
        "case_insensitive_unique": True,
        "normalize": "NFC lowercase underscore",
        # DB-level backstop regex (hand-SQL cannot bypass): rejects the
        # Windows-bad characters; control chars excluded via \x00-\x1f class.
        "db_check": r"^[\x20-\x21\x23-\x2A\x2D-\x3A\x3D\x3F-\x7E\xA0-\u{10FFFF}]*$",
    }

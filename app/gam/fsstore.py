"""Filesystem side of the catalog: the library tree is derived from typed
names (docs/PLAN.md §3). Every structural mutation runs these ops inside the
DB transaction window: fs-prep, then commit; on commit failure, undo (rename
back). Deletes go to `library/.deleted/` — nothing vanishes silently.
Tab/subtab names are validator-checked (no '/', no '..'), so path joins here
are safe by construction; we assert it anyway.

Replacement uploads never destroy bytes (docs/PLAN.md §31): the retired file
stays in its folder renamed to `<name>-v<N>.<ext>`. The DB only ever points
at the versionless canonical name; versioned siblings are the work-progress
archive. `split_version` is the single parser for that scheme — the DB is the
final arbiter of ownership, so callers must first exclude tracked paths.
"""
import os
import re
import shutil
import time
from pathlib import Path

from . import config

SUBDIRS = ("finals", "originals", "refs", "previews", "sources")
TRASH = ".deleted"
INVALID = "_invalid"  # rebuild quarantine folder (docs/PLAN.md §5 offender rule)

VERSION_RE = re.compile(r"^(?P<base>.+)-v(?P<n>\d+)$")


def split_version(fname: str) -> tuple[str, int] | None:
    """(base, n) when fname's stem is `<base>-v<n>`, else None."""
    m = VERSION_RE.match(Path(fname).stem)
    return (m["base"], int(m["n"])) if m else None


def _safe_segment(name: str) -> str:
    if "/" in name or ".." in name or name.startswith("."):
        raise ValueError(f"unsafe library path segment: {name!r}")
    return name


def lib(*parts: str) -> Path:
    return config.LIBRARY_ROOT.joinpath(*(_safe_segment(p) for p in parts))


def resolve(rel: str) -> Path:
    """Resolve a stored library-relative path (may contain '/'), asserting it
    stays inside the library root."""
    root = config.LIBRARY_ROOT.resolve()
    p = (root / rel).resolve()
    if not p.is_relative_to(root):
        raise ValueError(f"path escapes library: {rel!r}")
    return p


def _lib_trusted(*parts: str) -> Path:
    """Internal, non-user path segments (.deleted/) — never user input."""
    return config.LIBRARY_ROOT.joinpath(*parts)


def tab_dir(tab_name: str) -> Path:
    return lib(tab_name)


def subtab_dir(tab_name: str, sub_name: str) -> Path:
    return lib(tab_name, sub_name)


def source_file(tab_name: str, sub_name: str, asset_name: str, ext: str) -> Path:
    """The editable source of one asset's final slot (PLAN §53): one slot,
    the editor's own extension (.piskel, .pxo or .kra)."""
    return lib(tab_name, sub_name, "sources", f"{asset_name}{ext}")


def ensure_subtab_tree(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=False)
    for sub in SUBDIRS:
        (path / sub).mkdir(parents=True, exist_ok=True)


def move_path(src: Path, dst: Path) -> None:
    """Atomic rename with parents prepared; refuses to clobber."""
    if dst.exists():
        raise FileExistsError(str(dst))
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.rename(src, dst)


def trash_dir(path: Path, label: str) -> Path | None:
    """Move a directory to library/.deleted/<label>-<timestamp>."""
    if not path.exists():
        return None
    if "/" in label or ".." in label:
        raise ValueError(f"unsafe trash label: {label!r}")
    dest_dir = _lib_trusted(TRASH)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{label}-{int(time.time())}"
    shutil.move(str(path), str(dest))
    return dest


def trash_paths(paths: list[Path], label: str) -> Path | None:
    """Move several loose files/dirs (an asset's art) into one trash folder.
    Files with equal basenames from different buckets (finals/hero.png and
    originals/hero.png, or a slot and its -vN archives) keep both copies:
    the parent folder name prefixes the second collision."""
    existing = [p for p in paths if p.exists()]
    if not existing:
        return None
    dest = _lib_trusted(TRASH) / f"asset-{label}-{int(time.time())}"
    dest.mkdir(parents=True, exist_ok=True)
    for p in existing:
        target = dest / p.name
        if target.exists():
            target = dest / f"{p.parent.name}-{p.name}"
        if target.exists():
            target = target.with_name(f"{target.name}.{int(time.time())}")
        shutil.move(str(p), str(target))
    return dest


def asset_paths(tab_name: str, sub_name: str, asset_name: str,
                other_tracked=frozenset()) -> list[Path]:
    """All library paths an asset owns (any extension), plus its -vN
    replacement archives (§31). Paths referenced by OTHER file rows
    (`other_tracked` rel set) are excluded: the DB is the attribution
    arbiter when an asset name itself looks versioned."""
    base = subtab_dir(tab_name, sub_name)
    found: list[Path] = []
    for bucket in ("finals", "originals", "sources"):
        d = base / bucket
        if d.is_dir():
            found.extend(d.glob(f"{asset_name}.*"))
            root = config.LIBRARY_ROOT
            for p in sorted(d.iterdir()):
                if not p.is_file():
                    continue
                sv = split_version(p.name)
                if sv and sv[0] == asset_name and str(p.relative_to(root)) not in other_tracked:
                    found.append(p)
    refs = base / "refs" / asset_name
    if refs.is_dir():
        found.append(refs)
    return found


def relocate(old_dir_prefix: Path, new_dir_prefix: Path, mapping: list[tuple[Path, Path]]) -> list[tuple[Path, Path]]:
    """Move derived paths; returns the moves actually done (for undo)."""
    done = []
    for src, dst in mapping:
        if src.exists():
            if dst.exists():
                raise FileExistsError(f"target exists: {dst}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.rename(src, dst)
            done.append((src, dst))
    return done

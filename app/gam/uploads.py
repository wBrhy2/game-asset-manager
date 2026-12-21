"""Upload engine: the two-copy rule (docs/PLAN.md §4.4) and the
non-destructive replacement rule (docs/PLAN.md §31).

Order of writes is contractual: decode-test → version-archive whatever the
slot currently holds (rename to `<name>-vN.*`, fail aborts everything) →
write processed WORKING copy (atomic replace) → insert/update the files row.
The working copy is normalized to PNG; the original keeps the uploaded
format/bytes forever. The DB always references the versionless canonical
paths; the vN siblings on disk are the work-progress archive.
"""
import hashlib
import io
import os
import re
import unicodedata
from pathlib import Path

from PIL import Image, ImageOps

from . import config, fsstore, sources

# input content types accepted (working copy is always .png)
ACCEPTED = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp",
            "image/gif": ".gif", "image/x-icon": ".ico", "image/bmp": ".bmp"}
TRANSPOSES = {
    "rot90": Image.ROTATE_90, "rot270": Image.ROTATE_270, "rot180": Image.ROTATE_180,
    "mirrorH": Image.FLIP_LEFT_RIGHT, "mirrorV": Image.FLIP_TOP_BOTTOM,
}


class UploadError(Exception):
    def __init__(self, code: str, message: str):
        self.code, self.message = code, message
        super().__init__(message)


def _stem(filename: str) -> str:
    """Sanitized, NFC-normalized basename of the uploaded file (no extension)."""
    base = Path(filename).name.rsplit(".", 1)[0]
    base = unicodedata.normalize("NFC", base)
    base = re.sub(r"[^0-9A-Za-z _.-]", "", base).strip(" .")[:40]
    return base or "ref"


def orig_ext_for(filename: str, content_type: str) -> str:
    guess = Path(filename).suffix.lower()
    if guess in ACCEPTED.values():
        return guess
    if content_type in ACCEPTED:
        return ACCEPTED[content_type]
    raise UploadError("unsupported_type", f"unsupported image type: {content_type or guess or 'unknown'}")


def _process(img: Image.Image, policy: dict) -> bytes:
    """Apply the subtab processing policy and serialize the working PNG."""
    if policy.get("quantize"):
        rgba = img.convert("RGBA").quantize(colors=int(policy.get("colors", 32)),
                                            dither=Image.Dither.NONE if not policy.get("dither") else Image.Dither.FLOYDSTEINBERG)
        img = rgba
        buf = io.BytesIO()
        img.save(buf, "PNG", optimize=True)
        return buf.getvalue()
    conv = img if img.mode in ("RGB", "RGBA", "L", "P") else img.convert("RGBA")
    buf = io.BytesIO()
    conv.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def next_version_n(tab: str, sub: str, name: str) -> int:
    """One past the highest archive number the slot has ever used (PLAN §68).

    Deliberately NOT 'lowest free number': deleting v2 out of v1-v3 must not
    let the next save reuse v2 (the trail only grows, labels never shift).
    Reusing the LAST number after deleting the newest is accepted - nothing
    on disk remembers it, and the deleted files sit in .deleted/."""
    d = fsstore.subtab_dir(tab, sub)
    highest = 0
    for bucket in ("finals", "originals", "sources"):
        folder = d / bucket
        if not folder.is_dir():
            continue
        for p in folder.iterdir():
            sv = fsstore.split_version(p.name)
            if sv and sv[0] == name:
                highest = max(highest, sv[1])
    return highest + 1


def _archive(paths: list[Path], tab: str, sub: str, name: str) -> list[tuple[str, str]]:
    """Rename every path to `<name>-vN<ext>` in place under one shared N.
    The N is max+1, bumped while a destination exists (a tracked sibling
    asset named `<name>-v1` owns that name). Returns the (old, new) rel pair
    for undo."""
    if not paths:
        return []
    n = next_version_n(tab, sub, name)
    while any((p.parent / f"{name}-v{n}{p.suffix}").exists() for p in paths):
        n += 1
    done: list[tuple[str, str]] = []
    root = config.LIBRARY_ROOT
    for p in paths:
        dst = p.parent / f"{name}-v{n}{p.suffix}"
        os.rename(p, dst)
        done.append((str(p.relative_to(root)), str(dst.relative_to(root))))
    return done


def archive_current(tab: str, sub: str, name: str,
                    retire=()) -> list[tuple[str, str]]:
    """Version-archive everything the final slot currently holds (PLAN §31):
    finals/<name>.png plus originals/<name>.* plus any extra `retire` rel
    paths (the editable source, legacy `-replaced-` originals). One shared N
    for the whole set. Returns the moves for undo; a no-op when empty."""
    d = fsstore.subtab_dir(tab, sub)
    finals, origs = d / "finals", d / "originals"
    current: list[Path] = []
    wc = finals / f"{name}.png"
    if wc.is_file():
        current.append(wc)
    if origs.is_dir():
        current.extend(sorted(origs.glob(f"{name}.*")))
    for rel in retire:
        if not rel:
            continue
        p = fsstore.resolve(rel)
        if p.is_file() and p not in current:
            current.append(p)
    return _archive(current, tab, sub, name)


def archive_source(tab: str, sub: str, name: str,
                   source_rel: str) -> list[tuple[str, str]]:
    """Version-archive just the editable source (PLAN §68): a source save
    replaces a source, nothing else. Returns the moves for undo."""
    p = fsstore.resolve(source_rel)
    return _archive([p] if p.is_file() else [], tab, sub, name)


def undo_replacement(moved: list[tuple[str, str]], canonical: list[str]) -> None:
    """Best-effort rewind of a replacement whose DB write failed: the new
    canonical bytes go to .deleted/ (never overwritten away), the archives
    rename back (same fs-undo spirit as asset renames)."""
    for rel in canonical:
        p = fsstore.resolve(rel)
        if p.is_file():
            fsstore.trash_paths([p], "replaced-abort")
    for old_rel, new_rel in reversed(moved):
        src, dst = fsstore.resolve(new_rel), fsstore.resolve(old_rel)
        if src.is_file() and not dst.exists():
            try:
                os.rename(src, dst)
            except OSError:
                pass  # rebuild remains the recovery path


def save_upload(asset_ctx: dict, role: str, data: bytes, filename: str,
                content_type: str, policy: dict, retire=(),
                work_png: bytes | None = None,
                orig_ext: str | None = None) -> dict:
    """Write originals+working copies for one upload. Returns row field dict
    (plus `archived` moves for final-slot undo).

    asset_ctx: tab, subtab, name (validated names). role: reference|final.
    retire: extra rel paths the final slot currently references (legacy
    original names) that must be version-archived with the slot (§31).
    work_png/orig_ext: an already-flattened working copy for a document
    upload (the original is stored untouched with orig_ext), skipping the
    image decode of `data`.
    """
    tab, sub, name = asset_ctx["tab"], asset_ctx["subtab"], asset_ctx["name"]
    base = f"{tab}/{sub}"

    # 1. decode test - corrupt input must not touch the filesystem
    if work_png is None:
        try:
            img = Image.open(io.BytesIO(data))
            img = ImageOps.exif_transpose(img)
            img.load()
        except Exception:
            raise UploadError("corrupt_image", "file is not a decodable image")
        oext = orig_ext_for(filename, content_type)
    else:
        try:
            img = Image.open(io.BytesIO(work_png))
            img.load()
        except Exception:
            raise UploadError("corrupt_document",
                              "the document could not be flattened to an image")
        oext = orig_ext or Path(filename).suffix.lower() or ".bin"
    ordinal = 1 if role == "final" else None
    archived: list[tuple[str, str]] = []

    if role == "final":
        work_rel = f"{base}/finals/{name}.png"
        orig_rel = f"{base}/originals/{name}{oext}"
        # 2. retire the slot's current pair FIRST (rename, fail-abort, §31)
        archived = archive_current(tab, sub, name, retire)
        _atomic_write(fsstore.resolve(orig_rel), data)
    else:
        stem = _stem(filename)
        refs_dir_rel = f"{base}/refs/{name}"
        ordinal = asset_ctx["next_ordinal"]
        work_rel = f"{refs_dir_rel}/{ordinal:02d}-{stem}.png"
        orig_rel = None  # refs keep only the processed copy; originals rule is for finals

    # 3. processed working copy
    processed = _process(img, policy)
    _atomic_write(fsstore.resolve(work_rel), processed)

    stats = image_stats(processed)
    return {"role": role, "ordinal": ordinal, "path": work_rel,
            "original_path": orig_rel, "ext": "png", "archived": archived,
            **stats}


def image_stats(data: bytes) -> dict:
    with Image.open(io.BytesIO(data)) as img:
        w, h = img.size
    return {"width": w, "height": h, "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}


def transform(file_rel_path: str, op: str, policy: dict) -> dict:
    """Bake a rotate/mirror into the working copy; returns fresh stats."""
    if op not in TRANSPOSES:
        raise UploadError("bad_op", f"op must be one of {sorted(TRANSPOSES)}")
    path = fsstore.resolve(file_rel_path)
    if not path.is_file():
        raise UploadError("missing", "file row points at a missing path")
    with Image.open(path) as img:
        out = img.transpose(TRANSPOSES[op])
    data = _process(out.convert("RGB") if out.mode == "P" else out, policy)
    _atomic_write(path, data)
    return image_stats(data)


def reset_from_original(file_row: dict, policy: dict) -> dict:
    """Rebuild the working copy from the untouched archive (a document is
    flattened first, like any other path)."""
    if not file_row.get("original_path"):
        raise UploadError("no_original", "this file has no archived original")
    raw = fsstore.resolve(file_row["original_path"]).read_bytes()
    kind = sources.kind_from_path(file_row["original_path"])
    if kind is not None:
        try:
            raw, _meta = sources.to_png(kind, raw)
        except sources.ConvertError as exc:
            raise UploadError("corrupt_document", str(exc))
    with Image.open(io.BytesIO(raw)) as img:
        img = ImageOps.exif_transpose(img)
        data = _process(img, policy)
    _atomic_write(fsstore.resolve(file_row["path"]), data)
    return image_stats(data)


def slot_versions(tab: str, sub: str, name: str,
                  exclude=frozenset()) -> list[dict]:
    """The final slot's version archives on disk (PLAN §31): finals/,
    originals/ and sources/ files named `<name>-vN.*`, grouped by N, newest
    last. `exclude` carries rel paths tracked by OTHER rows/assets (an asset
    genuinely named `<x>-v1` owns its own files) - the DB is the attribution
    arbiter. Not a DB read."""
    d = fsstore.subtab_dir(tab, sub)
    root = config.LIBRARY_ROOT
    found: dict[int, dict] = {}
    for bucket, key in (("finals", "path"), ("originals", "original_path"),
                        ("sources", "source_path")):
        folder = d / bucket
        if not folder.is_dir():
            continue
        for p in sorted(folder.iterdir()):
            if not p.is_file() or p.name.endswith(".tmp"):
                continue
            sv = fsstore.split_version(p.name)
            if not sv or sv[0] != name:
                continue
            rel = str(p.relative_to(root))
            if rel in exclude:
                continue
            e = found.setdefault(sv[1], {"n": sv[1], "label": f"v{sv[1]}",
                                         "path": None, "original_path": None,
                                         "source_path": None,
                                         "bytes": None, "mtime": None})
            e[key] = rel
            stat = p.stat()
            if e["bytes"] is None or key == "path":
                e["bytes"], e["mtime"] = stat.st_size, int(stat.st_mtime)
    out = []
    for n in sorted(found):
        e = found[n]
        view = e["path"] or e["original_path"]
        e["has_final"] = view is not None
        if view is None:
            # a source-only archive is still a version (PLAN §68): the source
            # is the asset's content, flattened to PNG when a preview is asked
            if not e["source_path"]:
                continue
            s = fsstore.resolve(e["source_path"]).stat()
            e["bytes"], e["mtime"] = s.st_size, int(s.st_mtime)
            out.append(e)
            continue
        if e["path"] is None:  # only an original survived: report its size
            s = fsstore.resolve(view).stat()
            e["bytes"], e["mtime"] = s.st_size, int(s.st_mtime)
        out.append(e)
    return out


def versions_for_asset(cur, asset_id: str) -> tuple[dict | None, list[dict]]:
    """One asset's version trail: its slot context plus the -vN entries.
    Unlike the final-file view this needs no game art to exist, and paths
    tracked by OTHER assets are excluded (a sibling asset genuinely named
    `<x>-v1` owns its own files; the DB is the attribution arbiter)."""
    cur.execute(
        """SELECT a.name, s.name, t.name, a.source_path
           FROM assets a JOIN subtabs s ON s.id = a.subtab_id
           JOIN tabs t ON t.id = s.tab_id WHERE a.id = %s""", (asset_id,))
    row = cur.fetchone()
    if not row:
        return None, []
    name, sub, tab, source = row
    cur.execute("SELECT path, original_path FROM files WHERE asset_id <> %s",
                (asset_id,))
    exclude = {x for r in cur.fetchall() for x in r if x}
    cur.execute("""SELECT source_path FROM assets
                   WHERE id <> %s AND source_path IS NOT NULL""", (asset_id,))
    exclude |= {r[0] for r in cur.fetchall()}
    return ({"name": name, "subtab": sub, "tab": tab,
             "source_path": source},
            slot_versions(tab, sub, name, exclude=exclude))


def restore_version(tab: str, sub: str, name: str, entry: dict,
                    current_source: str | None = None) -> dict:
    """Make archived version N the current content (PLAN §31): the current
    pair (and the current editable source, if any) is first version-archived
    like any replacement, then the archive's bytes are COPIED to the
    canonical paths - every version, restored one included, stays on disk.
    The version's own source document, when present, comes back as the
    canonical source (nothing is erased: the pre-restore source is in the
    new archive). A source-only version restores just the source (PLAN
    §68): the current game art is not part of that state and is left alone."""
    work_src, orig_src = entry["path"], entry["original_path"]
    if work_src is None and orig_src is None:
        return _restore_source_only(tab, sub, name, entry.get("source_path"),
                                    current_source)
    if work_src and not fsstore.resolve(work_src).is_file():
        work_src = None  # manual deletion of the archive: fall back to the original
    if orig_src and not fsstore.resolve(orig_src).is_file():
        orig_src = None
    if work_src is None and orig_src is None:
        raise UploadError("missing", "the archived version bytes are gone from disk")
    data = fsstore.resolve(work_src or orig_src).read_bytes()
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
    except Exception:
        raise UploadError("corrupt_image", "the archived version is not decodable")
    if work_src is None:  # original-only archive: materialise a PNG working copy
        buf = io.BytesIO()
        with Image.open(io.BytesIO(data)) as img:
            img.save(buf, "PNG")
        work_bytes = buf.getvalue()
        orig_bytes = data
        oext = Path(fsstore.resolve(orig_src)).suffix.lower() or ".png"
    else:
        work_bytes = data
        if orig_src:
            orig_bytes = fsstore.resolve(orig_src).read_bytes()
            oext = Path(fsstore.resolve(orig_src)).suffix.lower() or ".png"
        else:
            orig_bytes, oext = data, ".png"
    moved = archive_current(tab, sub, name,
                            retire=(current_source,) if current_source else ())
    work_rel = f"{tab}/{sub}/finals/{name}.png"
    orig_rel = f"{tab}/{sub}/originals/{name}{oext}"
    _atomic_write(fsstore.resolve(orig_rel), orig_bytes)
    _atomic_write(fsstore.resolve(work_rel), work_bytes)
    # the version's paired source returns as canonical; the pre-restore one
    # rides the archive, so the user can restore back ("fork, never erase")
    src_rel = None
    src_arch = entry.get("source_path")
    if src_arch and fsstore.resolve(src_arch).is_file():
        src_rel = f"{tab}/{sub}/sources/{name}{Path(src_arch).suffix}"
        _atomic_write(fsstore.resolve(src_rel), fsstore.resolve(src_arch).read_bytes())
    return {"role": "final", "ordinal": 1, "path": work_rel,
            "original_path": orig_rel, "ext": "png", "archived": moved,
            "source_path": src_rel, **image_stats(work_bytes)}


def _restore_source_only(tab: str, sub: str, name: str,
                         src_arch: str | None,
                         current_source: str | None) -> dict:
    """Restore a source-only version (PLAN §68): the pre-restore source is
    archived first, then the archived document becomes canonical under its
    own extension. The game art is not touched."""
    if not src_arch or not fsstore.resolve(src_arch).is_file():
        raise UploadError("missing", "the archived source is gone from disk")
    moved = archive_source(tab, sub, name, current_source) if current_source else []
    src_rel = f"{tab}/{sub}/sources/{name}{Path(src_arch).suffix}"
    _atomic_write(fsstore.resolve(src_rel), fsstore.resolve(src_arch).read_bytes())
    return {"role": None, "archived": moved, "source_path": src_rel}

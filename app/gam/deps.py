"""Shared service-layer helpers for the catalog routers."""
from fastapi import HTTPException

from . import config, db, fsstore, validation


class Conflict(HTTPException):
    def __init__(self, message: str):
        super().__init__(status_code=409, detail=message)


class Invalid(HTTPException):
    def __init__(self, errors: list[dict]):
        super().__init__(status_code=422, detail={"validation": errors})


def checked_name(raw: str, kind: str, path_preview: str | None = None) -> str:
    """Normalize or raise 422 with the shared validator's per-field errors."""
    errors = validation.validate_name(raw, kind, path_preview=path_preview)
    if errors:
        raise Invalid(errors)
    return validation.normalize(raw)


def xact_lock(conn, key: str) -> None:
    """Serialize filesystem+DB mutations that share a path namespace."""
    with conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (key,))


def next_sort(cur, table: str, where: str, params: tuple) -> int:
    cur.execute(f"SELECT COALESCE(MAX(sort_order), 0) + 1000 FROM {table} WHERE {where}", params)
    return int(cur.fetchone()[0])


def repath_prefix(conn, old_prefix: str, new_prefix: str) -> int:
    """Rewrite stored library paths when a prefix of their location changes
    (tab/subtab rename). Per-row updates avoid LIKE's _/% wildcard traps
    (names legitimately contain underscores)."""
    old_p, new_p = old_prefix + "/", new_prefix + "/"
    n = 0
    with conn.cursor() as cur:
        cur.execute("SELECT id, path, original_path FROM files")
        rows = cur.fetchall()
        for fid, path, orig in rows:
            new_path = new_p + path[len(old_p):] if path.startswith(old_p) else path
            new_orig = orig
            if orig and orig.startswith(old_p):
                new_orig = new_p + orig[len(old_p):]
            if new_path != path or new_orig != orig:
                cur.execute("UPDATE files SET path = %s, original_path = %s WHERE id = %s",
                            (new_path, new_orig, fid))
                n += 1
        # the editable source path lives on assets, not in files (PLAN §53)
        cur.execute("SELECT id, source_path FROM assets WHERE source_path IS NOT NULL")
        for aid, sp in cur.fetchall():
            if sp.startswith(old_p):
                cur.execute("UPDATE assets SET source_path = %s WHERE id = %s",
                            (new_p + sp[len(old_p):], aid))
                n += 1
    return n


def _new_rel(rel: str, tab: str, sub_old: str, sub_new: str, name_old: str, name_new: str) -> str:
    """Rewrite one library-relative path for a (subtab, name) change."""
    rest = rel[len(f"{tab}/{sub_old}/"):]
    bucket, tail = rest.split("/", 1)
    if bucket in ("finals", "originals", "refs", "sources") and tail.startswith(name_old):
        tail = name_new + tail[len(name_old):]
    return f"{tab}/{sub_new}/{bucket}/{tail}"


def move_asset_files(conn, cur, asset_id: str, tab: str, sub_old: str, sub_new: str,
                     name_old: str, name_new: str) -> list[tuple]:
    """Physically move an asset's files; returns {"updates": [(fid,path,orig)...],
    "moves": [(src,dst)...]} so the caller can undo moves if the tx fails."""
    cur.execute("SELECT id, path, original_path FROM files WHERE asset_id = %s", (asset_id,))
    slot_rows = cur.fetchall()
    cur.execute("SELECT path, original_path FROM files WHERE asset_id <> %s", (asset_id,))
    other_tracked = {x for r in cur.fetchall() for x in r if x}
    done: list[tuple] = []
    updates: list[tuple] = []
    try:
        for fid, path, orig in slot_rows:
            new_path = _new_rel(path, tab, sub_old, sub_new, name_old, name_new)
            src, dst = fsstore.resolve(path), fsstore.resolve(new_path)
            if src.exists():
                moved = fsstore.relocate(src.parent, dst.parent, [(src, dst)])
                done.extend(moved)
            new_orig = None
            if orig:
                new_orig = _new_rel(orig, tab, sub_old, sub_new, name_old, name_new)
                s2, d2 = fsstore.resolve(orig), fsstore.resolve(new_orig)
                if s2.exists():
                    done.extend(fsstore.relocate(s2.parent, d2.parent, [(s2, d2)]))
            updates.append((fid, new_path, new_orig))
        # version archives ride along with the slot (§31): <name_old>-vN.* →
        # <name_new>-vN.*, except paths another row tracks (real-asset names)
        old_base = fsstore.subtab_dir(tab, sub_old)
        new_base = fsstore.subtab_dir(tab, sub_new)
        for bucket in ("finals", "originals", "sources"):
            d = old_base / bucket
            if not d.is_dir():
                continue
            for p in sorted(d.iterdir()):
                if not p.is_file():
                    continue
                sv = fsstore.split_version(p.name)
                if not sv or sv[0] != name_old:
                    continue
                if str(p.relative_to(config.LIBRARY_ROOT)) in other_tracked:
                    continue
                dst = new_base / bucket / f"{name_new}-v{sv[1]}{p.suffix}"
                done.extend(fsstore.relocate(p.parent, dst.parent, [(p, dst)]))
        # clean up the emptied refs folder for the old identity
        old_refs = fsstore.subtab_dir(tab, sub_old) / "refs" / name_old
        if (name_old != name_new or sub_old != sub_new) and old_refs.is_dir():
            try:
                old_refs.rmdir()          # only succeeds when empty
            except OSError:
                pass
        # editable source (PLAN §53): not a files row, its own column
        source_new = None
        cur.execute("SELECT source_path FROM assets WHERE id = %s", (asset_id,))
        srow = cur.fetchone()
        if srow and srow[0]:
            old_s = srow[0]
            new_s = _new_rel(old_s, tab, sub_old, sub_new, name_old, name_new)
            if new_s != old_s:
                src, dst = fsstore.resolve(old_s), fsstore.resolve(new_s)
                if src.exists():
                    done.extend(fsstore.relocate(src.parent, dst.parent, [(src, dst)]))
            source_new = new_s
    except FileExistsError as exc:
        undo_moves(done)
        raise Conflict(f"file move blocked: {exc}")
    return {"updates": updates, "moves": done, "source": source_new}


def undo_moves(moves: list[tuple]) -> None:
    for s, d in reversed(moves):
        try:
            fsstore.relocate(d.parent, s.parent, [(d, s)])
        except OSError:
            pass  # logged best-effort undo; rebuild remains the recovery path

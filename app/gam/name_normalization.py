"""One-time typed-name normalization sweep (docs/PLAN.md §48).

Typed names (tabs, subtabs, assets) are stored lowercase_underscore from
now on (validation.normalize). Rows created before that rule - or adopted
by a rebuild from a pre-rule library - can still carry spaces and mixed
case. This sweep runs at startup after migrations: it computes the new
name for every row (deterministic de-duplication inside each uniqueness
scope), moves the derived library folders/files to match (two-phase
renames, asset files first, then subtab dirs, then tab dirs), rewrites
the DB rows and file paths in one transaction, and re-syncs the subtab
manifests.

Idempotent by construction: normalized names map to themselves, missing
source files are treated as already moved, and a failure mid-sweep rolls
the filesystem renames back best-effort and logs - the next boot retries
with the DB still holding the old names. User data written through the
API can never reintroduce un-normalized names (checked_name normalizes),
so after the first successful sweep this is a read-only no-op.
"""
import logging
import os
import uuid

from . import config, db, fsstore, validation

log = logging.getLogger("gam.name_normalization")

TEMP_TAG = ".gamnorm-"


# ---------------------------------------------------------------- pure math
def compute_mapping(rows: list[dict]) -> dict[str, str]:
    """{id: new_name} for one uniqueness scope.

    Rows carry id/name/created_at. Order is (created_at, id) so the
    outcome is deterministic; the first row to claim a folded name keeps
    it, later collisions get ``_2``, ``_3``... suffixes.
    """
    ordered = sorted(rows, key=lambda r: (str(r.get("created_at") or ""), str(r["id"])))
    taken: set[str] = set()
    out: dict[str, str] = {}
    for r in ordered:
        base = validation.normalize(r["name"]) or "unnamed"
        cand, n = base, 2
        while cand.lower() in taken:
            cand = f"{base}_{n}"
            n += 1
        taken.add(cand.lower())
        out[str(r["id"])] = cand
    return out


def _stem_swap(filename: str, old: str, new: str) -> str:
    """Canonical or ``-vN`` version-archive filename under a new stem."""
    sv = fsstore.split_version(filename)
    if sv and sv[0] == old:
        suffix = os.path.splitext(filename)[1]
        return f"{new}-v{sv[1]}{suffix}"
    stem, ext = os.path.splitext(filename)
    return f"{new}{ext}" if stem == old else filename


def remap_path(path, old_tab, new_tab, old_sub, new_sub, old_asset, new_asset) -> str:
    """A stored library-relative path under the owner's new names."""
    if not path:
        return path
    parts = path.split("/")
    if len(parts) >= 1 and parts[0] == old_tab:
        parts[0] = new_tab
    if len(parts) >= 2 and parts[1] == old_sub:
        parts[1] = new_sub
    if len(parts) >= 4 and old_asset != new_asset:
        bucket, tail = parts[2], parts[3:]
        if bucket in ("finals", "originals", "previews", "sources"):
            parts[3] = _stem_swap(tail[0], old_asset, new_asset)
        elif bucket == "refs" and tail and tail[0] == old_asset:
            parts[3] = new_asset
    return "/".join(parts)


# -------------------------------------------------------------- filesystem
def _two_phase(moves: list[tuple]) -> None:
    """Rename via unique temp names so targets that are themselves
    sources (case/space variants) cannot collide mid-flight."""
    staged: list[tuple] = []
    try:
        for src, dst in moves:
            if not src.exists():
                continue  # already moved (retry after a crash): idempotent
            tmp = src.with_name(src.name + TEMP_TAG + uuid.uuid4().hex[:8])
            if tmp.exists():
                raise FileExistsError(str(tmp))
            os.rename(src, tmp)
            staged.append((src, tmp, dst))
        for src, tmp, dst in staged:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                raise FileExistsError(str(dst))
            os.rename(tmp, dst)
    except Exception:
        for src, tmp, _dst in reversed(staged):
            try:
                if tmp.exists() and not src.exists():
                    os.rename(tmp, src)
            except OSError:
                pass
        raise


def _asset_moves(old_tab, old_sub, old_name, new_name) -> list[tuple]:
    base = fsstore.subtab_dir(old_tab, old_sub)
    moves: list[tuple] = []
    if not base.is_dir():
        return moves
    for bucket in ("finals", "originals", "previews", "sources"):
        d = base / bucket
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir()):
            if p.is_file():
                renamed = _stem_swap(p.name, old_name, new_name)
                if renamed != p.name:
                    moves.append((p, d / renamed))
    refs_old = base / "refs" / old_name
    if refs_old.is_dir():
        moves.append((refs_old, base / "refs" / new_name))
    return moves


# ------------------------------------------------------------------- sweep
def _load_rows(cur) -> tuple[dict, dict, dict, dict]:
    """(tabs, subtabs, assets, templates) as {id: row} with old names."""
    cur.execute("SELECT id::text, name, created_at::text FROM tabs")
    tabs = {r[0]: {"id": r[0], "name": r[1], "created_at": r[2]} for r in cur.fetchall()}
    cur.execute("SELECT id::text, tab_id::text, name, created_at::text FROM subtabs")
    subs = {r[0]: {"id": r[0], "tab_id": r[1], "name": r[2],
                   "created_at": r[3]} for r in cur.fetchall()}
    cur.execute("""SELECT a.id::text, a.subtab_id::text, a.name, a.created_at::text
                   FROM assets a""")
    assets = {r[0]: {"id": r[0], "subtab_id": r[1], "name": r[2],
                     "created_at": r[3]} for r in cur.fetchall()}
    cur.execute("SELECT id::text, name, created_at::text FROM subtab_templates")
    templates = {r[0]: {"id": r[0], "name": r[1], "created_at": r[2]}
                 for r in cur.fetchall()}
    return tabs, subs, assets, templates


def apply() -> dict:
    """Normalize every typed name + its on-disk shadow. Returns counts
    {"tabs", "subtabs", "assets", "templates", "files"} of changed rows.
    Best-effort caller wraps this in try/except (boot must not die)."""
    report = {"tabs": 0, "subtabs": 0, "assets": 0, "templates": 0, "files": 0}
    with db.get_conn() as conn, conn.cursor() as cur:
        tabs, subs, assets, templates = _load_rows(cur)
        files = []
        cur.execute("SELECT id::text, asset_id::text, path, original_path FROM files")
        files = cur.fetchall()
        cur.execute("SELECT id::text, source_path FROM assets WHERE source_path IS NOT NULL")
        sources = cur.fetchall()

    tab_map = compute_mapping(list(tabs.values()))
    template_map = compute_mapping(list(templates.values()))
    sub_map: dict[str, str] = {}
    for tab_id in tabs:
        group = [s for s in subs.values() if s["tab_id"] == tab_id]
        sub_map.update(compute_mapping(group))
    asset_map: dict[str, str] = {}
    for sub_id in subs:
        group = [a for a in assets.values() if a["subtab_id"] == sub_id]
        asset_map.update(compute_mapping(group))

    def changed(mapping, rows) -> dict:
        return {i: n for i, n in mapping.items() if rows[i]["name"] != n}

    tab_ch, sub_ch, asset_ch = changed(tab_map, tabs), changed(sub_map, subs), changed(asset_map, assets)
    tpl_ch = changed(template_map, templates)
    if not (tab_ch or sub_ch or asset_ch or tpl_ch):
        return report

    # filesystem first (old dirs), leaf-up: assets, then subtabs, then tabs
    moves: list[tuple] = []
    for aid, new in asset_ch.items():
        a = assets[aid]
        moves += _asset_moves(tabs[subs[a["subtab_id"]]["tab_id"]]["name"],
                              subs[a["subtab_id"]]["name"], a["name"], new)
    _two_phase(moves)
    moves = []
    for sid, new in sub_ch.items():
        s = subs[sid]
        old_tab = tabs[s["tab_id"]]["name"]
        moves.append((fsstore.subtab_dir(old_tab, s["name"]),
                      fsstore.lib(old_tab, new)))
    _two_phase(moves)
    moves = [(fsstore.lib(tabs[t]["name"]), fsstore.lib(new))
             for t, new in tab_ch.items()]
    _two_phase(moves)

    # DB: placeholder pass first so unique indexes never see a transient
    # collision, then finals + file paths, one transaction.
    def placeholders(rows_ch):
        return {i: f"gamnorm{i.replace('-', '')}" for i in rows_ch}

    with db.get_conn() as conn, conn.cursor() as cur:
        for table, ch in (("tabs", tab_ch), ("subtabs", sub_ch),
                          ("assets", asset_ch), ("subtab_templates", tpl_ch)):
            for rid, tmp in placeholders(ch).items():
                cur.execute(f"UPDATE {table} SET name = %s WHERE id = %s", (tmp, rid))
        for table, ch in (("tabs", tab_ch), ("subtabs", sub_ch),
                          ("assets", asset_ch), ("subtab_templates", tpl_ch)):
            for rid, final in ch.items():
                cur.execute(f"UPDATE {table} SET name = %s WHERE id = %s", (final, rid))

        def names_for(asset_id):
            a = assets[asset_id]
            s = subs[a["subtab_id"]]
            t = tabs[s["tab_id"]]
            return (t["name"], tab_map[t["id"]], s["name"], sub_map[s["id"]],
                    a["name"], asset_map[a["id"]])

        for fid, aid, path, orig in files:
            if aid not in assets:
                continue
            args = names_for(aid)
            new_path = remap_path(path, *args)
            new_orig = remap_path(orig, *args) if orig else None
            if new_path != path or new_orig != orig:
                cur.execute("UPDATE files SET path = %s, original_path = %s "
                            "WHERE id = %s", (new_path, new_orig, fid))
                report["files"] += 1
        for aid, spath in sources:
            if aid not in assets:
                continue
            new_sp = remap_path(spath, *names_for(aid))
            if new_sp != spath:
                cur.execute("UPDATE assets SET source_path = %s WHERE id = %s",
                            (new_sp, aid))

    report.update(tabs=len(tab_ch), subtabs=len(sub_ch),
                  assets=len(asset_ch), templates=len(tpl_ch))
    from . import manifests
    manifests.sync_all()
    log.info("typed-name normalization: %s", report)
    return report

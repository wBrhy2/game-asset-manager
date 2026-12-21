"""Library integrity audit — the two-way, read-only DB <-> disk scan that
export preflight does NOT do (preflight only reads the DB, docs/PLAN.md §5).

Direction 1 (DB -> disk): every files.path / files.original_path must exist,
sit at the location derived from the tab/subtab/asset names (§3 "names are
paths"), and match the recorded size; with deep=True, the recorded sha256.
Direction 2 (disk -> DB): every file under library/<tab>/<subtab>/ must be
referenced by a row — with one deliberate exception: a `<name>-vN.*` sibling
of a tracked canonical file is a replacement archive (PLAN §31), listed in
the result's `archives` but never an issue.

This is the audit half of the future /admin/rebuild (M6): same findings, but
it never writes — repair stays rebuild's job (quarantine to _invalid/).
"""
import hashlib
import json
import time
from pathlib import PurePosixPath

from . import config, db, floorplans, fsstore, manifests, refs


def _sha_file(path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _expected_dir(row: dict, col: str) -> str:
    """The library directory + name prefix a row's role derives to (§3)."""
    base = f"{row['tab']}/{row['subtab']}/"
    if col == "original_path":
        return base + "originals/"
    if row["role"] == "final":
        return base + "finals/"
    if row["role"] == "reference":
        return f"{base}refs/{row['asset']}/"
    return base + "previews/"


def _check_row(row: dict, referenced: set, issues: list, deep: bool) -> None:
    for col, missing_code in (("path", "dead_link"), ("original_path", "dead_original")):
        rel = row[col]
        if not rel:
            continue
        referenced.add(rel)
        try:
            p = fsstore.resolve(rel)
        except ValueError:
            issues.append({"code": "path_unsafe", "at": rel, "file_id": row["id"],
                           "detail": f"{col} escapes the library root"})
            continue
        if not p.is_file():
            issues.append({"code": missing_code, "at": rel, "file_id": row["id"],
                           "detail": f"files row for {row['tab']}/{row['subtab']}/"
                                     f"{row['asset']} points at a missing path"})
            continue
        expected = _expected_dir(row, col)
        name = rel.rpartition("/")[2]
        if col == "original_path":
            name_ok = name.startswith(row["asset"])
        elif row["role"] == "final":
            name_ok = name == f"{row['asset']}.png"
        elif row["role"] == "preview":
            name_ok = name.startswith(row["asset"])
        else:  # reference: the name lives in the refs/<asset>/ folder, not the file
            name_ok = True
        if not rel.startswith(expected) or not name_ok:
            issues.append({"code": "path_drift", "at": rel, "file_id": row["id"],
                           "detail": f"exists, but the {col} of a "
                                     f"{row['role']} belongs under {expected}"})
        # The bytes/sha256 columns describe the WORKING copy only (§4.4);
        # originals are checked for existence and placement, not content.
        if col == "path":
            if row["bytes"] is not None and p.stat().st_size != row["bytes"]:
                issues.append({"code": "size_mismatch", "at": rel, "file_id": row["id"],
                               "detail": f"disk size {p.stat().st_size} != "
                                         f"recorded {row['bytes']}"})
            elif deep and row["sha256"] and _sha_file(p) != row["sha256"]:
                issues.append({"code": "sha_mismatch", "at": rel, "file_id": row["id"],
                               "detail": "content differs from the recorded sha256"})


def _scan_disk(referenced: set, tab_names: set, sub_pairs: set, issues: list,
               bases: set, archives: list) -> None:
    root = config.LIBRARY_ROOT
    if not root.is_dir():
        return
    for tab_dir in sorted(root.iterdir()):
        if tab_dir.name in (fsstore.TRASH, fsstore.INVALID):
            continue
        if tab_dir.is_file():
            _stray(root, tab_dir, referenced, issues, bases, archives)
            continue
        if tab_dir.name not in tab_names:
            issues.append({"code": "stray_tab_dir", "at": f"{tab_dir.name}/",
                           "detail": "library folder with no tabs row"})
            continue
        for entry in sorted(tab_dir.iterdir()):
            if entry.is_file():
                _stray(root, entry, referenced, issues, bases, archives)
                continue
            if (tab_dir.name, entry.name) not in sub_pairs:
                issues.append({"code": "stray_subtab_dir",
                               "at": f"{tab_dir.name}/{entry.name}/",
                               "detail": "library folder with no subtabs row"})
                continue
            for p in sorted(entry.rglob("*")):
                if p.is_file() and p.name != "manifest.json":
                    _stray(root, p, referenced, issues, bases, archives)


def _stray(root, path, referenced: set, issues: list, bases: set,
           archives: list) -> None:
    rel = str(path.relative_to(root))
    if rel in referenced:
        return
    if not path.name.endswith(".tmp"):
        # a -vN sibling of a tracked canonical file is a replacement archive
        # (PLAN §31): real, expected, DB-less — not drift, just reported
        sv = fsstore.split_version(path.name)
        if sv and (rel.rpartition("/")[0], sv[0]) in bases:
            archives.append(rel)
            return
    code = "temp_leftover" if path.name.endswith(".tmp") else "stray_file"
    issues.append({"code": code, "at": rel,
                   "detail": "file on disk with no DB row"})


def _floorplan_issues(cur, issues: list, cap: int) -> None:
    """Floorplan drift (PLAN §47): rows outside the stored size, layer/category
    mismatches, types painted without being selected, over-cap overlays, plans
    over the current dimension setting and floorplan assets with no plan row."""
    cur.execute(
        """SELECT t.name || ' / ' || s.name || ' / ' || a.name AS at,
                  f.width, f.height
           FROM floorplans f
           JOIN assets a ON a.id = f.asset_id
           JOIN subtabs s ON s.id = a.subtab_id
           JOIN tabs t ON t.id = s.tab_id
           WHERE f.width > %s OR f.height > %s""", (cap, cap))
    for r in cur.fetchall():
        issues.append({"code": "floorplan_oversize", "at": r["at"],
                       "detail": f"plan is {r['width']}x{r['height']}, over the "
                                 f"current {cap} dimension setting"})
    cur.execute(
        """SELECT t.name || ' / ' || s.name || ' / ' || a.name AS at, count(*) AS n
           FROM assets a
           JOIN subtabs s ON s.id = a.subtab_id
           JOIN tabs t ON t.id = s.tab_id
           WHERE s.kind = 'floorplan'
             AND NOT EXISTS (SELECT 1 FROM floorplans f WHERE f.asset_id = a.id)
           GROUP BY 1""")
    for r in cur.fetchall():
        issues.append({"code": "floorplan_missing", "at": r["at"],
                       "detail": "floorplan subtab asset has no plan row"})
    cur.execute(
        """WITH bad AS (
             SELECT c.asset_id,
                    CASE WHEN f.asset_id IS NULL THEN 'floorplan_no_head'
                         WHEN c.x >= f.width OR c.y >= f.height THEN 'floorplan_out_of_bounds'
                         WHEN t.category <> 'cell' THEN 'floorplan_bad_category'
                         WHEN NOT EXISTS (SELECT 1 FROM floorplan_asset_types fat
                                          WHERE fat.asset_id = c.asset_id
                                            AND fat.type_id = c.type_id)
                           THEN 'floorplan_type_not_selected'
                    END AS code
             FROM floorplan_cells c
             JOIN floorplan_object_types t ON t.id = c.type_id
             LEFT JOIN floorplans f ON f.asset_id = c.asset_id
             UNION ALL
             SELECT e.asset_id,
                    CASE WHEN f.asset_id IS NULL THEN 'floorplan_no_head'
                         WHEN abs(e.x1 - e.x2) + abs(e.y1 - e.y2) <> 1
                           THEN 'floorplan_bad_edge'
                         WHEN e.x1 >= f.width OR e.y1 >= f.height
                           OR e.x2 >= f.width OR e.y2 >= f.height
                           THEN 'floorplan_out_of_bounds'
                         WHEN t.category <> 'edge' THEN 'floorplan_bad_category'
                         WHEN NOT EXISTS (SELECT 1 FROM floorplan_asset_types fat
                                          WHERE fat.asset_id = e.asset_id
                                            AND fat.type_id = e.type_id)
                           THEN 'floorplan_type_not_selected'
                    END AS code
             FROM floorplan_edges e
             JOIN floorplan_object_types t ON t.id = e.type_id
             LEFT JOIN floorplans f ON f.asset_id = e.asset_id
             UNION ALL
             SELECT p.asset_id,
                    CASE WHEN f.asset_id IS NULL THEN 'floorplan_no_head'
                         WHEN p.x + p.w > f.width OR p.y + p.h > f.height
                           THEN 'floorplan_out_of_bounds'
                         WHEN t.category <> 'overlay' THEN 'floorplan_bad_category'
                         WHEN NOT EXISTS (SELECT 1 FROM floorplan_asset_types fat
                                          WHERE fat.asset_id = p.asset_id
                                            AND fat.type_id = p.type_id)
                           THEN 'floorplan_type_not_selected'
                    END AS code
             FROM floorplan_placements p
             JOIN floorplan_object_types t ON t.id = p.type_id
             LEFT JOIN floorplans f ON f.asset_id = p.asset_id
             UNION ALL
             SELECT sp.asset_id,
                    CASE WHEN f.asset_id IS NULL THEN 'floorplan_no_head'
                         WHEN sp.x >= f.width OR sp.y >= f.height
                           THEN 'floorplan_out_of_bounds'
                    END AS code
             FROM floorplan_spawns sp
             LEFT JOIN floorplans f ON f.asset_id = sp.asset_id
           )
           SELECT t.name || ' / ' || s.name || ' / ' || a.name AS at,
                  b.code, count(*) AS n
           FROM bad b
           JOIN assets a ON a.id = b.asset_id
           JOIN subtabs s ON s.id = a.subtab_id
           JOIN tabs t ON t.id = s.tab_id
           WHERE b.code IS NOT NULL
           GROUP BY 1, 2 ORDER BY 1, 2""")
    for r in cur.fetchall():
        issues.append({"code": r["code"], "at": r["at"],
                       "detail": f"{r['n']} row(s) need repair (rebuild or the editor)"})
    cur.execute(
        """SELECT t.name || ' / ' || s.name || ' / ' || a.name AS at, count(*) AS n
           FROM (
             SELECT p.asset_id, g.xx, g2.yy, count(*) AS c
             FROM floorplan_placements p,
                  LATERAL generate_series(p.x, p.x + p.w - 1) AS g(xx),
                  LATERAL generate_series(p.y, p.y + p.h - 1) AS g2(yy)
             GROUP BY 1, 2, 3 HAVING count(*) > 4
           ) over_cap
           JOIN assets a ON a.id = over_cap.asset_id
           JOIN subtabs s ON s.id = a.subtab_id
           JOIN tabs t ON t.id = s.tab_id
           GROUP BY 1""")
    for r in cur.fetchall():
        issues.append({"code": "floorplan_overlay_overflow", "at": r["at"],
                       "detail": f"{r['n']} cell(s) hold more than 4 in-cell objects"})
    cur.execute(
        """SELECT t.name || ' / ' || s.name || ' / ' || a.name AS at,
                  count(*) AS n
           FROM floorplan_portals p
           JOIN assets a ON a.id = p.asset_id
           JOIN subtabs s ON s.id = a.subtab_id
           JOIN tabs t ON t.id = s.tab_id
           LEFT JOIN floorplans f ON f.asset_id = p.asset_id
           WHERE f.asset_id IS NULL OR p.x >= f.width OR p.y >= f.height
           GROUP BY 1""")
    for r in cur.fetchall():
        issues.append({"code": "floorplan_portal_out_of_bounds", "at": r["at"],
                       "detail": f"{r['n']} portal marker(s) outside the plan"})


def run_check(deep: bool = False) -> dict:
    """Audits the live DB against the live library tree. Writes nothing."""
    issues: list[dict] = []
    referenced: set[str] = set()
    archives: list[str] = []
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(
            """SELECT f.id, f.role, f.path, f.original_path, f.bytes, f.sha256,
                      a.name AS asset, s.name AS subtab, t.name AS tab
               FROM files f
               JOIN assets a ON a.id = f.asset_id
               JOIN subtabs s ON s.id = a.subtab_id
               JOIN tabs t ON t.id = s.tab_id
               ORDER BY f.path""")
        rows = cur.fetchall()
        cur.execute("SELECT name FROM tabs")
        tab_names = {r["name"] for r in cur.fetchall()}
        cur.execute("SELECT s.id::text AS id, t.name AS tab, s.name AS subtab "
                    "FROM subtabs s JOIN tabs t ON t.id = s.tab_id")
        sub_rows = [dict(r) for r in cur.fetchall()]
        sub_pairs = {(r["tab"], r["subtab"]) for r in sub_rows}
        cur.execute(
            """SELECT a.source_path, a.name AS asset, s.name AS subtab,
                      t.name AS tab
               FROM assets a JOIN subtabs s ON s.id = a.subtab_id
               JOIN tabs t ON t.id = s.tab_id
               WHERE a.source_path IS NOT NULL""")
        source_rows = cur.fetchall()

    for row in rows:
        _check_row(row, referenced, issues, deep)
    # editable sources (PLAN §53): the assets column is the DB reference
    for r in source_rows:
        rel = r["source_path"]
        referenced.add(rel)
        try:
            p = fsstore.resolve(rel)
        except ValueError:
            issues.append({"code": "path_unsafe", "at": rel,
                           "detail": "source_path escapes the library root"})
            continue
        if not p.is_file():
            issues.append({"code": "dead_link", "at": rel,
                           "detail": f"source of {r['tab']}/{r['subtab']}/{r['asset']} "
                                     "points at a missing path"})
            continue
        expected = (f"{r['tab']}/{r['subtab']}/sources/"
                    f"{r['asset']}{PurePosixPath(rel).suffix}")
        if rel != expected:
            issues.append({"code": "path_drift", "at": rel,
                           "detail": f"exists, but the source of {r['asset']} "
                                     f"belongs at {expected}"})
    # file_ref payloads survive file deletion (no cascade), so a stale
    # {"file_id"} can outlive its row: report it as drift (PLAN §22). The
    # same holds for obj_ref targets (PLAN §30): deleting a tab/subtab/asset
    # leaves the pointer dangling by design (report, never block), so the
    # audit names the payloads that still point at a hole.
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(
            """SELECT cv.id, cv.payload, a.name AS asset, s.name AS subtab,
                      t.name AS tab
               FROM capability_values cv
               JOIN assets a ON a.id = cv.asset_id
               JOIN subtabs s ON s.id = a.subtab_id
               JOIN tabs t ON t.id = s.tab_id""")
        cv_rows = cur.fetchall()
        live = {str(r["id"]) for r in rows}
        live_objs = set()
        for tb in ("tabs", "subtabs", "assets"):
            cur.execute(f"SELECT id::text AS id FROM {tb}")
            live_objs |= {r["id"] for r in cur.fetchall()}
        for cv in cv_rows:
            for fid in refs.collect_file_ids(cv["payload"] or {}):
                if fid not in live:
                    issues.append({"code": "dangling_ref",
                                   "at": f"{cv['tab']}/{cv['subtab']}/{cv['asset']}",
                                   "detail": f"file_ref points at {fid}, no such file row"})
            for oid in refs.collect_obj_ids(cv["payload"] or {}):
                if oid not in live_objs:
                    issues.append({"code": "dangling_obj_ref",
                                   "at": f"{cv['tab']}/{cv['subtab']}/{cv['asset']}",
                                   "detail": f"obj_ref points at {oid}, "
                                             "no such tab/subtab/asset"})
        # spawn mechanisms are the second payload carrier (§59)
        cur.execute(
            """SELECT sp.mechanism, a.name AS asset, s.name AS subtab,
                      t.name AS tab
               FROM floorplan_spawns sp
               JOIN assets a ON a.id = sp.asset_id
               JOIN subtabs s ON s.id = a.subtab_id
               JOIN tabs t ON t.id = s.tab_id""")
        for sp in cur.fetchall():
            at = f"{sp['tab']}/{sp['subtab']}/{sp['asset']}"
            for fid in refs.collect_file_ids(sp["mechanism"] or {}):
                if fid not in live:
                    issues.append({"code": "dangling_ref", "at": at,
                                   "detail": f"spawn mechanism file_ref points at {fid}, "
                                             "no such file row"})
            for oid in refs.collect_obj_ids(sp["mechanism"] or {}):
                if oid not in live_objs:
                    issues.append({"code": "dangling_obj_ref", "at": at,
                                   "detail": f"spawn mechanism obj_ref points at {oid}, "
                                             "no such tab/subtab/asset"})
        # a source archive can outlive its canonical source (a final upload
        # without a source clears source_path while the -vN trail stays):
        # every asset name is a valid base in its own sources folder
        cur.execute("""SELECT t.name AS tab, s.name AS subtab, a.name AS asset
                       FROM assets a JOIN subtabs s ON s.id = a.subtab_id
                       JOIN tabs t ON t.id = s.tab_id""")
        asset_bases = [(r["tab"], r["subtab"], r["asset"]) for r in cur.fetchall()]
    # (folder, canonical-name-without-extension) of every tracked file: a
    # -vN sibling of one of these is a replacement archive, not drift (§31)
    bases = {(rel.rpartition("/")[0], PurePosixPath(rel).stem)
             for rel in referenced if PurePosixPath(rel).name}
    for tab, sub, asset in asset_bases:
        bases.add((f"{tab}/{sub}/sources", asset))
    _scan_disk(referenced, tab_names, sub_pairs, issues, bases, archives)
    for tab, sub in sorted(sub_pairs):
        if not fsstore.subtab_dir(tab, sub).is_dir():
            issues.append({"code": "missing_dir", "at": f"{tab}/{sub}/",
                           "detail": "subtab row has no library folder"})

    # manifest mirrors: every folder-backed subtab must carry a current one
    # (docs/PLAN.md §3 recovery guarantee). Stale = content differs from the
    # DB beyond the synced_at stamp.
    with db.get_conn() as conn:
        for r in sub_rows:
            at = f"{r['tab']}/{r['subtab']}/"
            d = fsstore.subtab_dir(r["tab"], r["subtab"])
            if not d.is_dir():
                continue  # missing_dir already reported above
            mp = d / "manifest.json"
            if not mp.is_file():
                issues.append({"code": "manifest_missing", "at": at,
                               "detail": "no recovery mirror for this subtab; "
                                         "run POST /api/admin/manifests/sync-all"})
                continue
            try:
                on_disk = json.loads(mp.read_text())
            except (json.JSONDecodeError, UnicodeDecodeError):
                issues.append({"code": "manifest_invalid", "at": at,
                               "detail": "manifest.json is not readable JSON"})
                continue
            fresh = manifests.build_subtab(conn, r["id"])
            if fresh is None:
                continue
            on_disk.pop("synced_at", None)
            fresh.pop("synced_at", None)
            if on_disk != fresh:
                issues.append({"code": "manifest_stale", "at": at,
                               "detail": "mirror content differs from the DB; "
                                         "run POST /api/admin/manifests/sync-all"})

    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        _floorplan_issues(cur, issues, floorplans.max_dim())

    counts: dict[str, int] = {}
    for i in issues:
        counts[i["code"]] = counts.get(i["code"], 0) + 1
    return {"ok": not issues,
            "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "deep": bool(deep),
            "library_root": str(config.LIBRARY_ROOT),
            "files_rows": len(rows),
            "archives": sorted(archives),
            "counts": counts,
            "issues": sorted(issues, key=lambda i: (i["code"], i["at"]))}

"""POST /api/admin/rebuild — the recovery half of the §3 guarantee (M6):
adopt the library tree as the truth and reconstruct the DB from the
per-subtab manifest mirrors (folder-inference fallback for manifest-less
pre-M6 trees). Runs as a 'rebuild' job, one transaction per subtab, so a
mid-run failure leaves everything before it intact and a re-run converges
(idempotent upserts).

Adopt-disk semantics (planned decision, M6):
- tabs/subtabs/assets/files/capabilities are created or updated to match
  each mirror; DB rows are never silently deleted — subtabs with no folder
  are REPORTED, and only purged when purge_orphans=true is passed.
- offender entries (bad names, dead paths, payloads failing the schema)
  are skipped, and their files quarantined under library/_invalid/ with a
  report entry; valid data still rebuilds.
- after each subtab is adopted its mirror is re-synced, so the write-back
  proves the round trip (suite 8: manifests byte-equal after wipe+rebuild).
"""
import io
import json
import logging
import shutil
import time
from pathlib import Path

import psycopg2
from psycopg2.extras import Json
from PIL import Image

from . import capschema, config, db, floorplans, fsstore, manifests, refs, validation

log = logging.getLogger("gam.rebuild")

VALID_MANIFEST_VERSIONS = (1,)


def _bad_name(raw, kind: str) -> bool:
    if not isinstance(raw, str) or not raw:
        return True
    return bool(validation.validate_name(raw, kind))


def _bad_type_name(raw) -> bool:
    # capability type names are NOT path segments: the router only requires a
    # non-empty string, and owned entry-type names contain "/" by design
    # (caphooks names them "<tab>/<sub> entries")
    return (not isinstance(raw, str) or not raw.strip()
            or any(ord(ch) < 32 for ch in raw) or len(raw) > 120)


def _quarantine(rel: str, report: dict, reason: str) -> None:
    """Move an offender file into library/_invalid/ keeping its relative
    layout, so nothing vanishes and the repair stays undoable."""
    try:
        src = fsstore.resolve(rel.rstrip("/"))
    except ValueError:
        report["quarantined"].append({"at": rel, "reason": f"unfixed path: {reason}"})
        return
    dst_root = config.LIBRARY_ROOT / fsstore.INVALID
    if src.exists():
        dst = dst_root / rel.rstrip("/")
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            dst = dst.with_name(dst.name + f".{int(time.time())}")
        shutil.move(str(src), str(dst))
    report["quarantined"].append({"at": rel, "reason": reason})


def discover_subtabs() -> list[dict]:
    """Every library subtab folder with its manifest (or None)."""
    out = []
    root = config.LIBRARY_ROOT
    if not root.is_dir():
        return out
    for tab_dir in sorted(root.iterdir()):
        if not tab_dir.is_dir() or tab_dir.name in (fsstore.TRASH, fsstore.INVALID):
            continue
        if _bad_name(tab_dir.name, "tab"):
            out.append({"tab": tab_dir.name, "subtab": None, "dir": tab_dir,
                        "manifest": None, "scope": "tab",
                        "problem": "invalid tab folder name"})
            continue
        for sub_dir in sorted(tab_dir.iterdir()):
            if not sub_dir.is_dir():
                continue
            if _bad_name(sub_dir.name, "subtab"):
                out.append({"tab": tab_dir.name, "subtab": sub_dir.name,
                            "dir": sub_dir, "manifest": None, "scope": "subtab",
                            "problem": "invalid subtab folder name"})
                continue
            mp = sub_dir / "manifest.json"
            manifest, problem = None, None
            if mp.is_file():
                try:
                    manifest = json.loads(mp.read_text())
                    if not isinstance(manifest, dict) or \
                       manifest.get("manifest_version") not in VALID_MANIFEST_VERSIONS:
                        problem = "unsupported or missing manifest_version"
                        manifest = None
                except (json.JSONDecodeError, UnicodeDecodeError):
                    problem = "manifest.json is not readable JSON"
            out.append({"tab": tab_dir.name, "subtab": sub_dir.name,
                        "dir": sub_dir, "manifest": manifest, "problem": problem})
    return out


def _infer_payload(tab: str, sub: str) -> dict:
    """Pre-M6 / manifest-less fallback: finals + originals + refs define the
    assets; no capabilities; kind defaults to image."""
    import hashlib
    base = fsstore.subtab_dir(tab, sub)
    seen: dict = {}

    def stats(p: Path, where: str, role: str, ordinal: int) -> dict | None:
        """where = the library subfolder the bytes live in."""
        try:
            with Image.open(p) as img:
                w, h = img.size
            data = p.read_bytes()
        except Exception:
            return None
        return {"role": role, "ordinal": ordinal,
                "path": f"{tab}/{sub}/{where}/{p.name}",
                "original_path": None,
                "ext": p.suffix.lstrip(".").lower(),
                "width": w, "height": h, "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(), "approved": False}

    finals_dir, originals_dir, refs_dir = (base / "finals", base / "originals",
                                           base / "refs")
    originals: dict = {}
    vfiles: dict = {}  # base -> n -> {"work"|"orig": Path} — §31 archives

    def _note_versioned(p: Path, bucket: str) -> bool:
        sv = fsstore.split_version(p.name)
        if not sv:
            return False
        vfiles.setdefault(sv[0], {}).setdefault(sv[1], {})[bucket] = p
        return True

    if originals_dir.is_dir():
        for p in sorted(originals_dir.iterdir()):
            if p.is_file() and not p.name.endswith(".tmp"):
                if _note_versioned(p, "orig"):
                    continue
                originals.setdefault(p.stem.split("-replaced-")[0], p)

    finals = sorted(finals_dir.iterdir()) if finals_dir.is_dir() else []
    for p in finals:
        if not p.is_file() or p.name.endswith(".tmp"):
            continue
        if _note_versioned(p, "work"):
            continue  # a replacement archive rides with its canonical (§31)
        orig = originals.get(p.stem)
        st = stats(p, "finals", "final", 1)
        if st and orig:
            st["original_path"] = f"{tab}/{sub}/originals/{orig.name}"
        seen[p.stem] = {"name": p.stem, "description": "", "done": False,
                        "target_w": None, "target_h": None,
                        "sort_order": (len(seen) + 1) * 1000,
                        "files": [st] if st else [], "capabilities": []}

    for stem, p in originals.items():
        if stem not in seen:
            # archived original without a working copy: promote it,
            # materialising a PNG working copy in finals/ so the result
            # matches the names-are-paths layout (audit-clean)
            st = stats(p, "originals", "final", 1)
            if not st:
                continue
            try:
                from .uploads import _atomic_write
                with Image.open(p) as img:
                    buf = io.BytesIO()
                    img.save(buf, "PNG")
                finals_dir.mkdir(parents=True, exist_ok=True)
                fpath = finals_dir / f"{stem}.png"
                if not fpath.exists():
                    _atomic_write(fpath, buf.getvalue())
                st2 = stats(fpath, "finals", "final", 1)
                if st2:
                    st2["original_path"] = st["path"]
                    st = st2
            except Exception:
                pass  # keep the originals-based row; audit will report drift
            seen[stem] = {"name": stem, "description": "", "done": False,
                          "target_w": None, "target_h": None,
                          "sort_order": (len(seen) + 1) * 1000,
                          "files": [st], "capabilities": []}

    # §31 crash/deletion repair: a -vN trail whose canonical sibling is gone
    # restores as the BASE asset name (newest version copied to canonical —
    # the archive itself stays put). When the canonical exists the versions
    # are just history and are skipped, so no phantom `hero-v1` assets.
    for base_name in sorted(vfiles):
        if base_name in seen:
            continue
        vers = vfiles[base_name]
        entry = vers[max(vers)]
        work, orig = entry.get("work"), entry.get("orig")
        if work is None and orig is None:
            continue
        try:
            from .uploads import _atomic_write
            finals_dir.mkdir(parents=True, exist_ok=True)
            fpath = finals_dir / f"{base_name}.png"
            if not fpath.exists():
                if work is not None:
                    data = work.read_bytes()
                else:
                    with Image.open(orig) as img:
                        buf = io.BytesIO()
                        img.save(buf, "PNG")
                    data = buf.getvalue()
                _atomic_write(fpath, data)
        except Exception:
            continue  # undecodable archive bytes: leave them for the audit
        st = stats(fpath, "finals", "final", 1)
        if not st:
            continue
        if orig is not None:
            st["original_path"] = f"{tab}/{sub}/originals/{orig.name}"
        seen[base_name] = {"name": base_name, "description": "", "done": False,
                           "target_w": None, "target_h": None,
                           "sort_order": (len(seen) + 1) * 1000,
                           "files": [st], "capabilities": []}

    # reference folders: refs/<asset>/<nn>-<stem>.<ext>
    if refs_dir.is_dir():
        for rd in sorted(p for p in refs_dir.iterdir() if p.is_dir()):
            if rd.name not in seen:
                continue
            for i, rp in enumerate(sorted(rd.iterdir()), start=1):
                if not rp.is_file() or rp.name.endswith(".tmp"):
                    continue
                try:
                    ordn = int(rp.stem.split("-")[0])
                except ValueError:
                    ordn = i
                st = stats(rp, f"refs/{rd.name}", "reference", ordn)
                if st:
                    seen[rd.name]["files"].append(st)

    # editable sources (PLAN §53): sources/<asset>.piskel attaches to the asset
    # of the same name (a -vN archive rides with its canonical, §31 rule). A
    # source with no image left still becomes an asset so the edit is not lost.
    sources_dir = base / "sources"
    if sources_dir.is_dir():
        for p in sorted(sources_dir.iterdir()):
            if not p.is_file() or p.name.endswith(".tmp"):
                continue
            if fsstore.split_version(p.name):
                continue
            rel = f"{tab}/{sub}/sources/{p.name}"
            if p.stem in seen:
                seen[p.stem]["source_path"] = rel
            else:
                seen[p.stem] = {"name": p.stem, "description": "", "done": False,
                                "target_w": None, "target_h": None,
                                "sort_order": (len(seen) + 1) * 1000,
                                "files": [], "capabilities": [],
                                "source_path": rel}
    return {"manifest_version": 1, "tab": tab, "subtab": sub, "kind": "image",
            "display": "list", "config": {},
            "assets": sorted(seen.values(), key=lambda a: a["sort_order"]),
            "types": [], "_inferred": True}


def _obj_id_map(cur, paths=None) -> dict:
    """Name path -> id across the three object tables (PLAN §30): path
    depth is the kind (1 = tab, 2 = subtab, 3 = asset) and names never
    contain "/". With paths given only those are kept; the final repair
    pass maps everything once."""
    want = set(paths) if paths is not None else None
    out = {}
    for sql in (
        "SELECT name, id::text FROM tabs",
        """SELECT t.name || '/' || s.name, s.id::text
           FROM subtabs s JOIN tabs t ON t.id = s.tab_id""",
        """SELECT t.name || '/' || sb.name || '/' || a.name, a.id::text
           FROM assets a JOIN subtabs sb ON sb.id = a.subtab_id
           JOIN tabs t ON t.id = sb.tab_id""",
    ):
        cur.execute(sql)
        for path, oid in cur.fetchall():
            if want is None or path in want:
                out[path] = oid
    return out


def _edge_id(cur, type_ids: dict, name) -> str | None:
    """Resolve a perimeter object name inside the adopted set, else globally."""
    if not name:
        return None
    tid = type_ids.get(("edge", str(name).lower()))
    if tid:
        return tid
    cur.execute("""SELECT id::text FROM floorplan_object_types
                   WHERE category = 'edge' AND lower(name) = lower(%s)
                   ORDER BY is_builtin DESC, sort_order LIMIT 1""", (name,))
    row = cur.fetchone()
    return row[0] if row else None


class _Tx:
    """Upsert helpers running inside one subtab's transaction."""

    def __init__(self, cur):
        self.cur = cur

    def upsert_tab(self, name: str, kind_hint: str, counts: dict) -> str:
        cur = self.cur
        cur.execute("SELECT id::text FROM tabs WHERE lower(name) = lower(%s)", (name,))
        row = cur.fetchone()
        if row:
            return row[0]
        cur.execute("SELECT COALESCE(MAX(sort_order), 0) + 1000 FROM tabs")
        sort = int(cur.fetchone()[0])
        cur.execute("INSERT INTO tabs (name, kind, sort_order) VALUES (%s, %s, %s) "
                    "RETURNING id::text", (name, kind_hint or "image", sort))
        counts["tabs_created"] += 1
        return cur.fetchone()[0]

    def upsert_subtab(self, tab_id: str, data: dict, counts: dict,
                      trusted: bool = True) -> str:
        cur = self.cur
        name, kind = data["subtab"], data.get("kind") or "image"
        display = data.get("display") or "list"
        cfg = data.get("config") or {}
        cur.execute("""SELECT id::text, kind, display, config FROM subtabs
                       WHERE tab_id = %s AND lower(name) = lower(%s)""", (tab_id, name))
        row = cur.fetchone()
        if row:
            sid = row[0]
            # inferred folders are DISCOVERY, not truth: never overwrite kind/
            # display/config of an existing subtab from a bare folder listing
            if not trusted:
                return sid
            if (row[1], row[2], row[3] or {}) != (kind, display, cfg):
                cur.execute("""UPDATE subtabs SET kind = %s, display = %s,
                                      config = %s::jsonb, updated_at = now()
                               WHERE id = %s""",
                            (kind, display, Json(cfg), sid))
                counts["subtabs_updated"] += 1
            return sid
        cur.execute("""SELECT COALESCE(MAX(sort_order), 0) + 1000 FROM subtabs
                       WHERE tab_id = %s""", (tab_id,))
        sort = int(cur.fetchone()[0])
        cur.execute("""INSERT INTO subtabs (tab_id, name, kind, display, config, sort_order)
                       VALUES (%s, %s, %s, %s, %s::jsonb, %s) RETURNING id::text""",
                    (tab_id, name, kind, display, Json(cfg), sort))
        counts["subtabs_created"] += 1
        return cur.fetchone()[0]

    def ensure_type(self, tdef: dict, subtab_id: str, counts: dict) -> str | None:
        """Mirror type_defs → capability_types row (id as text)."""
        cur = self.cur
        name = tdef["name"]
        if tdef.get("builtin_key"):
            cur.execute("SELECT id::text FROM capability_types WHERE builtin_key = %s",
                        (tdef["builtin_key"],))
            row = cur.fetchone()
            return row[0] if row else None  # never mint a built-in by hand
        cur.execute("""SELECT id::text, owner_subtab_id::text FROM capability_types
                       WHERE lower(name) = lower(%s)""", (name,))
        row = cur.fetchone()
        if row:
            if tdef.get("owned") and not row[1]:
                cur.execute("UPDATE capability_types SET owner_subtab_id = %s "
                            "WHERE id = %s", (subtab_id, row[0]))
            return row[0]
        if capschema.validate_schema(tdef.get("field_schema") or []):
            return None
        try:
            cur.execute(
                """INSERT INTO capability_types
                       (name, is_builtin, owner_subtab_id, cardinality,
                        field_schema, output_kind, runner, shows_on)
                   VALUES (%s, false, %s, %s, %s::jsonb, %s, %s, %s::jsonb)
                   RETURNING id::text""",
                (name, subtab_id if tdef.get("owned") else None,
                 tdef.get("cardinality", "many"),
                 Json(tdef.get("field_schema") or []),
                 tdef.get("output_kind"), tdef.get("runner"),
                 Json(tdef.get("shows_on") or ["image", "text", "blank", "floorplan"])))
        except psycopg2.errors.UniqueViolation:
            cur.execute("SELECT id::text FROM capability_types "
                        "WHERE lower(name) = lower(%s)", (name,))
            return cur.fetchone()[0]
        counts["types_created"] += 1
        return cur.fetchone()[0]

    def upsert_asset(self, subtab_id: str, a: dict, counts: dict,
                     trusted: bool = True) -> str | None:
        cur = self.cur
        name = a["name"]
        src = a.get("source_path") or None
        if src:
            try:
                if not fsstore.resolve(src).is_file():
                    src = None
            except ValueError:
                src = None
        cur.execute("""SELECT id::text, description, done, target_w, target_h,
                              sort_order, source_path
                       FROM assets WHERE subtab_id = %s AND lower(name) = lower(%s)""",
                    (subtab_id, name))
        row = cur.fetchone()
        vals = (a.get("description") or "", bool(a.get("done")),
                a.get("target_w"), a.get("target_h"), a.get("sort_order"), src)
        if row:
            aid = row[0]
            if not trusted:
                return aid
            if tuple(row[1:]) != vals:
                cur.execute("""UPDATE assets SET description = %s, done = %s,
                                      target_w = %s, target_h = %s, sort_order = %s,
                                      source_path = %s, updated_at = now()
                               WHERE id = %s""",
                            (*vals, aid))
                counts["assets_updated"] += 1
            return aid
        cur.execute("""INSERT INTO assets (subtab_id, name, description, done,
                                          target_w, target_h, sort_order, source_path)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id::text""",
                    (subtab_id, name, *vals))
        counts["assets_created"] += 1
        return cur.fetchone()[0]

    def upsert_file(self, asset_id: str, f: dict, counts: dict) -> None:
        cur = self.cur
        role, ordinal = f["role"], f["ordinal"]
        cur.execute("""SELECT id::text, path, original_path, ext, width, height,
                              bytes, sha256, approved
                       FROM files WHERE asset_id = %s AND role = %s AND ordinal = %s""",
                    (asset_id, role, ordinal))
        row = cur.fetchone()
        want = (f["path"], f.get("original_path"), f.get("ext"), f.get("width"),
                f.get("height"), f.get("bytes"), f.get("sha256"),
                bool(f.get("approved")))
        if row:
            if tuple(row[1:]) != want:
                cur.execute("""UPDATE files SET path = %s, original_path = %s, ext = %s,
                                      width = %s, height = %s, bytes = %s, sha256 = %s,
                                      approved = %s, updated_at = now() WHERE id = %s""",
                            (*want, row[0]))
                counts["files_updated"] += 1
            return
        cur.execute("SELECT 1 FROM files WHERE path = %s", (f["path"],))
        if cur.fetchone():
            raise FileExistsError(f"path claimed by another row: {f['path']}")
        cur.execute(
            """INSERT INTO files (asset_id, role, ordinal, path, original_path, ext,
                                  width, height, bytes, sha256, approved)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (asset_id, role, ordinal, *want))
        counts["files_created"] += 1

    def upsert_caps(self, asset_id: str, cap_list: list, type_ids: dict,
                    counts: dict, report: dict, at: str) -> None:
        cur = self.cur
        for c in cap_list:
            tname = c["type_name"]
            tid = type_ids.get(tname)
            if not tid:
                # built-ins are referenced, not definition-mirrored: resolve
                # them against the migrated rows by builtin_key, then name
                if c.get("builtin_key"):
                    cur.execute("SELECT id::text FROM capability_types "
                                "WHERE builtin_key = %s", (c["builtin_key"],))
                    row = cur.fetchone()
                    tid = row[0] if row else None
                if not tid:
                    cur.execute("SELECT id::text FROM capability_types "
                                "WHERE lower(name) = lower(%s) "
                                "AND builtin_key IS NOT NULL LIMIT 1", (tname,))
                    row = cur.fetchone()
                    tid = row[0] if row else None
            if not tid:
                report["skipped"].append(
                    {"at": f"{at}#{c.get('label') or tname}",
                     "reason": f"capability type '{tname}' could not be recreated"})
                continue
            cur.execute("SELECT field_schema FROM capability_types WHERE id = %s",
                        (tid,))
            schema = cur.fetchone()[0] or []
            payload = c.get("payload") or {}
            # mirror file_ref locators {"file_path": p} resolve back to fresh
            # ids (PLAN §22); refs into not-yet-adopted subtabs stay as
            # paths and get mended by the final repair pass below. Same
            # discipline for obj_ref {"obj_path": p} (PLAN §30).
            fps = refs.collect_file_paths(payload)
            if fps:
                cur.execute("SELECT path, id::text FROM files WHERE path = ANY(%s)",
                            (list(fps),))
                payload = refs.paths_to_ids(payload, dict(cur.fetchall()))
            ops = refs.collect_obj_paths(payload)
            if ops:
                payload = refs.obj_paths_to_ids(payload, _obj_id_map(cur, ops))
            if capschema.validate_payload(schema, payload):
                report["skipped"].append(
                    {"at": f"{at}#{c.get('label') or tname}",
                     "reason": "payload does not fit the type schema; left out "
                               "of the DB (fix it, then rebuild again)"})
                continue
            label = c.get("label") or ""
            cur.execute("""SELECT id::text, payload, approved, sort_order
                           FROM capability_values
                           WHERE asset_id = %s AND type_id = %s AND label = %s""",
                        (asset_id, tid, label))
            row = cur.fetchone()
            body = json.dumps(payload, sort_keys=True, default=str)
            if row:
                if row[1] != payload or row[2] != bool(c.get("approved")) or \
                   row[3] != c.get("sort_order"):
                    cur.execute("""UPDATE capability_values
                                          SET payload = %s::jsonb, approved = %s,
                                              sort_order = %s, updated_at = now()
                                   WHERE id = %s""",
                                (body, bool(c.get("approved")),
                                 c.get("sort_order"), row[0]))
                    counts["capabilities_updated"] += 1
                continue
            cur.execute("""INSERT INTO capability_values
                                 (asset_id, type_id, label, payload, approved, sort_order)
                           VALUES (%s, %s, %s, %s::jsonb, %s, %s)""",
                        (asset_id, tid, label, body,
                         bool(c.get("approved")), c.get("sort_order")))
            counts["capabilities_created"] += 1

    def upsert_floorplan(self, asset_id: str, fp: dict, counts: dict,
                         report: dict, at: str) -> None:
        """Adopt one asset's floorplan mirror (PLAN §47). Types are global:
        resolve by category+name, create what is missing. Linked assets are
        queued for the final repair pass (adoption order)."""
        cur = self.cur
        type_ids: dict = {}
        for tdef in fp.get("types") or []:
            cat = tdef.get("category")
            name = floorplans.normalize_label(tdef.get("name"))
            if cat not in floorplans.CATEGORIES or floorplans.label_errors(name):
                report["skipped"].append(
                    {"at": f"{at}#floorplan",
                     "reason": f"bad floorplan object type {tdef.get('name')!r}"})
                continue
            sym = floorplans.normalize_label(tdef.get("symbol")) if cat == "overlay" else ""
            cur.execute("""SELECT id::text FROM floorplan_object_types
                           WHERE category = %s AND lower(name) = lower(%s)""",
                        (cat, name))
            row = cur.fetchone()
            tid = row[0] if row else None
            if sym:
                cur.execute("""SELECT id::text FROM floorplan_object_types
                               WHERE category = 'overlay'
                                 AND lower(symbol) = lower(%s)
                                 AND id::text <> %s""", (sym, tid or ""))
                if cur.fetchone():
                    report["skipped"].append(
                        {"at": f"{at}#floorplan",
                         "reason": f"in-cell glyph '{sym}' is taken, cleared on '{name}'"})
                    sym = ""
            sem = floorplans.pin_semantics(cat, tdef)
            if tid:
                cur.execute("""UPDATE floorplan_object_types
                                  SET color = %s, symbol = %s, auto_wall = %s,
                                      passable = %s, blocks_movement = %s,
                                      blocks_sight = %s, is_door = %s,
                                      updated_at = now() WHERE id = %s""",
                            (tdef.get("color") or "#888888", sym,
                             bool(tdef.get("auto_wall", False)),
                             sem["passable"], sem["blocks_movement"],
                             sem["blocks_sight"], sem["is_door"], tid))
            else:
                cur.execute("""INSERT INTO floorplan_object_types
                                   (category, name, color, symbol, auto_wall,
                                    passable, blocks_movement, blocks_sight,
                                    is_door, is_builtin, sort_order)
                               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                               RETURNING id::text""",
                            (cat, name, tdef.get("color") or "#888888", sym,
                             bool(tdef.get("auto_wall", False)),
                             sem["passable"], sem["blocks_movement"],
                             sem["blocks_sight"], sem["is_door"],
                             bool(tdef.get("is_builtin")), tdef.get("sort_order") or 0))
                tid = cur.fetchone()[0]
                counts["floorplan_types_created"] += 1
            type_ids[(cat, name.lower())] = tid
            if tdef.get("linked_asset"):
                report.setdefault("floorplan_links_pending", []).append(
                    [tid, tdef["linked_asset"]])
        for tdef in fp.get("types") or []:
            if tdef.get("category") != "cell":
                continue
            tid = type_ids.get(("cell", floorplans.normalize_label(tdef.get("name")).lower()))
            if tid:
                cur.execute("""UPDATE floorplan_object_types
                                  SET default_edge_type_id = %s WHERE id = %s""",
                            (_edge_id(cur, type_ids, tdef.get("default_edge")), tid))
        width = int(fp.get("width") or 8)
        height = int(fp.get("height") or 8)
        cur.execute("""INSERT INTO floorplans
                           (asset_id, width, height, default_edge_type_id, revision)
                       VALUES (%s, %s, %s, %s, 1)
                       ON CONFLICT (asset_id) DO UPDATE
                         SET width = EXCLUDED.width, height = EXCLUDED.height,
                             default_edge_type_id = EXCLUDED.default_edge_type_id,
                             revision = floorplans.revision + 1,
                             updated_at = now()""",
                    (asset_id, width, height,
                     _edge_id(cur, type_ids, fp.get("default_edge"))))
        counts["floorplans_created"] += 1
        cur.execute("DELETE FROM floorplan_asset_types WHERE asset_id = %s", (asset_id,))
        for tid in dict.fromkeys(type_ids.values()):
            cur.execute("""INSERT INTO floorplan_asset_types (asset_id, type_id)
                           VALUES (%s, %s) ON CONFLICT DO NOTHING""", (asset_id, tid))
        cur.execute("DELETE FROM floorplan_cells WHERE asset_id = %s", (asset_id,))
        cur.execute("DELETE FROM floorplan_edges WHERE asset_id = %s", (asset_id,))
        cur.execute("DELETE FROM floorplan_placements WHERE asset_id = %s", (asset_id,))
        for c in fp.get("cells") or []:
            try:
                x, y, tn = c
            except (TypeError, ValueError):
                continue
            tid = type_ids.get(("cell", str(tn).lower()))
            if not tid or not (0 <= x < width and 0 <= y < height):
                report["skipped"].append({"at": f"{at}#floorplan",
                                          "reason": f"cell {c!r} skipped"})
                continue
            cur.execute("""INSERT INTO floorplan_cells (asset_id, x, y, type_id)
                           VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                        (asset_id, x, y, tid))
        for e in fp.get("edges") or []:
            try:
                x1, y1, x2, y2, tn = e
            except (TypeError, ValueError):
                continue
            if (x1, y1) > (x2, y2):
                x1, y1, x2, y2 = x2, y2, x1, y1
            tid = type_ids.get(("edge", str(tn).lower()))
            if not tid or abs(x1 - x2) + abs(y1 - y2) != 1 \
                    or not (0 <= x1 < width and 0 <= y1 < height
                            and 0 <= x2 < width and 0 <= y2 < height):
                report["skipped"].append({"at": f"{at}#floorplan",
                                          "reason": f"edge {e!r} skipped"})
                continue
            cur.execute("""INSERT INTO floorplan_edges
                               (asset_id, x1, y1, x2, y2, type_id)
                           VALUES (%s, %s, %s, %s, %s, %s)
                           ON CONFLICT DO NOTHING""",
                        (asset_id, x1, y1, x2, y2, tid))
        cover: dict = {}
        for p in fp.get("placements") or []:
            tid = type_ids.get(("overlay", str(p.get("type")).lower()))
            x, y = p.get("x"), p.get("y")
            w, h = p.get("w", 1), p.get("h", 1)
            if not tid or p.get("mode") not in floorplans.MODES \
                    or not all(isinstance(v, int) for v in (x, y, w, h)) \
                    or w < 1 or h < 1 \
                    or x < 0 or y < 0 or x + w > width or y + h > height:
                report["skipped"].append({"at": f"{at}#floorplan",
                                          "reason": f"placement {p!r} skipped"})
                continue
            overflow = any(cover.get((xx, yy), 0) + 1 > floorplans.MAX_OVERLAYS
                           for yy in range(y, y + h) for xx in range(x, x + w))
            if overflow:
                report["skipped"].append(
                    {"at": f"{at}#floorplan",
                     "reason": f"placement {p.get('type')} exceeds the per-cell cap"})
                continue
            for yy in range(y, y + h):
                for xx in range(x, x + w):
                    cover[(xx, yy)] = cover.get((xx, yy), 0) + 1
            cur.execute("""INSERT INTO floorplan_placements
                               (asset_id, type_id, x, y, w, h, mode, sort_order)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                           ON CONFLICT DO NOTHING""",
                        (asset_id, tid, x, y, w, h, p.get("mode"),
                         p.get("sort_order") or 0))
        cur.execute("DELETE FROM floorplan_portals WHERE asset_id = %s", (asset_id,))
        for p in fp.get("portals") or []:
            name = floorplans.normalize_label(p.get("name"))
            x, y = p.get("x"), p.get("y")
            if floorplans.label_errors(name) \
                    or not isinstance(x, int) or not isinstance(y, int) \
                    or not (0 <= x < width and 0 <= y < height):
                report["skipped"].append({"at": f"{at}#floorplan",
                                          "reason": f"portal {p.get('name')!r} skipped"})
                continue
            cur.execute("""SELECT 1 FROM floorplan_portals
                           WHERE lower(name) = lower(%s)""", (name,))
            if cur.fetchone():
                report["skipped"].append(
                    {"at": f"{at}#floorplan",
                     "reason": f"portal name '{name}' already exists, skipped"})
                continue
            cur.execute("""INSERT INTO floorplan_portals
                               (asset_id, name, label, x, y)
                           VALUES (%s, %s, %s, %s, %s)""",
                        (asset_id, name, p.get("label") or "", x, y))
            if p.get("link"):
                report.setdefault("portal_links_pending", []).append(
                    [name, p["link"], p.get("color")])
        # spawns (§59): pre-033 mirrors carry one [x, y]; entries resolve in
        # the final pass (adoption order, like linked assets)
        cur.execute("DELETE FROM floorplan_spawns WHERE asset_id = %s", (asset_id,))
        spawns = fp.get("spawns")
        if spawns is None:
            old = fp.get("spawn")
            spawns = ([{"tag": "player", "x": old[0], "y": old[1]}]
                      if isinstance(old, (list, tuple)) and len(old) == 2 else [])
        seen_tags: set[str] = set()
        for i, sp in enumerate(spawns if isinstance(spawns, list) else []):
            if not isinstance(sp, dict):
                continue
            tag = floorplans.normalize_label(sp.get("tag"))
            x, y = sp.get("x"), sp.get("y")
            trig = sp.get("trigger") if isinstance(sp.get("trigger"), dict) else {}
            if floorplans.label_errors(tag) or tag.lower() in seen_tags \
                    or not isinstance(x, int) or not isinstance(y, int) \
                    or not (0 <= x < width and 0 <= y < height):
                report["skipped"].append(
                    {"at": f"{at}#floorplan",
                     "reason": f"spawn {sp.get('tag')!r} skipped"})
                continue
            seen_tags.add(tag.lower())
            mech = sp.get("mechanism")
            mech = mech if isinstance(mech, dict) else {"segments": []}
            try:
                count = max(1, int(sp.get("count", 1)))
                max_active = max(0, int(sp.get("max_active", 0)))
                cooldown = max(0, int(sp.get("cooldown", 0)))
            except (TypeError, ValueError):
                count, max_active, cooldown = 1, 0, 0
            cur.execute(
                """INSERT INTO floorplan_spawns
                       (asset_id, tag, x, y, trigger_kind, trigger_key,
                        spawn_count, max_active, cooldown_sec, mechanism,
                        sort_order)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING id::text""",
                (asset_id, tag, x, y, str(trig.get("kind") or "on_load")[:64],
                 str(trig.get("key") or "")[:200], count, max_active, cooldown,
                 Json(mech), i * 1000))
            sid = cur.fetchone()[0]
            for j, e in enumerate(sp.get("entries") or []):
                if not isinstance(e, dict):
                    continue
                tgt = e.get("target") if isinstance(e.get("target"), dict) else {}
                path = tgt.get("obj_path")
                try:
                    weight = max(1, int(e.get("weight", 100)))
                except (TypeError, ValueError):
                    weight = 100
                if not isinstance(path, str) or not path:
                    report["skipped"].append(
                        {"at": f"{at}#floorplan",
                         "reason": f"spawn entry {e!r} skipped"})
                    continue
                report.setdefault("spawn_entries_pending", []).append(
                    [sid, path, weight, j * 1000])


def rebuild_subtab(entry: dict, report: dict) -> None:
    """One subtab folder → one transaction. Raises to abort only that folder."""
    counts = {k: 0 for k in ("tabs_created", "subtabs_created", "subtabs_updated",
                             "assets_created", "assets_updated", "files_created",
                             "files_updated", "capabilities_created",
                             "capabilities_updated", "types_created",
                             "floorplan_types_created", "floorplans_created")}
    at = f"{entry['tab']}/{entry['subtab']}"
    inferred = entry["manifest"] is None
    data = entry["manifest"] or _infer_payload(entry["tab"], entry["subtab"])
    if inferred:
        report["inferred_subtabs"].append(at)

    # manifest-vs-folder trust: folder names ARE the identity (§3); a manifest
    # claiming other names is reported, then normalized to the folders
    if data.get("tab") != entry["tab"] or data.get("subtab") != entry["subtab"]:
        report["renamed_mirrors"].append(
            {"at": at, "claims": f"{data.get('tab')}/{data.get('subtab')}"})
        data = {**data, "tab": entry["tab"], "subtab": entry["subtab"]}

    assets = []
    for a in data.get("assets") or []:
        if _bad_name(a.get("name"), "asset"):
            report["skipped"].append(
                {"at": f"{at}/{a.get('name')!r}", "reason": "asset name fails validation"})
            continue
        assets.append(a)
    kind_hint = data.get("kind") or "image"

    with db.get_conn() as conn:
        with conn.cursor() as cur:
            tx = _Tx(cur)
            tab_id = tx.upsert_tab(entry["tab"], kind_hint, counts)
            cur.execute("SELECT 1 FROM tabs WHERE id = %s FOR UPDATE", (tab_id,))
            sub_id = tx.upsert_subtab(tab_id, {**data, "assets": assets},
                                      counts, trusted=not inferred)
            type_ids = {}
            for tdef in data.get("types") or []:
                if _bad_type_name(tdef.get("name")):
                    report["skipped"].append(
                        {"at": f"{at}#{tdef.get('name')!r}",
                         "reason": "capability type name fails validation"})
                    continue
                type_ids[tdef["name"]] = tx.ensure_type(tdef, sub_id, counts)

            for a in assets:
                keep_files = []
                for f in a.get("files") or []:
                    rel = f.get("path") or ""
                    try:
                        exists = bool(rel) and fsstore.resolve(rel).is_file()
                    except ValueError:
                        exists = False
                    if rel and not exists:
                        report["skipped"].append(
                            {"at": f"{at}/{a['name']}",
                             "reason": f"file row skipped, bytes gone: {rel}"})
                    elif rel:
                        keep_files.append(f)
                aid = tx.upsert_asset(sub_id, a, counts, trusted=not inferred)
                for f in keep_files:
                    try:
                        tx.upsert_file(aid, f, counts)
                    except (FileExistsError, ValueError) as exc:
                        _quarantine(f["path"], report, f"file placement conflict: {exc}")
                tx.upsert_caps(aid, a.get("capabilities") or [], type_ids,
                               counts, report, f"{at}/{a['name']}")
                if a.get("floorplan"):
                    tx.upsert_floorplan(aid, a["floorplan"], counts, report,
                                        f"{at}/{a['name']}")

    report["subtabs"].append({"at": at,
                              "counts": {k: v for k, v in counts.items() if v},
                              "mode": "manifest" if entry["manifest"] else "inferred"})
    if manifests.sync_subtab(sub_id):
        report["mirrors_resynced"] += 1


def _orphan_subtabs(scanned: set, purge: bool) -> list[dict]:
    """DB subtabs with no library folder — reported, purged only on request."""
    out = []
    with db.get_conn() as conn:
        with db.dict_cursor(conn) as cur:
            cur.execute("""SELECT s.id::text AS id, t.name AS tab, s.name AS subtab
                           FROM subtabs s JOIN tabs t ON t.id = s.tab_id""")
            rows = cur.fetchall()
        changed = False
        with conn.cursor() as cur:
            for r in rows:
                if (r["tab"], r["subtab"]) in scanned:
                    continue
                entry = dict(r)
                if purge:
                    cur.execute(
                        """DELETE FROM capability_values WHERE type_id IN
                           (SELECT id FROM capability_types
                            WHERE owner_subtab_id = %s)""", (r["id"],))
                    cur.execute("DELETE FROM subtabs WHERE id = %s", (r["id"],))
                    entry["purged"] = True
                    changed = True
                out.append(entry)
        if changed:
            conn.commit()
    return out


def _repair_refs() -> int:
    """Last pass (PLAN §22 + §30): file_path and obj_path locators
    deferred by adoption order resolve once every row exists; the touched
    subtabs re-sync their mirrors so rebuild byte-equality keeps holding.
    Spawn mechanisms are the second payload carrier (§59)."""
    fixed = 0
    subs: list[str] = []
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT path, id::text FROM files")
            ids = dict(cur.fetchall())
            oids = _obj_id_map(cur)
            cur.execute("""SELECT id::text, payload FROM capability_values
                           WHERE payload::text LIKE '%"file_path"%'
                              OR payload::text LIKE '%"obj_path"%'""")
            vids = []
            for vid, payload in cur.fetchall():
                swapped = refs.paths_to_ids(payload, ids)
                swapped = refs.obj_paths_to_ids(swapped, oids)
                if swapped != payload:
                    cur.execute("""UPDATE capability_values
                                          SET payload = %s::jsonb, updated_at = now()
                                   WHERE id = %s""", (Json(swapped), vid))
                    vids.append(vid)
                    fixed += 1
            cur.execute("""SELECT id::text, mechanism FROM floorplan_spawns
                           WHERE mechanism::text LIKE '%"file_path"%'
                              OR mechanism::text LIKE '%"obj_path"%'""")
            sids = []
            for sid, mech in cur.fetchall():
                swapped = refs.paths_to_ids(mech, ids)
                swapped = refs.obj_paths_to_ids(swapped, oids)
                if swapped != mech:
                    cur.execute("""UPDATE floorplan_spawns
                                          SET mechanism = %s::jsonb,
                                              updated_at = now()
                                   WHERE id = %s""", (Json(swapped), sid))
                    sids.append(sid)
                    fixed += 1
            if vids:
                cur.execute("""SELECT DISTINCT a.subtab_id::text FROM assets a
                               JOIN capability_values cv ON cv.asset_id = a.id
                               WHERE cv.id::text = ANY(%s)""", (vids,))
                subs += [r[0] for r in cur.fetchall()]
            if sids:
                cur.execute("""SELECT DISTINCT a.subtab_id::text
                               FROM floorplan_spawns sp
                               JOIN assets a ON a.id = sp.asset_id
                               WHERE sp.id::text = ANY(%s)""", (sids,))
                subs += [r[0] for r in cur.fetchall()]
    if subs:
        manifests.sync_subtabs(subs)
    return fixed


def _repair_spawn_entries(report: dict) -> int:
    """Spawn pool targets deferred until every mirror is adopted: obj_path
    depth names the kind, so each pending row resolves to exactly one FK."""
    pending = report.pop("spawn_entries_pending", [])
    if not pending:
        return 0
    made, touched = 0, []
    with db.get_conn() as conn, conn.cursor() as cur:
        omap = _obj_id_map(cur)
        for sid, path, weight, sort in pending:
            oid = omap.get(path)
            if not oid:
                report.setdefault("spawn_targets_unresolved", []).append(path)
                continue
            col = ("tab_id", "subtab_id", "asset_id")[min(path.count("/"), 2)]
            cur.execute(
                f"""INSERT INTO floorplan_spawn_entries
                        (spawn_id, {col}, weight, sort_order)
                    SELECT %s, %s, %s, %s
                     WHERE NOT EXISTS (SELECT 1 FROM floorplan_spawn_entries
                                        WHERE spawn_id = %s AND {col} = %s)""",
                (sid, oid, weight, sort, sid, oid))
            if cur.rowcount:
                made += 1
                touched.append(sid)
        subs = []
        if touched:
            cur.execute("""SELECT DISTINCT a.subtab_id::text
                           FROM floorplan_spawns sp
                           JOIN assets a ON a.id = sp.asset_id
                           WHERE sp.id::text = ANY(%s)""", (touched,))
            subs = [r[0] for r in cur.fetchall()]
    if subs:
        manifests.sync_subtabs(subs)
    return made


def _repair_floorplan_links(report: dict) -> int:
    """Deferred linked-asset ids for floorplan object types: adoption order
    means a target subtab may not exist yet while its mirror is read. The
    repaired subtabs re-sync afterwards (their mirror embeds the link path,
    and rebuild byte-equality is a promise)."""
    pending = report.pop("floorplan_links_pending", [])
    if not pending:
        return 0
    fixed, tids = 0, []
    with db.get_conn() as conn, conn.cursor() as cur:
        omap = _obj_id_map(cur)
        for tid, path in pending:
            oid = omap.get(path)
            if not oid:
                report.setdefault("floorplan_links_unresolved", []).append(path)
                continue
            cur.execute("""UPDATE floorplan_object_types SET linked_asset_id = %s
                           WHERE id = %s AND linked_asset_id IS NULL""", (oid, tid))
            if cur.rowcount:
                fixed += cur.rowcount
                tids.append(tid)
        subs = []
        if tids:
            cur.execute("""SELECT DISTINCT a.subtab_id::text
                           FROM floorplan_asset_types fat
                           JOIN assets a ON a.id = fat.asset_id
                           WHERE fat.type_id::text = ANY(%s)""", (tids,))
            subs = [r[0] for r in cur.fetchall()]
    if subs:
        manifests.sync_subtabs(subs)
    return fixed


def _repair_portal_links(report: dict) -> int:
    """Portal pairs deferred until every mirror is adopted: names are unique
    library-wide, so each pending [name, partner, color] resolves directly.
    Both ends queue the same pair; the second insert is skipped."""
    pending = report.pop("portal_links_pending", [])
    if not pending:
        return 0
    made, touched = 0, []
    with db.get_conn() as conn, conn.cursor() as cur:
        for name, partner, color in pending:
            cur.execute("""SELECT id::text FROM floorplan_portals
                           WHERE lower(name) = lower(%s)
                              OR lower(name) = lower(%s)""", (name, partner))
            rows = [r[0] for r in cur.fetchall()]
            if len(rows) != 2:
                report.setdefault("portal_links_unresolved", []).append(
                    f"{name} <-> {partner}")
                continue
            a, b = sorted(rows)
            cur.execute("""SELECT 1 FROM floorplan_portal_links
                           WHERE a_id = ANY(%s::uuid[]) OR b_id = ANY(%s::uuid[])""",
                        ([a, b], [a, b]))
            if cur.fetchone():
                continue
            col = color if isinstance(color, str) and not floorplans.color_errors(color) \
                else floorplans.PORTAL_DEFAULT_COLOR
            cur.execute("""INSERT INTO floorplan_portal_links (a_id, b_id, color)
                           VALUES (%s, %s, %s) ON CONFLICT DO NOTHING""", (a, b, col))
            made += cur.rowcount
            touched += [a, b]
        subs = []
        if touched:
            cur.execute("""SELECT DISTINCT s.id::text FROM floorplan_portals p
                           JOIN assets a ON a.id = p.asset_id
                           JOIN subtabs s ON s.id = a.subtab_id
                           WHERE p.id::text = ANY(%s)""", (touched,))
            subs = [r[0] for r in cur.fetchall()]
    if subs:
        manifests.sync_subtabs(subs)
    return made


def run_rebuild(purge_orphans: bool = False, heartbeat=None) -> tuple[bool, str, dict]:
    """Full disk → DB adoption. The rebuild job's entry point."""
    started = time.time()
    entries = discover_subtabs()
    report = {"subtabs": [], "skipped": [], "quarantined": [],
              "renamed_mirrors": [], "inferred_subtabs": [],
              "manifest_problems": [], "mirrors_resynced": 0,
              "orphan_subtabs": [], "failures": []}
    scanned = set()
    for e in entries:
        if e.get("scope") == "tab":
            rel = f"{e['tab']}/"
            report["manifest_problems"].append({"at": rel, "reason": e["problem"]})
            _quarantine(rel, report, e["problem"])
            continue
        if e.get("scope") == "subtab":
            rel = f"{e['tab']}/{e['subtab']}/"
            report["manifest_problems"].append({"at": rel, "reason": e["problem"]})
            _quarantine(rel, report, e["problem"])
            continue
        scanned.add((e["tab"], e["subtab"]))
        if e["problem"]:
            # unreadable manifest: quarantine just the mirror, rebuild the
            # folder by structure inference
            rel = f"{e['tab']}/{e['subtab']}/manifest.json"
            report["manifest_problems"].append({"at": rel, "reason": e["problem"]})
            _quarantine(rel, report, e["problem"])
            e = {**e, "manifest": None}
        try:
            rebuild_subtab(e, report)
        except Exception as exc:
            log.exception("rebuild of %s/%s failed", e["tab"], e["subtab"])
            report["failures"].append({"at": f"{e['tab']}/{e['subtab']}",
                                       "error": str(exc)[:400]})
        if heartbeat:
            heartbeat()
    report["orphan_subtabs"] = _orphan_subtabs(scanned, purge_orphans)
    report["refs_repaired"] = _repair_refs()
    report["floorplan_links_repaired"] = _repair_floorplan_links(report)
    report["portal_links_repaired"] = _repair_portal_links(report)
    report["spawn_entries_repaired"] = _repair_spawn_entries(report)
    ok = not report["failures"]
    logline = (f"adopted {len(report['subtabs'])} subtab(s) "
               f"({len(report['inferred_subtabs'])} by folder inference), "
               f"re-synced {report['mirrors_resynced']} mirror(s), "
               f"skipped {len(report['skipped'])} offender entry/entries, "
               f"quarantined {len(report['quarantined'])} file(s), "
               f"{len(report['orphan_subtabs'])} orphan subtab(s) "
               f"{'purged' if purge_orphans else 'reported'}, "
               f"{len(report['failures'])} folder(s) failed")
    report["seconds"] = round(time.time() - started, 1)
    return ok, logline, report

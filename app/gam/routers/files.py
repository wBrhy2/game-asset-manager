"""/api files: upload (multipart), transform, raw serving, approve, delete,
version archives (PLAN §31). Upload ordering is contractual — see uploads.py."""
import re

import psycopg2
from fastapi import APIRouter, Form, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import auth, db, fsstore, manifests, scopes, uploads
from ..deps import Conflict, Invalid

router = APIRouter()

LABEL_RE = re.compile(r"^v(\d+)$")

ROW_COLS = """id, asset_id, role, ordinal, path, original_path, ext,
              width, height, bytes, sha256, approved, approved_by,
              source_value_id"""


def _ctx_for_asset(cur, asset_id: str) -> dict | None:
    cur.execute(
        """SELECT a.id, a.name, s.name AS subtab, t.name AS tab, s.config
           FROM assets a JOIN subtabs s ON s.id = a.subtab_id
           JOIN tabs t ON t.id = s.tab_id WHERE a.id = %s""",
        (asset_id,),
    )
    r = cur.fetchone()
    if not r:
        return None
    return {"id": r[0], "name": r[1], "subtab": r[2], "tab": r[3],
            "config": r[4] or {}}


def _file_rows(where: str, params: tuple) -> list[dict]:
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(f"SELECT {ROW_COLS} FROM files WHERE {where} ORDER BY role, ordinal", params)
        return [dict(r) for r in cur.fetchall()]


@router.get("/api/assets/{asset_id}/files")
def list_files(asset_id: str, request: Request):
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "view")
    return _file_rows("asset_id = %s", (asset_id,))


@router.get("/api/files")
def search_files(request: Request, q: str = "", role: str = "", limit: int = 40):
    """Library-wide file search for file_ref pickers (PLAN §22). Returns
    labelled rows: 'tab / subtab / asset · role · filename'. §41: scoped
    accounts only see files under their tabs."""
    limit = max(1, min(int(limit or 40), 100))
    where, params = ["1=1"], []
    visible = scopes.visible_tab_ids(auth.current_user(request))
    if visible is not None:
        where.append("t.id::text = ANY(%s)")
        params.append(list(visible))
    if q:
        where.append("""(lower(a.name) LIKE %s OR lower(s.name) LIKE %s
                         OR lower(t.name) LIKE %s OR lower(f.path) LIKE %s)""")
        like = f"%{q.strip().lower()}%"
        params += [like, like, like, like]
    if role:
        where.append("f.role = %s")
        params.append(role)
    else:
        where.append("f.role <> 'preview'")  # previews are disposable noise
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(
            f"""SELECT f.id, f.role, f.path, f.width, f.height,
                       a.id AS asset_id, a.name AS asset,
                       s.name AS subtab, t.name AS tab,
                       t.name || ' / ' || s.name || ' / ' || a.name
                         || ' · ' || f.role || ' · '
                         || (regexp_split_to_array(f.path, '/'))[
                              array_length(regexp_split_to_array(f.path, '/'), 1)]
                         AS label
                FROM files f
                JOIN assets a ON a.id = f.asset_id
                JOIN subtabs s ON s.id = a.subtab_id
                JOIN tabs t ON t.id = s.tab_id
                WHERE {' AND '.join(where)}
                ORDER BY a.name, f.role, f.ordinal
                LIMIT %s""",
            (*params, limit),
        )
        return [dict(r) for r in cur.fetchall()]


@router.get("/api/files/{file_id}")
def get_file(file_id: str, request: Request):
    """Single labelled file row (picker re-displays a stored reference)."""
    scopes.require_request(request, scopes.tab_of_file(file_id), "view")
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(
            """SELECT f.id, f.asset_id, f.role, f.path, f.original_path, f.ext,
                      f.width, f.height, f.bytes, f.sha256, f.approved,
                      f.approved_by, f.ordinal, f.source_value_id,
                      a.name AS asset, s.name AS subtab, t.name AS tab,
                      t.name || ' / ' || s.name || ' / ' || a.name
                        || ' · ' || f.role || ' · '
                        || (regexp_split_to_array(f.path, '/'))[
                             array_length(regexp_split_to_array(f.path, '/'), 1)]
                        AS label
               FROM files f
               JOIN assets a ON a.id = f.asset_id
               JOIN subtabs s ON s.id = a.subtab_id
               JOIN tabs t ON t.id = s.tab_id
               WHERE f.id::text = %s""",
            (file_id,))
        row = cur.fetchone()
    if not row:
        raise Conflict("file not found")
    return dict(row)


@router.post("/api/assets/{asset_id}/files", status_code=201)
async def upload_file(request: Request, asset_id: str,
                      file: UploadFile = Form(...), role: str = Form("reference")):
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    if role not in ("reference", "final"):
        raise Invalid([{"field": "role", "code": "bad_role",
                        "message": "upload role must be reference or final"}])
    data = await file.read()
    if len(data) > 25 * 1024 * 1024:
        raise Invalid([{"field": "file", "code": "too_large", "message": "max 25 MB per upload"}])
    if not data:
        raise Invalid([{"field": "file", "code": "empty", "message": "empty upload"}])

    row = None
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM assets WHERE id = %s FOR UPDATE", (asset_id,))
            if not cur.fetchone():
                raise Conflict("asset not found")
            ctx = _ctx_for_asset(cur, asset_id)
            retire: tuple = ()
            existing_id = None
            if role == "final":
                cur.execute(
                    """SELECT id, original_path FROM files
                       WHERE asset_id = %s AND role = 'final' AND ordinal = 1""",
                    (asset_id,))
                ex = cur.fetchone()
                if ex:
                    existing_id = str(ex[0])
                    retire = (ex[1],) if ex[1] else ()  # legacy archive name (§31)
                ctx["next_ordinal"] = 1
            else:
                cur.execute("SELECT COALESCE(MAX(ordinal), 0) + 1 FROM files WHERE asset_id = %s AND role = 'reference'",
                            (asset_id,))
                ctx["next_ordinal"] = int(cur.fetchone()[0])
            policy = ctx["config"].get("process_policy", {})
            try:
                fields = uploads.save_upload(ctx, role, data, file.filename or "upload",
                                             file.content_type or "", policy, retire=retire)
            except uploads.UploadError as e:
                raise Invalid([{"field": "file", "code": e.code, "message": e.message}])

            try:
                if existing_id:
                    cur.execute(
                        """UPDATE files SET path=%s, original_path=%s, ext=%s, width=%s,
                                  height=%s, bytes=%s, sha256=%s, approved=false,
                                  approved_by=NULL, updated_at=now()
                           WHERE id=%s""",
                        (fields["path"], fields["original_path"], fields["ext"], fields["width"],
                         fields["height"], fields["bytes"], fields["sha256"], existing_id),
                    )
                    cur.execute(f"SELECT {ROW_COLS} FROM files WHERE id = %s", (existing_id,))
                    cols = [d.name for d in cur.description]
                    row = dict(zip(cols, cur.fetchone()))
                else:
                    cur.execute(
                        f"""INSERT INTO files (asset_id, role, ordinal, path, original_path, ext,
                                      width, height, bytes, sha256)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            RETURNING {ROW_COLS}""",
                        (asset_id, role, fields["ordinal"], fields["path"], fields["original_path"],
                         fields["ext"], fields["width"], fields["height"], fields["bytes"], fields["sha256"]),
                    )
                    cols = [d.name for d in cur.description]
                    row = dict(zip(cols, cur.fetchone()))
            except psycopg2.errors.UniqueViolation:
                uploads.undo_replacement(fields["archived"],
                                         [p for p in (fields["path"], fields["original_path"]) if p])
                raise Conflict("file slot raced; retry the upload")
            except Exception:
                uploads.undo_replacement(fields["archived"],
                                         [p for p in (fields["path"], fields["original_path"]) if p])
                raise
    manifests.sync_for_asset(asset_id)
    return row


class TransformBody(BaseModel):
    op: str


@router.post("/api/files/{file_id}/transform")
def transform_file(file_id: str, body: TransformBody, request: Request):
    scopes.require_request(request, scopes.tab_of_file(file_id), "edit")
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM files WHERE id = %s FOR UPDATE", (file_id,))
            cur.execute(f"SELECT {ROW_COLS} FROM files WHERE id = %s", (file_id,))
            row = cur.fetchone()
            if not row:
                raise Conflict("file not found")
            cols = [d.name for d in cur.description]
            fr = dict(zip(cols, row))
            ctx = _ctx_for_asset(cur, fr["asset_id"])
            policy = (ctx["config"] if ctx else {}).get("process_policy", {})
            try:
                if body.op == "reset":
                    stats = uploads.reset_from_original(fr, policy)
                else:
                    stats = uploads.transform(fr["path"], body.op, policy)
            except uploads.UploadError as e:
                raise Invalid([{"field": "op", "code": e.code, "message": e.message}])
            cur.execute(
                """UPDATE files SET width=%s, height=%s, bytes=%s, sha256=%s, updated_at=now()
                   WHERE id=%s""",
                (stats["width"], stats["height"], stats["bytes"], stats["sha256"], file_id))
            fr.update(stats)
    manifests.sync_for_asset(fr["asset_id"])
    return fr


class FilePatch(BaseModel):
    approved: bool | None = None
    ordinal: int | None = None


@router.patch("/api/files/{file_id}")
def patch_file(file_id: str, body: FilePatch, request: Request):
    scopes.require_request(request, scopes.tab_of_file(file_id), "view")
    if body.ordinal is not None:   # reordering is a content edit
        auth.require(request, "files.write")
        scopes.require_request(request, scopes.tab_of_file(file_id), "edit")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT approved FROM files WHERE id = %s", (file_id,))
        cur_approved = cur.fetchone()
        if body.approved is not None:
            # §41: reviewing is its own permission and record; flipping it
            # either way demands review.approve and stamps the username.
            if cur_approved is None:
                raise Conflict("file not found")
            if body.approved != cur_approved[0]:
                auth.require(request, "review.approve")
                who = auth.current_user(request)["username"]
                cur.execute(
                    """UPDATE files SET approved = %s, approved_by = %s,
                              updated_at = now() WHERE id = %s""",
                    (body.approved, who if body.approved else None, file_id))
        if body.ordinal is not None:
            cur.execute(
                """UPDATE files SET ordinal = -ordinal, updated_at = now()
                   WHERE asset_id = (SELECT asset_id FROM files WHERE id = %s) AND role = 'reference'""",
                (file_id,))
            cur.execute("UPDATE files SET ordinal = %s, updated_at = now() WHERE id = %s",
                        (body.ordinal, file_id))
            cur.execute(
                """UPDATE files SET ordinal = ABS(ordinal), updated_at = now()
                   WHERE asset_id = (SELECT asset_id FROM files WHERE id = %s) AND role = 'reference'""",
                (file_id,))
        cur.execute(f"SELECT {ROW_COLS} FROM files WHERE id = %s", (file_id,))
        cols = [d.name for d in cur.description]
        row = cur.fetchone()
        if not row:
            raise Conflict("file not found")
    manifests.sync_for_asset(row[1])  # asset_id
    return dict(zip(cols, row))


@router.delete("/api/files/{file_id}")
def delete_file(file_id: str, request: Request):
    """Working copy + archived original go to library/.deleted/, never vanish.
    For a final slot its -vN replacement archives follow them (§31): a row
    deletion is the one destructive action, so it takes the trail with it."""
    scopes.require_request(request, scopes.tab_of_file(file_id), "edit")
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM files WHERE id = %s FOR UPDATE", (file_id,))
            cur.execute(f"SELECT {ROW_COLS} FROM files WHERE id = %s", (file_id,))
            cols = [d.name for d in cur.description]
            row = cur.fetchone()
            if not row:
                raise Conflict("file not found")
            fr = dict(zip(cols, row))
            ctx = _ctx_for_asset(cur, fr["asset_id"])
            cur.execute("SELECT path, original_path FROM files WHERE id <> %s", (file_id,))
            exclude = {x for r in cur.fetchall() for x in r if x}
            cur.execute("DELETE FROM files WHERE id = %s", (file_id,))
    paths = [fsstore.resolve(fr["path"])]
    if fr["original_path"]:
        paths.append(fsstore.resolve(fr["original_path"]))
    if fr["role"] == "final" and ctx:
        for e in uploads.slot_versions(ctx["tab"], ctx["subtab"], ctx["name"],
                                       exclude=exclude):
            paths.extend(fsstore.resolve(rel) for rel in
                         (e["path"], e["original_path"]) if rel)
    trashed = fsstore.trash_paths(paths, f"file-{file_id[:8]}")
    manifests.sync_for_asset(fr["asset_id"])
    return {"ok": True, "library_trashed_to": str(trashed) if trashed else None}


@router.get("/api/files/{file_id}/raw")
def raw_file(file_id: str, request: Request):
    scopes.require_request(request, scopes.tab_of_file(file_id), "view")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT path, sha256, ext FROM files WHERE id = %s", (file_id,))
        row = cur.fetchone()
    if not row:
        raise Conflict("file not found")
    path, sha, ext = row
    p = fsstore.resolve(path)
    if not p.is_file():
        raise Conflict("file row points at a missing path on disk")
    return FileResponse(p, media_type=f"image/{'jpeg' if ext == 'jpg' else ext}",
                        headers={"etag": f'"{sha}"', "cache-control": "private, max-age=3600"})


# --------------------------------------------------- version archives (§31)
def _slot_versions(cur, fr: dict) -> list[dict]:
    """Disk scan of one final slot's -vN siblings, excluding paths tracked
    by other rows (an asset named `<x>-v1` owns its own finals file)."""
    ctx = _ctx_for_asset(cur, fr["asset_id"])
    cur.execute("SELECT path, original_path FROM files WHERE id <> %s", (fr["id"],))
    exclude = {x for r in cur.fetchall() for x in r if x}
    return uploads.slot_versions(ctx["tab"], ctx["subtab"], ctx["name"], exclude=exclude)


def _final_row(file_id: str):
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""SELECT id, asset_id, role, path, original_path, ext,
                           width, height, bytes, sha256, approved, ordinal,
                           source_value_id
                    FROM files WHERE id::text = %s""", (file_id,))
            row = cur.fetchone()
    if not row:
        raise Conflict("file not found")
    keys = ("id", "asset_id", "role", "path", "original_path", "ext", "width",
            "height", "bytes", "sha256", "approved", "ordinal", "source_value_id")
    fr = dict(zip(keys, row))
    fr["id"] = str(fr["id"])
    fr["asset_id"] = str(fr["asset_id"])
    if fr["role"] != "final":
        raise Conflict("version archives exist only for final files")
    return fr


@router.get("/api/files/{file_id}/versions")
def list_versions(file_id: str, request: Request):
    """The slot's work-progress archive on disk (no DB rows by design):
    [{n, label, path, original_path, bytes, mtime}] oldest first."""
    scopes.require_request(request, scopes.tab_of_file(file_id), "view")
    fr = _final_row(file_id)
    with db.get_conn() as conn, conn.cursor() as cur:
        return _slot_versions(cur, fr)


def _version_entry(file_id: str, label: str) -> tuple[dict, list[dict]]:
    if not LABEL_RE.match(label):
        raise Invalid([{"field": "label", "code": "bad_label",
                        "message": "version label must look like v1, v2, ..."}])
    fr = _final_row(file_id)
    with db.get_conn() as conn, conn.cursor() as cur:
        versions = _slot_versions(cur, fr)
    entry = next((e for e in versions if e["label"] == label), None)
    if entry is None:
        raise Conflict(f"no archived version {label} for this file")
    return fr, entry


@router.get("/api/files/{file_id}/versions/{label}/raw")
def version_raw(file_id: str, label: str, request: Request):
    """Serve archived bytes (working copy preferred, original as fallback)."""
    scopes.require_request(request, scopes.tab_of_file(file_id), "view")
    _fr, entry = _version_entry(file_id, label)
    rel = entry["path"] or entry["original_path"]
    p = fsstore.resolve(rel)
    if not p.is_file():
        raise Conflict("archived version bytes are gone")
    ext = p.suffix.lstrip(".").lower()
    return FileResponse(p, media_type=f"image/{'jpeg' if ext == 'jpg' else ext}",
                        headers={"cache-control": "private, max-age=86400"})


@router.post("/api/files/{file_id}/versions/{label}/restore")
def version_restore(file_id: str, label: str, request: Request):
    """Make an archived version current: the present content is version-
    archived first (the trail keeps growing, §31), then the archive's bytes
    are copied to the canonical paths — every version stays on disk."""
    scopes.require_request(request, scopes.tab_of_file(file_id), "edit")
    fr, entry = _version_entry(file_id, label)
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM files WHERE id = %s FOR UPDATE", (file_id,))
            cur.execute("SELECT 1 FROM assets WHERE id = %s FOR UPDATE", (fr["asset_id"],))
            ctx = _ctx_for_asset(cur, fr["asset_id"])
            try:
                fields = uploads.restore_version(ctx["tab"], ctx["subtab"],
                                                 ctx["name"], entry)
            except uploads.UploadError as e:
                raise Invalid([{"field": "version", "code": e.code, "message": e.message}])
            try:
                cur.execute(
                    """UPDATE files SET path=%s, original_path=%s, ext=%s, width=%s,
                              height=%s, bytes=%s, sha256=%s, approved=false,
                              approved_by=NULL, updated_at=now()
                       WHERE id=%s""",
                    (fields["path"], fields["original_path"], fields["ext"], fields["width"],
                     fields["height"], fields["bytes"], fields["sha256"], file_id))
                cur.execute(f"SELECT {ROW_COLS} FROM files WHERE id = %s", (file_id,))
                cols = [d.name for d in cur.description]
                row = dict(zip(cols, cur.fetchone()))
            except Exception:
                uploads.undo_replacement(fields["archived"],
                                         [p for p in (fields["path"], fields["original_path"]) if p])
                raise
    manifests.sync_for_asset(fr["asset_id"])
    return row

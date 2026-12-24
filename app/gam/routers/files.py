"""/api files: upload (multipart), transform, raw serving, approve, delete,
editable sources, version archives (PLAN §31/§53). Upload ordering is
contractual - see uploads.py."""
import re

import psycopg2
from fastapi import APIRouter, Form, Request, UploadFile
from fastapi.responses import FileResponse, Response
from psycopg2.extras import Json
from pydantic import BaseModel

from .. import (approvals, auth, db, fsstore, manifests, retention, scopes,
                sources, uploads)
from ..deps import Conflict, Invalid

router = APIRouter()

LABEL_RE = re.compile(r"^v(\d+)$")


ROW_COLS = """id, asset_id, role, ordinal, path, original_path, ext,
              width, height, bytes, sha256, approved, approved_by,
              source_value_id"""


def _ctx_for_asset(cur, asset_id: str) -> dict | None:
    cur.execute(
        """SELECT a.id, a.name, s.name AS subtab, t.name AS tab, s.config,
                  a.source_path
           FROM assets a JOIN subtabs s ON s.id = a.subtab_id
           JOIN tabs t ON t.id = s.tab_id WHERE a.id = %s""",
        (asset_id,),
    )
    r = cur.fetchone()
    if not r:
        return None
    return {"id": r[0], "name": r[1], "subtab": r[2], "tab": r[3],
            "config": r[4] or {}, "source_path": r[5]}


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
                      file: UploadFile | None = Form(None),
                      role: str = Form("reference"),
                      source: str | None = Form(None),
                      source_file: UploadFile | None = None):
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    if role not in ("reference", "final"):
        raise Invalid([{"field": "role", "code": "bad_role",
                        "message": "upload role must be reference or final"}])
    if file is None and source_file is None:
        raise Invalid([{"field": "file", "code": "missing",
                        "message": "send a file, or a document as source_file"}])
    src_bytes = None
    src_kind = None
    work_png = None
    orig_ext = None
    if file is None:
        # A document IS the content (no separate source concept): the bytes
        # are kept untouched as the final's original and flattened only for
        # the working copy every consumer reads.
        if role != "final":
            raise Invalid([{"field": "source_file", "code": "bad_role",
                            "message": "a document can only be a final upload"}])
        if source is not None:
            raise Invalid([{"field": "source", "code": "file_required",
                            "message": "send the document as source_file"}])
        data = await source_file.read()
        src_kind = sources.kind_of(data)
        try:
            work_png, _meta = sources.to_png(src_kind, data)
        except sources.ConvertError as e:
            raise Invalid([{"field": "source_file", "code": "no_png",
                            "message": str(e)}])
        filename = source_file.filename or f"document{sources.SOURCE_EXT[src_kind]}"
        content_type = "application/octet-stream"
        orig_ext = sources.SOURCE_EXT[src_kind]
    else:
        if source is not None and source_file is not None:
            raise Invalid([{"field": "source", "code": "both",
                            "message": "send the source as text or as a file, not both"}])
        if source is not None or source_file is not None:
            if role != "final":
                raise Invalid([{"field": "source", "code": "bad_role",
                                "message": "an editable source can only ride a final upload"}])
            src_bytes = (await source_file.read() if source_file is not None
                         else source.encode("utf-8"))
            src_kind = sources.kind_of(src_bytes)
        data = await file.read()
        filename = file.filename or "upload"
        content_type = file.content_type or ""
    if file is not None and len(data) > 25 * 1024 * 1024:
        # documents (file is None) were already capped per kind by kind_of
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
            old_source = None
            if role == "final":
                # the editable source belongs to the final slot (PLAN §53): it
                # is version-archived with the pair it was exported from, then
                # the request's own source (if any) becomes the new canonical
                old_source = ctx.get("source_path")
                if old_source:
                    retire += (old_source,)
                cur.execute(
                    """SELECT id, original_path FROM files
                       WHERE asset_id = %s AND role = 'final' AND ordinal = 1""",
                    (asset_id,))
                ex = cur.fetchone()
                if ex:
                    existing_id = str(ex[0])
                    if ex[1]:  # legacy archive name (§31)
                        retire += (ex[1],)
                ctx["next_ordinal"] = 1
            else:
                cur.execute("SELECT COALESCE(MAX(ordinal), 0) + 1 FROM files WHERE asset_id = %s AND role = 'reference'",
                            (asset_id,))
                ctx["next_ordinal"] = int(cur.fetchone()[0])
            policy = ctx["config"].get("process_policy", {})
            new_source_rel = (f"{ctx['tab']}/{ctx['subtab']}/sources/"
                              f"{ctx['name']}{sources.SOURCE_EXT[src_kind]}") if src_bytes is not None else None
            try:
                fields = uploads.save_upload(ctx, role, data, filename,
                                             content_type, policy, retire=retire,
                                             work_png=work_png, orig_ext=orig_ext)
            except uploads.UploadError as e:
                raise Invalid([{"field": "file", "code": e.code, "message": e.message}])

            try:
                if new_source_rel:
                    uploads._atomic_write(fsstore.resolve(new_source_rel), src_bytes)
                if existing_id:
                    # §54: the replacement invalidates any approval
                    approvals.revoke_file_if_approved(cur, existing_id)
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
                if new_source_rel or old_source:
                    cur.execute(
                        "UPDATE assets SET source_path = %s, updated_at = now() WHERE id = %s",
                        (new_source_rel, asset_id))
            except psycopg2.errors.UniqueViolation:
                uploads.undo_replacement(fields["archived"],
                                         [p for p in (fields["path"], fields["original_path"],
                                                      new_source_rel) if p])
                raise Conflict("file slot raced; retry the upload")
            except Exception:
                uploads.undo_replacement(fields["archived"],
                                         [p for p in (fields["path"], fields["original_path"],
                                                      new_source_rel) if p])
                raise
    manifests.sync_for_asset(asset_id)
    # every save pushes the trail; retention then trims what the policy
    # no longer keeps (PLAN §68)
    retention.enforce_asset(asset_id)
    if row is not None and fields.get("archived"):
        sv = fsstore.split_version(fields["archived"][0][1])
        if sv:
            row["version"] = f"v{sv[1]}"
    return row


# --------------------------------------------- editable documents (PLAN §53)
# One content per asset: the editable document is either the final's own
# original (the current model) or a legacy `assets.source_path` row.
_DOC_QUERY = """SELECT a.source_path, f.path, f.original_path, f.width, f.height
                FROM assets a LEFT JOIN LATERAL (
                  SELECT path, original_path, width, height FROM files
                   WHERE asset_id = a.id AND role = 'final'
                   ORDER BY ordinal LIMIT 1) f ON TRUE
                WHERE a.id = %s"""


@router.get("/api/assets/{asset_id}/source")
def get_source(asset_id: str, request: Request):
    """The asset's editable document, as stored (Piskel JSON, a Pixelorama
    .pxo or a Krita .kra). It is the final's original when the asset holds
    one, or a legacy source row."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "view")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(_DOC_QUERY, (asset_id,))
        row = cur.fetchone()
    if not row:
        raise Conflict("asset not found")
    rel = row[0]
    if not rel and row[2] and sources.kind_from_path(row[2]):
        rel = row[2]
    if not rel:
        raise Conflict("this asset has no editable document")
    p = fsstore.resolve(rel)
    if not p.is_file():
        raise Conflict("the document row points at a missing path on disk")
    media = "application/json" if p.suffix == ".piskel" else "application/octet-stream"
    return FileResponse(p, media_type=media,
                        headers={"cache-control": "no-store",
                                 "x-source-kind": sources.kind_from_path(rel) or ""})


@router.get("/api/assets/{asset_id}/source.png")
def get_source_png(asset_id: str, request: Request):
    """A flattened PNG of the asset's document, one row of frames, for
    thumbnails and for editors that cannot read the stored format. Derivable
    from Piskel JSON, .pxo and .kra alike. When the document is a legacy
    source row nothing else changes; when it is the final's original, the
    final's own working copy is already the flattened image.

    Frame size and count ride response headers (x-frame-*) so a wrapper can
    slice the sheet without decoding the settings."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "view")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(_DOC_QUERY, (asset_id,))
        row = cur.fetchone()
    if not row:
        raise Conflict("asset not found")
    src_rel, work_rel, orig_rel, width, height = row
    headers = {"cache-control": "no-store"}
    if not src_rel and work_rel:
        p = fsstore.resolve(work_rel)
        if not p.is_file():
            raise Conflict("the game art row points at a missing path on disk")
        headers.update({"x-source-kind": sources.kind_from_path(orig_rel) or "png",
                        "x-frame-width": str(width or 0),
                        "x-frame-height": str(height or 0),
                        "x-frame-count": "1"})
        return Response(p.read_bytes(), media_type="image/png", headers=headers)
    if not src_rel:
        raise Conflict("this asset has no editable document")
    p = fsstore.resolve(src_rel)
    if not p.is_file():
        raise Conflict("the document row points at a missing path on disk")
    kind = sources.kind_from_path(src_rel)
    if kind is None:
        raise Conflict("unsupported document format")
    try:
        png, meta = sources.to_png(kind, p.read_bytes())
    except sources.ConvertError as exc:
        raise Invalid([{"field": "source", "code": "no_png",
                        "message": str(exc)}])
    headers.update({
        "x-source-kind": meta["kind"],
        "x-frame-width": str(meta["width"]),
        "x-frame-height": str(meta["height"]),
        "x-frame-count": str(meta["frames"]),
    })
    return Response(png, media_type="image/png", headers=headers)


@router.put("/api/assets/{asset_id}/source")
async def put_source(asset_id: str, request: Request):
    """Save the source only (the editor's 'save'): the game art is untouched,
    but the previous source is version-archived first (PLAN §68), so every
    save pushes the same trail. Identical bytes are a no-op. Exporting
    publishes a final and rides the same source in one request."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    data = await request.body()
    kind = sources.kind_of(data)
    archived: list = []
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM assets WHERE id = %s FOR UPDATE", (asset_id,))
            if not cur.fetchone():
                raise Conflict("asset not found")
            ctx = _ctx_for_asset(cur, asset_id)
            old_rel = ctx.get("source_path")
            old_p = fsstore.resolve(old_rel) if old_rel else None
            if old_p and old_p.is_file() and old_p.read_bytes() == data:
                return {"ok": True, "path": old_rel, "kind": kind,
                        "bytes": len(data), "version": None}
            rel = (f"{ctx['tab']}/{ctx['subtab']}/sources/"
                   f"{ctx['name']}{sources.SOURCE_EXT[kind]}")
            if old_rel:
                archived = uploads.archive_source(ctx["tab"], ctx["subtab"],
                                                  ctx["name"], old_rel)
            try:
                uploads._atomic_write(fsstore.resolve(rel), data)
                cur.execute("UPDATE assets SET source_path = %s, updated_at = now() "
                            "WHERE id = %s", (rel, asset_id))
            except Exception:
                uploads.undo_replacement(archived, [rel])
                raise
    manifests.sync_for_asset(asset_id)
    retention.enforce_asset(asset_id)
    label = None
    if archived:
        sv = fsstore.split_version(archived[0][1])
        label = f"v{sv[1]}" if sv else None
    return {"ok": True, "path": rel, "kind": kind, "bytes": len(data),
            "version": label}


@router.delete("/api/assets/{asset_id}/source")
def delete_source(asset_id: str, request: Request):
    """Drop the editable source (the versions archive keeps exported ones)."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT name, source_path FROM assets WHERE id = %s "
                        "FOR UPDATE", (asset_id,))
            row = cur.fetchone()
            if not row:
                raise Conflict("asset not found")
            if not row[1]:
                raise Conflict("this asset has no editable source")
            cur.execute("UPDATE assets SET source_path = NULL, updated_at = now() "
                        "WHERE id = %s", (asset_id,))
    trashed = fsstore.trash_paths([fsstore.resolve(row[1])], f"source-{row[0]}")
    manifests.sync_for_asset(asset_id)
    return {"ok": True, "library_trashed_to": str(trashed) if trashed else None}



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
        cur.execute(
            """SELECT f.approved, f.role, f.asset_id, s.tab_id, a.subtab_id
               FROM files f JOIN assets a ON a.id = f.asset_id
               JOIN subtabs s ON s.id = a.subtab_id WHERE f.id = %s""",
            (file_id,))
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
                # §54: the decision trail keeps both directions; approved_by
                # itself stays "who last approved" and clears on revoke.
                approvals.record(cur, "file", file_id, body.approved, who,
                                 tab_id=cur_approved[3],
                                 subtab_id=cur_approved[4],
                                 asset_id=cur_approved[2],
                                 file_role=cur_approved[1])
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
    For a final slot its -vN replacement archives (game art, originals and
    sources) follow them (§31/§68): a row deletion is the one destructive
    action, so it takes the trail with it."""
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
            trail = (uploads.versions_for_asset(cur, fr["asset_id"])[1]
                     if fr["role"] == "final" else [])
            cur.execute("DELETE FROM files WHERE id = %s", (file_id,))
    paths = [fsstore.resolve(fr["path"])]
    if fr["original_path"]:
        paths.append(fsstore.resolve(fr["original_path"]))
    for e in trail:
        paths.extend(fsstore.resolve(rel) for rel in
                     (e["path"], e["original_path"], e["source_path"]) if rel)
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


# ------------------------------------------------ version archives (§31/§68)
def _label_ok(label: str) -> None:
    if not LABEL_RE.match(label):
        raise Invalid([{"field": "label", "code": "bad_label",
                        "message": "version label must look like v1, v2, ..."}])


def _version_entry(asset_id: str, label: str) -> tuple[dict, dict]:
    _label_ok(label)
    with db.get_conn() as conn, conn.cursor() as cur:
        ctx, versions = uploads.versions_for_asset(cur, asset_id)
        if ctx is None:
            raise Conflict("asset not found")
        entry = next((e for e in versions if e["label"] == label), None)
    if entry is None:
        raise Conflict(f"no archived version {label} for this asset")
    return ctx, entry


@router.get("/api/assets/{asset_id}/versions")
def list_versions(asset_id: str, request: Request):
    """The asset's work-progress archive on disk (no DB rows by design):
    [{n, label, path, original_path, source_path, has_final, bytes, mtime}]
    oldest first. Needs no game art: a source-only save is a version too."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "view")
    with db.get_conn() as conn, conn.cursor() as cur:
        ctx, versions = uploads.versions_for_asset(cur, asset_id)
    if ctx is None:
        raise Conflict("asset not found")
    return versions


@router.get("/api/assets/{asset_id}/versions/{label}/raw")
def version_raw(asset_id: str, label: str, request: Request):
    """A version as an image: the archived game art when it has one, else the
    archived source flattened to PNG (every version gets a thumbnail)."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "view")
    _ctx, entry = _version_entry(asset_id, label)
    rel = entry["path"] or entry["original_path"]
    if rel:
        p = fsstore.resolve(rel)
        if not p.is_file():
            raise Conflict("archived version bytes are gone")
        ext = p.suffix.lstrip(".").lower()
        return FileResponse(p, media_type=f"image/{'jpeg' if ext == 'jpg' else ext}",
                            headers={"cache-control": "private, max-age=86400"})
    src = entry.get("source_path")
    if not src or not fsstore.resolve(src).is_file():
        raise Conflict("archived version bytes are gone")
    kind = sources.kind_from_path(src)
    if kind is None:
        raise Conflict("unsupported source format")
    try:
        png, _meta = sources.to_png(kind, fsstore.resolve(src).read_bytes())
    except sources.ConvertError as exc:
        raise Invalid([{"field": "source", "code": "no_png",
                        "message": str(exc)}])
    return Response(png, media_type="image/png",
                    headers={"cache-control": "private, max-age=86400"})


@router.get("/api/assets/{asset_id}/versions/{label}/source")
def version_source_raw(asset_id: str, label: str, request: Request):
    """The editable source document of an archived version, if one exists."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "view")
    _ctx, entry = _version_entry(asset_id, label)
    rel = entry.get("source_path")
    if not rel or not fsstore.resolve(rel).is_file():
        raise Conflict("this version has no archived source")
    media = "application/json" if rel.endswith(".piskel") else "application/octet-stream"
    return FileResponse(fsstore.resolve(rel), media_type=media,
                        headers={"cache-control": "private, max-age=86400"})


@router.post("/api/assets/{asset_id}/versions/{label}/restore")
def version_restore(asset_id: str, label: str, request: Request):
    """Make an archived version current: the present content is version-
    archived first (the trail keeps growing), then the archive's bytes are
    copied to the canonical paths - every version stays on disk. A
    source-only version restores the source and leaves the game art alone."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    _label_ok(label)
    row = None
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM assets WHERE id = %s FOR UPDATE", (asset_id,))
            if not cur.fetchone():
                raise Conflict("asset not found")
            ctx, versions = uploads.versions_for_asset(cur, asset_id)
            entry = next((e for e in versions if e["label"] == label), None)
            if entry is None:
                raise Conflict(f"no archived version {label} for this asset")
            file_id = None
            if entry.get("path") or entry.get("original_path"):
                cur.execute("""SELECT id FROM files
                               WHERE asset_id = %s AND role = 'final' AND ordinal = 1""",
                            (asset_id,))
                fin = cur.fetchone()
                if not fin:
                    raise Conflict("this asset has no game art row to restore into")
                file_id = fin[0]
            try:
                fields = uploads.restore_version(ctx["tab"], ctx["subtab"],
                                                 ctx["name"], entry,
                                                 current_source=ctx.get("source_path"))
            except uploads.UploadError as e:
                raise Invalid([{"field": "version", "code": e.code, "message": e.message}])
            try:
                if fields.get("path"):
                    approvals.revoke_file_if_approved(cur, file_id)
                    cur.execute(
                        """UPDATE files SET path=%s, original_path=%s, ext=%s, width=%s,
                                  height=%s, bytes=%s, sha256=%s, approved=false,
                                  approved_by=NULL, updated_at=now()
                           WHERE id=%s""",
                        (fields["path"], fields["original_path"], fields["ext"],
                         fields["width"], fields["height"], fields["bytes"],
                         fields["sha256"], file_id))
                if fields.get("source_path") or ctx.get("source_path"):
                    cur.execute("UPDATE assets SET source_path = %s, updated_at = now() "
                                "WHERE id = %s", (fields.get("source_path"), asset_id))
                row = {"asset_id": asset_id, "restored": label,
                       "source_path": fields.get("source_path")}
                if fields.get("path"):
                    cur.execute(f"SELECT {ROW_COLS} FROM files WHERE id = %s", (file_id,))
                    cols = [d.name for d in cur.description]
                    row.update(dict(zip(cols, cur.fetchone())))
            except Exception:
                uploads.undo_replacement(
                    fields["archived"],
                    [p for p in (fields.get("path"), fields.get("original_path"),
                                 fields.get("source_path")) if p])
                raise
    manifests.sync_for_asset(asset_id)
    retention.enforce_asset(asset_id)
    return row


@router.delete("/api/assets/{asset_id}/versions/{label}")
def version_delete(asset_id: str, label: str, request: Request):
    """Trash ONE archived version (its game art, original and source) to
    library/.deleted/. Numbers are never reused downward or renumbered: the
    next save is max+1."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    _label_ok(label)
    with db.get_conn() as conn, conn.cursor() as cur:
        # the row lock keeps a concurrent save from archiving while we move
        cur.execute("SELECT 1 FROM assets WHERE id = %s FOR UPDATE", (asset_id,))
        if not cur.fetchone():
            raise Conflict("asset not found")
        ctx, versions = uploads.versions_for_asset(cur, asset_id)
        entry = next((e for e in versions if e["label"] == label), None)
        if entry is None:
            raise Conflict(f"no archived version {label} for this asset")
        paths = [fsstore.resolve(rel) for rel in
                 (entry["path"], entry["original_path"], entry["source_path"]) if rel]
        trashed = fsstore.trash_paths(paths, f"version-{ctx['name']}-{label}")
    return {"ok": True, "label": label,
            "library_trashed_to": str(trashed) if trashed else None}


class VersionsDeleteBody(BaseModel):
    labels: list[str]


@router.delete("/api/assets/{asset_id}/versions")
def versions_delete(asset_id: str, body: VersionsDeleteBody, request: Request):
    """Trash SEVERAL archived versions in one locked pass (the manager's
    multi-select). Same rules as the single delete: one unknown label
    refuses the whole request before any file moves, and numbers are never
    renumbered (the next save is the highest REMAINING + 1)."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    labels = list(dict.fromkeys(body.labels or []))
    if not labels:
        raise Invalid([{"field": "labels", "code": "empty",
                        "message": "name at least one version"}])
    for label in labels:
        _label_ok(label)
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM assets WHERE id = %s FOR UPDATE", (asset_id,))
        if not cur.fetchone():
            raise Conflict("asset not found")
        ctx, versions = uploads.versions_for_asset(cur, asset_id)
        known = {e["label"]: e for e in versions}
        missing = [label for label in labels if label not in known]
        if missing:
            raise Conflict(f"no archived version {', '.join(missing)} for this asset")
        trashed = {}
        for label in labels:
            entry = known[label]
            paths = [fsstore.resolve(rel) for rel in
                     (entry["path"], entry["original_path"], entry["source_path"]) if rel]
            moved = fsstore.trash_paths(paths, f"version-{ctx['name']}-{label}")
            trashed[label] = str(moved) if moved else None
    return {"ok": True, "labels": labels, "trashed": trashed}


class RetentionBody(BaseModel):
    retention: dict | None = None   # null clears the override (inherit)


@router.get("/api/assets/{asset_id}/retention")
def get_retention(asset_id: str, request: Request):
    """The global policy, this asset's override (null = inherit) and the
    effective result (PLAN §68)."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "view")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT version_retention::text FROM assets WHERE id = %s",
                    (asset_id,))
        row = cur.fetchone()
        if not row:
            raise Conflict("asset not found")
        global_cfg = retention.load_global(cur)
        import json
        override = json.loads(row[0]) if row[0] else None
    return {"global": global_cfg, "override": override,
            "effective": retention.merge(global_cfg, override)}


@router.put("/api/assets/{asset_id}/retention")
def put_retention(asset_id: str, body: RetentionBody, request: Request):
    """Set or clear this asset's override. Raising the limits only needs
    files.write; anything that may purge more needs files.delete."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    if body.retention is not None:
        problems = retention.validate(body.retention)
        if problems:
            raise Invalid([{"field": "retention", "code": "invalid",
                            "message": p} for p in problems])
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM assets WHERE id = %s FOR UPDATE", (asset_id,))
            if not cur.fetchone():
                raise Conflict("asset not found")
            old = retention.effective_for(cur, asset_id)
            new = retention.merge(retention.load_global(cur), body.retention)
            if retention.may_reduce(old, new):
                auth.require(request, "files.delete")
            else:
                auth.require(request, "files.write")
            cur.execute("UPDATE assets SET version_retention = %s, updated_at = now() "
                        "WHERE id = %s",
                        (Json(body.retention) if body.retention is not None else None,
                         asset_id))
    applied = retention.enforce_asset(asset_id)
    return {"ok": True, "effective": new, "purged": applied["purged"]}

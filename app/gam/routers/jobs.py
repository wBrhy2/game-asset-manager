"""/api jobs: enqueue, monitor, cancel; script run + batch render + adopt.
docs/PLAN.md §6, §8."""
import json

import psycopg2
from fastapi import APIRouter, Request
from pydantic import BaseModel

from .. import approvals, auth, db, fsstore, manifests, retention, scopes, uploads
from ..deps import Conflict, Invalid

router = APIRouter()

OPEN = ("queued", "claimed", "running")
RUNNER_JOB_KINDS = {"godot": "godot_render", "python": "python_render"}


def enqueue(kind: str, payload: dict, scope: dict | None = None) -> str:
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO jobs (kind, scope, payload)
               VALUES (%s, %s::jsonb, %s::jsonb) RETURNING id""",
            (kind, json.dumps(scope or {}), json.dumps(payload)))
        return str(cur.fetchone()[0])


def _script_value(cur, value_id: str) -> dict | None:
    cur.execute(
        """SELECT cv.id, cv.asset_id, cv.label, ct.runner, ct.builtin_key, ct.name
           FROM capability_values cv JOIN capability_types ct ON ct.id = cv.type_id
           WHERE cv.id = %s""",
        (value_id,),
    )
    r = cur.fetchone()
    return None if not r else {"id": str(r[0]), "asset_id": str(r[1]), "label": r[2],
                               "runner": r[3], "builtin_key": r[4], "type_name": r[5]}


@router.post("/api/capability-values/{value_id}/run", status_code=202)
def run_script(value_id: str, request: Request):
    with db.get_conn() as conn, conn.cursor() as cur:
        v = _script_value(cur, value_id)
        if not v:
            raise Conflict("capability instance not found")
        kind = RUNNER_JOB_KINDS.get(v["runner"])
        if kind is None:
            raise Conflict(f"'{v['type_name']}' has no script runner (godot|python)")
        # §33: the middleware granted a run.* key; here the EXACT runner of
        # this script is demanded (run.godot / run.python are separate keys)
        auth.require(request, f"run.{v['runner']}")
        scopes.require_request(request, scopes.tab_of_asset(v["asset_id"]), "edit")
        # one open job per script value at a time
        cur.execute(
            """SELECT id FROM jobs WHERE status = ANY(%s)
               AND payload->>'cap_value_id' = %s ORDER BY created_at LIMIT 1""",
            (list(OPEN), value_id))
        row = cur.fetchone()
        if row:
            return {"job_id": str(row[0]), "deduped": True}
        return {"job_id": enqueue(kind, {"cap_value_id": value_id},
                                  {"asset_ids": [v["asset_id"]]}),
                "deduped": False}


class RenderScope(BaseModel):
    asset_ids: list[str] = []
    subtab_ids: list[str] = []
    tab_ids: list[str] = []


@router.post("/api/jobs/render", status_code=202)
def batch_render(body: RenderScope, request: Request):
    where, params = [], []
    if body.asset_ids:
        where.append("cv.asset_id = ANY(%s::uuid[])"); params.append(body.asset_ids)
    if body.subtab_ids:
        where.append("a.subtab_id = ANY(%s::uuid[])"); params.append(body.subtab_ids)
    if body.tab_ids:
        where.append("s.tab_id = ANY(%s::uuid[])"); params.append(body.tab_ids)
    if not where:
        raise Invalid([{"field": "scope", "code": "empty",
                       "message": "give asset_ids, subtab_ids or tab_ids"}])
    # §41: batch runs write into the scoped tabs, so each needs edit access
    for tid in body.tab_ids:
        scopes.require_request(request, tid, "edit")
    for sid in body.subtab_ids:
        scopes.require_request(request, scopes.tab_of_subtab(sid), "edit")
    for aid in body.asset_ids:
        scopes.require_request(request, scopes.tab_of_asset(aid), "edit")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            f"""SELECT cv.id, cv.asset_id, ct.runner FROM capability_values cv
                JOIN capability_types ct ON ct.id = cv.type_id
                JOIN assets a ON a.id = cv.asset_id
                JOIN subtabs s ON s.id = a.subtab_id
                WHERE ct.runner IN ('godot','python') AND COALESCE(cv.payload->>'script','') <> ''
                  AND ({' OR '.join(where)})""",
            params)
        rows = cur.fetchall()
    for runner in sorted({r[2] for r in rows}):  # §33 exact-runner gating
        auth.require(request, f"run.{runner}")
    job_ids = [enqueue(RUNNER_JOB_KINDS[r[2]], {"cap_value_id": str(r[0])},
                       {"asset_ids": [str(r[1])]}) for r in rows]
    return {"job_ids": job_ids, "count": len(job_ids)}


@router.get("/api/jobs")
def list_jobs(request: Request, limit: int = 50, status: str | None = None):
    where = "WHERE status = %s" if status else ""
    params = (status,) if status else ()
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            f"""SELECT id::text, kind, status, payload::text, scope::text,
                       attempts, exit_code, claimed_by, created_at::text,
                       finished_at::text, LEFT(COALESCE(log,''), 200),
                       cancel_requested
                FROM jobs {where} ORDER BY created_at DESC LIMIT %s""",
            params + (max(1, min(limit, 200)),))
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    user = auth.current_user(request)
    out = []
    for r in rows:
        r["payload"] = json.loads(r["payload"])
        scope = json.loads(r["scope"]) if r["scope"] else {}
        r.pop("scope", None)
        if scopes.job_visible(user, scope):   # §41
            out.append(r)
    return out


@router.get("/api/jobs/{job_id}")
def get_job(job_id: str, request: Request):
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT id::text, kind, status, payload::text, result::text, attempts,
                      exit_code, claimed_by, log, scope::text, created_at::text,
                      started_at::text, finished_at::text, heartbeat_at::text
               FROM jobs WHERE id = %s""", (job_id,))
        r = cur.fetchone()
    if not r:
        raise Conflict("job not found")
    cols = [d.name for d in cur.description]
    out = dict(zip(cols, r))
    scope = json.loads(out.pop("scope")) if out["scope"] else {}
    if not scopes.job_visible(auth.current_user(request), scope):
        raise Conflict("job not found")
    out["payload"] = json.loads(out["payload"])
    out["result"] = json.loads(out["result"]) if out["result"] else None
    return out


@router.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str, request: Request):
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT status, scope::text FROM jobs WHERE id = %s FOR UPDATE",
                    (job_id,))
        r = cur.fetchone()
        if not r:
            raise Conflict("job not found")
        if not scopes.job_visible(auth.current_user(request),
                                  json.loads(r[1]) if r[1] else {}):
            raise Conflict("job not found")
        if r[0] in ("succeeded", "failed", "cancelled"):
            return {"ok": True, "already": r[0]}
        if r[0] == "queued":
            cur.execute("UPDATE jobs SET status = 'cancelled', finished_at = now() WHERE id = %s",
                        (job_id,))
        else:
            cur.execute("UPDATE jobs SET cancel_requested = true WHERE id = %s", (job_id,))
    return {"ok": True}


# ---------------------------------------------------------------- adopt / add-image
def _file_row(cur, file_id: str) -> dict | None:
    cur.execute(
        """SELECT f.id, f.asset_id, f.role, f.path, f.original_path, f.ext,
                  f.width, f.height, f.bytes, f.sha256, f.source_value_id,
                  a.name, s.name, t.name, s.config
           FROM files f
           JOIN assets a ON a.id = f.asset_id
           JOIN subtabs s ON s.id = a.subtab_id
           JOIN tabs t ON t.id = s.tab_id
           WHERE f.id = %s""",
        (file_id,))
    r = cur.fetchone()
    return None if not r else {
        "id": str(r[0]), "asset_id": str(r[1]), "role": r[2], "path": r[3],
        "original_path": r[4], "ext": r[5], "width": r[6], "height": r[7],
        "bytes": r[8], "sha256": r[9], "source_value_id": str(r[10]) if r[10] else None,
        "asset": r[11], "subtab": r[12], "tab": r[13], "config": r[14] or {}}


@router.post("/api/files/{file_id}/adopt")
def adopt_as_final(file_id: str):
    """Promote a generated preview to the asset's final art. The previous
    working copy is archived first — nothing is ever silently overwritten."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            src = _file_row(cur, file_id)
            if not src:
                raise Conflict("file not found")
            if src["role"] != "preview":
                raise Conflict("only preview files can be adopted")
            cur.execute("SELECT 1 FROM assets WHERE id = %s FOR UPDATE", (src["asset_id"],))
            cur.execute(
                """SELECT id::text, path, original_path FROM files
                   WHERE asset_id = %s AND role = 'final' AND ordinal = 1""",
                (src["asset_id"],))
            final = cur.fetchone()
            data = fsstore.resolve(src["path"]).read_bytes()
            stats = uploads.image_stats(data)
            rel_base = f"{src['tab']}/{src['subtab']}"
            out = None

            if final:
                # replacement, not overwrite: the current pair is version-
                # archived in place (<asset>-vN.*), the preview lands canonical
                fid, _fpath, forig = final
                moved = uploads.archive_current(src["tab"], src["subtab"],
                                                src["asset"],
                                                retire=(forig,) if forig else ())
                work_rel = f"{rel_base}/finals/{src['asset']}.png"
                orig_rel = f"{rel_base}/originals/{src['asset']}.png"
                try:
                    uploads._atomic_write(fsstore.resolve(orig_rel), data)
                    uploads._atomic_write(fsstore.resolve(work_rel), data)
                except Exception:
                    uploads.undo_replacement(moved, [orig_rel, work_rel])
                    raise
                # §54: new bytes invalidate the previous final's approval
                approvals.revoke_file_if_approved(cur, fid)
                cur.execute(
                    """UPDATE files SET path=%s, original_path=%s, ext='png', width=%s,
                              height=%s, bytes=%s, sha256=%s, approved=false,
                              updated_at=now() WHERE id=%s""",
                    (work_rel, orig_rel, stats["width"], stats["height"],
                     stats["bytes"], stats["sha256"], fid))
                out = {"ok": True, "final_file_id": fid,
                       "archived_previous_to": moved[0][1] if moved else None,
                       **stats}

            if out is None:
                # no final yet: route through the standard upload pipeline
                ctx = {"tab": src["tab"], "subtab": src["subtab"], "name": src["asset"],
                       "next_ordinal": 1}
                fields = uploads.save_upload(ctx, "final", data, "generated.png", "image/png",
                                             src["config"].get("process_policy", {}))
                cur.execute(
                    """INSERT INTO files (asset_id, role, ordinal, path, original_path, ext,
                                          width, height, bytes, sha256, source_value_id)
                       VALUES (%s, 'final', 1, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id::text""",
                    (src["asset_id"], fields["path"], fields["original_path"], fields["ext"],
                     fields["width"], fields["height"], fields["bytes"], fields["sha256"],
                     src["source_value_id"]))
                archived_prev = fields.pop("archived", [])
                out = {"ok": True, "final_file_id": cur.fetchone()[0],
                       "archived_previous_to": archived_prev[0][1] if archived_prev else None,
                       **fields}
    manifests.sync_for_asset(src["asset_id"])
    retention.enforce_asset(src["asset_id"])
    return out


@router.post("/api/files/{file_id}/add_image", status_code=201)
def add_as_image(file_id: str):
    """Copy a generated preview into the asset's image list as a NEW
    reference file (PLAN §22): the non-destructive output step. Nothing
    existing is touched — unlike adopt, the final art stays as-is."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            src = _file_row(cur, file_id)
            if not src:
                raise Conflict("file not found")
            if src["role"] != "preview":
                raise Conflict("only preview files can be added as images")
            cur.execute("SELECT 1 FROM assets WHERE id = %s FOR UPDATE", (src["asset_id"],))
            stem = "script"
            if src["source_value_id"]:
                cur.execute("SELECT label FROM capability_values WHERE id = %s",
                            (src["source_value_id"],))
                lr = cur.fetchone()
                if lr and (lr[0] or "").strip():
                    stem = lr[0].strip()
            cur.execute(
                """SELECT COALESCE(MAX(ordinal), 0) + 1 FROM files
                   WHERE asset_id = %s AND role = 'reference'""",
                (src["asset_id"],))
            ctx = {"tab": src["tab"], "subtab": src["subtab"],
                   "name": src["asset"], "next_ordinal": int(cur.fetchone()[0])}
            data = fsstore.resolve(src["path"]).read_bytes()
            try:
                fields = uploads.save_upload(ctx, "reference", data, f"{stem}.png",
                                             "image/png",
                                             src["config"].get("process_policy", {}))
            except uploads.UploadError as e:
                raise Invalid([{"field": "file", "code": e.code, "message": e.message}])
            try:
                cur.execute(
                    """INSERT INTO files (asset_id, role, ordinal, path, ext,
                                          width, height, bytes, sha256, source_value_id)
                       VALUES (%s, 'reference', %s, %s, %s, %s, %s, %s, %s, %s)
                       RETURNING id::text""",
                    (src["asset_id"], fields["ordinal"], fields["path"], fields["ext"],
                     fields["width"], fields["height"], fields["bytes"],
                     fields["sha256"], src["source_value_id"]))
            except psycopg2.errors.UniqueViolation:
                raise Conflict("file slot raced; retry the add")
            out = {"ok": True, "file_id": cur.fetchone()[0], **fields}
    manifests.sync_for_asset(src["asset_id"])
    return out

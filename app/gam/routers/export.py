"""/api/export — preflight preview, run (queued job), run listing, package
archives."""
import json
import os
import tempfile
import time
import uuid
import zipfile
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from psycopg2.extras import Json
from pydantic import BaseModel
from starlette.background import BackgroundTask

from .. import auth, config, db, exporter, scopes
from ..deps import Conflict, Invalid
from .jobs import enqueue

router = APIRouter()


class ExportBody(BaseModel):
    scope: dict = {}
    options: dict = {}


@router.post("/api/export/preview")
def preview(body: ExportBody, request: Request):
    # §41: exports read the whole library, so only all-tabs accounts export
    scopes.require_all_request(request)
    errs = exporter.validate_options(body.options)
    if errs:
        raise Invalid(errs)
    plan, errors, warnings = exporter.build_plan(body.scope, body.options)
    prior = exporter.load_prior_manifest()
    d = exporter.diff_plan(plan, prior)
    entries = plan["entries"]
    return {
        "counts": {"files": len(entries),
                   "assets": sum(1 for e in entries.values() if e["kind"] == "asset"),
                   "errors": len(errors), "warnings": len(warnings)},
        "errors": errors,
        "warnings": warnings,
        "diff": {"added": d["added"][:200], "changed": d["changed"][:200],
                 "removed": d["removed"][:200],
                 "added_n": len(d["added"]), "changed_n": len(d["changed"]),
                 "removed_n": len(d["removed"])},
        "plan": sorted([{"path": p, "kind": e["kind"], "target": e.get("target")}
                        for p, e in entries.items()], key=lambda f: f["path"])[:400],
        "options": plan["options"],
    }


@router.post("/api/export/run", status_code=202)
def run(body: ExportBody, request: Request):
    scopes.require_all_request(request)   # §41: same rule as the preview
    errs = exporter.validate_options(body.options)
    if errs:
        raise Invalid(errs)
    if body.options.get("prune"):  # §33: pruning stale outputs is its own key
        auth.require(request, "export.prune")
    if body.options.get("emit_db_dump"):  # the dump carries the users table
        auth.require(request, "admin.backup")
    plan, errors, warnings = exporter.build_plan(body.scope, body.options)
    if errors:
        raise Invalid([{"field": "preflight", "code": e["code"],
                        "message": f"{e.get('at','')}: {e['message']}"} for e in errors])
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO export_runs (scope, options)
               VALUES (%s::jsonb, %s::jsonb) RETURNING id::text""",
            (Json(body.scope), Json(plan["options"])))
        run_id = cur.fetchone()[0]
    job_id = enqueue("export", {"scope": body.scope, "options": body.options,
                                "run_id": run_id})
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("UPDATE export_runs SET job_id = %s WHERE id = %s", (job_id, run_id))
    return {"job_id": job_id, "run_id": run_id, "warnings": len(warnings)}


@router.get("/api/export/manifest")
def last_manifest():
    """The machine record of the most recent completed export (output/
    manifest.json), or null before the first run."""
    m = exporter.load_prior_manifest()
    return m or {}


@router.get("/api/export/runs")
def runs(limit: int = 20):
    with db.get_conn() as conn, db.dict_cursor(conn) as cur:
        cur.execute(
            """SELECT id::text, status, created_at::text, finished_at::text,
                      summary::text, scope::text
               FROM export_runs ORDER BY created_at DESC LIMIT %s""",
            (max(1, min(limit, 100)),))
        out = []
        for r in cur.fetchall():
            d = dict(r)
            d["summary"] = json.loads(d["summary"]) if d["summary"] else None
            d["scope"] = json.loads(d["scope"])
            out.append(d)
    return out


# ---------------------------------------------------------------- packages
def _package_root() -> Path:
    return Path(config.OUTPUT_ROOT) / exporter.PACKAGES_DIR


def _package_path(run_id: str) -> Path:
    try:
        uuid.UUID(run_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="not a package run id")
    p = _package_root() / f"run-{run_id}.zip"
    if not p.is_file():
        raise HTTPException(status_code=404, detail="no saved package for that run")
    return p


def _has_db_dump(zip_path: Path) -> bool:
    try:
        with zipfile.ZipFile(zip_path) as z:
            return "db-dump.json" in z.namelist()
    except zipfile.BadZipFile:
        return True   # unreadable archive: keep the gate closed


@router.get("/api/export/archive")
def archive(request: Request):
    """Download the current package (the whole output tree) as one zip."""
    root = Path(config.OUTPUT_ROOT)
    files = exporter.package_files(root)
    if not files:
        raise Conflict("nothing exported yet - run an export first")
    if "db-dump.json" in files:   # the dump carries the users table
        auth.require(request, "admin.backup")
    stamp = int(time.time())
    man = exporter.load_prior_manifest()
    if isinstance(man, dict) and isinstance(man.get("export"), dict):
        raw = man["export"].get("stamp")
        if isinstance(raw, (int, float)):
            stamp = int(raw)
    runtime = Path(config.RUNTIME_DIR)
    runtime.mkdir(parents=True, exist_ok=True)
    # an aborted download can skip the background cleanup: sweep old temps
    for old in runtime.glob("gam-export-*.zip"):
        try:
            if time.time() - old.stat().st_mtime > 3600:
                old.unlink()
        except OSError:
            pass
    fd, name = tempfile.mkstemp(prefix="gam-export-", suffix=".zip",
                               dir=str(runtime))
    os.close(fd)
    tmp = Path(name)
    try:
        exporter.write_package_zip(tmp, root, files)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return FileResponse(tmp, media_type="application/zip",
                        filename="gam-export-"
                                 + time.strftime("%Y%m%d%H%M%S",
                                                 time.localtime(stamp)) + ".zip",
                        background=BackgroundTask(tmp.unlink, missing_ok=True))


@router.get("/api/export/packages")
def packages():
    """Saved per-run package zips (runs made with keep_package)."""
    root = _package_root()
    out = []
    if not root.is_dir():
        return out
    for p in root.glob("run-*.zip"):
        st = p.stat()
        out.append({"run_id": p.stem[4:], "name": p.name, "bytes": st.st_size,
                    "created_at": time.strftime(
                        "%Y-%m-%dT%H:%M:%S", time.localtime(st.st_mtime))})
    return sorted(out, key=lambda r: r["created_at"], reverse=True)


@router.get("/api/export/packages/{run_id}")
def package(run_id: str, request: Request):
    p = _package_path(run_id)
    if _has_db_dump(p):   # same gate as the live package download
        auth.require(request, "admin.backup")
    return FileResponse(p, media_type="application/zip", filename=p.name)


@router.delete("/api/export/packages/{run_id}", status_code=204)
def delete_package(run_id: str):
    _package_path(run_id).unlink()


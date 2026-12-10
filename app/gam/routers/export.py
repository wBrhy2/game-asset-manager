"""/api/export — preflight preview, run (queued job), run listing."""
import json

from fastapi import APIRouter, Request
from psycopg2.extras import Json
from pydantic import BaseModel

from .. import auth, db, exporter, scopes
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

"""/api/admin — operational tooling (docs/PLAN.md §10 endpoint table).
integrity is the read-only audit; manifests/sync-all rewrites every library
mirror; rebuild enqueues the disk → DB adoption job (M6)."""
from fastapi import APIRouter, Query
from pydantic import BaseModel

from .. import integrity, manifests
from ..deps import Invalid
from .jobs import enqueue

router = APIRouter()


@router.get("/api/admin/integrity")
def admin_integrity(deep: bool = Query(False)):
    """Two-way DB <-> library scan. Writes nothing; deep=True hashes files."""
    return integrity.run_check(deep=deep)


@router.post("/api/admin/manifests/sync-all")
def admin_manifests_sync_all():
    """Re-mirror every subtab to library/<tab>/<sub>/manifest.json. Adopt
    path for pre-M6 libraries and repair of logged write failures."""
    return manifests.sync_all()


class RebuildIn(BaseModel):
    confirm: str = ""
    purge_orphans: bool = False  # also DELETE DB subtabs that have no folder


@router.post("/api/admin/rebuild", status_code=202)
def admin_rebuild(body: RebuildIn | None = None):
    """DB ← library: reconstruct the catalog from the manifest mirrors.
    Adopt-disk upserts; offenders quarantine to library/_invalid/ with a
    report; runs as a job so the Jobs screen shows progress."""
    body = body or RebuildIn()
    if body.confirm.strip().upper() != "REBUILD":
        raise Invalid([{"field": "confirm", "code": "confirmation",
                        "message": "type REBUILD to proceed"}])
    return {"job_id": enqueue("rebuild",
                              {"purge_orphans": body.purge_orphans}, {})}

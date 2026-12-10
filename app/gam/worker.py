"""In-process job worker (docs/PLAN.md §4.10). Started by the app lifespan;
claims with FOR UPDATE SKIP LOCKED, heartbeats while the child runs, expires
stale claims after 5 minutes, respects cancel_requested, bounded attempts."""
import asyncio
import json
import logging
import os
from datetime import datetime, timezone

from . import db, jobhandlers

log = logging.getLogger("gam.worker")

WORKER_ID = f"app-{os.getpid()}"
MAX_CONCURRENCY = 2
STALE_AFTER_S = 300
MAX_ATTEMPTS = 3

_claim_sql = """
WITH c AS (
    SELECT id FROM jobs
    WHERE (status = 'queued')
       OR (status IN ('claimed','running')
           AND (heartbeat_at IS NULL OR heartbeat_at < now() - interval '%s seconds')
           AND attempts < %s)
    ORDER BY created_at
    LIMIT 1
    FOR UPDATE SKIP LOCKED
)
UPDATE jobs j
   SET status = 'claimed', claimed_by = %%s, claimed_at = now(),
       heartbeat_at = now(), attempts = attempts + 1
  FROM c WHERE j.id = c.id
RETURNING j.id, j.kind, j.payload::text
""" % (STALE_AFTER_S, MAX_ATTEMPTS)


def claim_next() -> dict | None:
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(_claim_sql, (WORKER_ID,))
            row = cur.fetchone()
        if not row:
            return None
        import json

        return {"id": row[0], "kind": row[1], "payload": json.loads(row[2])}
    except Exception:
        log.exception("claim failed")
        return None


def _set_status(job_id: str, status: str, **fields) -> None:
    sets, params = ["status = %s"], [status]
    for k, v in fields.items():
        sets.append(f"{k} = %s")
        params.append(v)
    if status in ("succeeded", "failed", "cancelled"):
        sets.append("finished_at = now()")
    params.append(job_id)
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id = %s", params)


async def _execute(sem: asyncio.Semaphore, job: dict) -> None:
    async with sem:
        handler = jobhandlers.HANDLERS.get(job["kind"])
        if handler is None:
            _set_status(job["id"], "failed",
                        log=f"unsupported job kind {job['kind']!r} for this milestone")
            return
        _set_status(job["id"], "running")
        try:
            ok, text, result = await asyncio.to_thread(handler, job)
            if ok:
                _set_status(job["id"], "succeeded", log=text[:20000],
                            result=json.dumps(result or {}))
            else:
                _set_status(job["id"], "failed", log=text[:20000])
        except jobhandlers.JobCancelled:
            _set_status(job["id"], "cancelled", log="cancelled by request")
        except Exception as exc:
            log.exception("job %s crashed", job["id"])
            _set_status(job["id"], "failed", log=f"worker exception: {exc}"[:20000])


async def loop(stop_event: asyncio.Event) -> None:
    sem = asyncio.Semaphore(MAX_CONCURRENCY)
    tasks: set[asyncio.Task] = set()
    while not stop_event.is_set():
        while len([t for t in tasks if not t.done()]) < MAX_CONCURRENCY:
            job = claim_next()
            if not job:
                break
            t = asyncio.create_task(_execute(sem, job))
            tasks.add(t)
            t.add_done_callback(tasks.discard)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=1.0)
        except asyncio.TimeoutError:
            pass
    for t in tasks:
        t.cancel()

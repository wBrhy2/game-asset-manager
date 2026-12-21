"""Job handlers (docs/PLAN.md §8, §16, §22). godot_render / python_render
materialize the stored script (GDScript / Python) into the runner project and
execute it headless with the documented contract:
 --out <abs png> [--lib <root>] [--base <abs file>] + GAM_CTX env -> <abs json>
holding {tab, subtab, asset, lib, out, final, base, inputs, value_id}.
Derivation-first: scripts read existing library art instead of drawing from
scratch. Output registers as files(role='preview', source_value_id=...)."""
import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import time

from PIL import Image

from . import config, db, fsstore, manifests

LOG_TAIL = 4000


def _tail(s: str) -> str:
    return s[-LOG_TAIL:] if s else ""


class JobCancelled(Exception):
    pass


def _cancel_requested(job_id: str) -> bool:
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT cancel_requested FROM jobs WHERE id = %s", (job_id,))
        r = cur.fetchone()
    return bool(r and r[0])


def _heartbeat(job_id: str) -> None:
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("UPDATE jobs SET heartbeat_at = now() WHERE id = %s", (job_id,))


def _kill_group(proc: subprocess.Popen) -> None:
    """xvfb-run spawns godot in its own session; kill the whole group."""
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except OSError:
        proc.kill()


def _drain(proc: subprocess.Popen) -> tuple[str, str]:
    try:
        return proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        return "", ""


def _run_proc(job_id: str, cmd: list[str], timeout: int,
              env: dict | None = None) -> tuple[int, str, str]:
    """Popen + poll: heartbeat, cancel, deadline. Returns (exit, out, err)."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, start_new_session=True, env=env)
    deadline = time.monotonic() + timeout
    while proc.poll() is None:
        _heartbeat(job_id)
        if time.monotonic() > deadline:
            _kill_group(proc)
            out, err = _drain(proc)
            return -9, out, err + f"\nGAM: timeout after {timeout}s"
        if _cancel_requested(job_id):
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                _kill_group(proc)
            _drain(proc)
            raise JobCancelled()
        time.sleep(1.5)
    out, err = _drain(proc)
    return proc.returncode, out, err


def _render(job: dict, runner: str) -> tuple[bool, str, dict]:
    """Shared script-run plumbing for runner='godot' and runner='python'.
    The type's own runner decides eligibility (any matching capability type,
    not just the godot_script builtin)."""
    value_id = job["payload"]["cap_value_id"]
    with db.get_conn() as conn:
        with db.dict_cursor(conn) as cur:
            cur.execute(
                """SELECT cv.payload, ct.runner, a.id AS asset_id, a.name AS asset,
                          s.name AS subtab, t.name AS tab
                   FROM capability_values cv
                   JOIN capability_types ct ON ct.id = cv.type_id
                   JOIN assets a ON a.id = cv.asset_id
                   JOIN subtabs s ON s.id = a.subtab_id
                   JOIN tabs t ON t.id = s.tab_id
                   WHERE cv.id = %s""",
                (value_id,))
            row = cur.fetchone()
    if not row or row["runner"] != runner:
        return False, f"not a {runner}-runner capability", {}
    payload = row["payload"] or {}
    script = payload.get("script") or ""
    if not script.strip():
        return False, "empty script", {}
    timeout = max(5, min(int(payload.get("timeout") or 120), 600))

    base_abs = ""
    bref = payload.get("base_file") or {}
    if isinstance(bref, dict) and bref.get("file_id"):
        # library-wide (PLAN §22): the base may be ANY file, not just this
        # asset's; the resolver follows renames because files.path moves
        # with the row.
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT path FROM files WHERE id::text = %s",
                        (str(bref["file_id"]),))
            fp = cur.fetchone()
            if fp:
                base_abs = str(fsstore.resolve(fp[0]))

    # named inputs: payload group [{alias, file:{file_id}}] -> ctx.inputs map
    inputs_abs = {}
    if isinstance(payload.get("inputs"), list):
        ids = [it["file"]["file_id"] for it in payload["inputs"]
               if isinstance(it, dict) and isinstance(it.get("file"), dict)
               and it["file"].get("file_id")]
        paths = {}
        if ids:
            with db.get_conn() as conn, conn.cursor() as cur:
                cur.execute("SELECT id::text, path FROM files WHERE id::text = ANY(%s)",
                            ([str(i) for i in ids],))
                paths = {str(r[0]): str(fsstore.resolve(r[1])) for r in cur.fetchall()}
        for i, it in enumerate(payload["inputs"]):
            if not isinstance(it, dict):
                continue
            alias = str(it.get("alias") or "").strip() or f"input{i + 1}"
            fid = it["file"]["file_id"] if isinstance(it.get("file"), dict) else None
            if fid and paths.get(str(fid)):
                inputs_abs[alias] = paths[str(fid)]

    final_abs = None
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("""SELECT path FROM files
                       WHERE asset_id = %s AND role = 'final' AND ordinal = 1""",
                    (row["asset_id"],))
        fin = cur.fetchone()
        if fin:
            final_abs = str(fsstore.resolve(fin[0]))

    # one preview per capability VALUE on this asset: distinct script values
    # (godot + python, or two many-cardinality instances) must not collide on
    # the files.path unique index
    out_rel = (f"{row['tab']}/{row['subtab']}/previews/"
               f"{row['asset']}-{str(value_id)[:8]}-script.png")
    out_abs = fsstore.resolve(out_rel)
    out_abs.parent.mkdir(parents=True, exist_ok=True)

    ext = "gd" if runner == "godot" else "py"
    jobs_dir = config.RUNNER_ROOT / "jobs"
    jobs_dir.mkdir(exist_ok=True)
    script_file = jobs_dir / f"{job['id']}.{ext}"
    script_file.write_text(script, encoding="utf-8")

    # context file (PLAN §22): everything the script needs about WHERE
    # things are, resolved from ids at run time. Env var, not argv: strict
    # argv parsers in existing scripts keep working untouched.
    ctx_file = jobs_dir / f"{job['id']}.json"
    ctx_file.write_text(json.dumps(
        {"tab": row["tab"], "subtab": row["subtab"], "asset": row["asset"],
         "lib": str(config.LIBRARY_ROOT), "out": str(out_abs),
         "final": final_abs, "base": base_abs or None,
         "inputs": inputs_abs, "value_id": str(value_id)},
        ensure_ascii=False), encoding="utf-8")
    env = {**os.environ, "GAM_CTX": str(ctx_file)}

    if runner == "godot":
        cmd = ["xvfb-run", "-a", config.GODOT_BIN,
               "--headless", "--path", str(config.RUNNER_ROOT),
               "--display-driver", "x11", "--rendering-method", "gl_compatibility",
               "--script", f"res://jobs/{job['id']}.gd",
               "--", "--out", str(out_abs), "--lib", str(config.LIBRARY_ROOT)]
    else:
        cmd = [sys.executable, str(script_file),
               "--out", str(out_abs), "--lib", str(config.LIBRARY_ROOT)]
    if base_abs:
        cmd += ["--base", base_abs]

    try:
        code, out, err = _run_proc(job["id"], cmd, timeout, env=env)
    finally:
        script_file.unlink(missing_ok=True)
        ctx_file.unlink(missing_ok=True)

    log = _tail((out or "") + ("\n" if out and err else "") + (err or ""))
    if code != 0 or not out_abs.is_file() or out_abs.stat().st_size == 0:
        return False, log, {}
    try:
        data = out_abs.read_bytes()
        with Image.open(io.BytesIO(data)) as img:
            w, h = img.size
        stats = {"width": w, "height": h, "bytes": len(data),
                 "sha256": hashlib.sha256(data).hexdigest()}
    except Exception as exc:
        return False, log + f"\nGAM: output is not a valid PNG: {exc}", {}

    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT id FROM files
                           WHERE asset_id = %s AND role = 'preview' AND source_value_id = %s""",
                        (row["asset_id"], value_id))
            existing = cur.fetchone()
            if existing:
                cur.execute("""UPDATE files SET path=%s, width=%s, height=%s, bytes=%s,
                                      sha256=%s, ext='png', approved=false, updated_at=now()
                               WHERE id=%s""",
                            (out_rel, stats["width"], stats["height"], stats["bytes"],
                             stats["sha256"], existing[0]))
                file_id = existing[0]
            else:
                cur.execute("""SELECT COALESCE(MAX(ordinal), 0) + 1 FROM files
                               WHERE asset_id = %s AND role = 'preview'""", (row["asset_id"],))
                ordn = int(cur.fetchone()[0])
                cur.execute("""INSERT INTO files (asset_id, role, ordinal, path, ext,
                                        width, height, bytes, sha256, source_value_id)
                               VALUES (%s, 'preview', %s, %s, 'png', %s, %s, %s, %s, %s)
                               RETURNING id""",
                            (row["asset_id"], ordn, out_rel, stats["width"], stats["height"],
                             stats["bytes"], stats["sha256"], value_id))
                file_id = cur.fetchone()[0]
    manifests.sync_for_asset(str(row["asset_id"]))
    return True, log, {"file_id": str(file_id), "path": out_rel, **stats}


def godot_render(job: dict) -> tuple[bool, str, dict]:
    return _render(job, "godot")


def python_render(job: dict) -> tuple[bool, str, dict]:
    return _render(job, "python")


def export_run(job: dict) -> tuple[bool, str, dict]:
    from . import exporter

    ok, log, summary = exporter.run_export(job["payload"],
                                           heartbeat=lambda: _heartbeat(job["id"]))
    run_id = job["payload"].get("run_id")
    if run_id:
        import json as _json

        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                """UPDATE export_runs SET status = %s, summary = %s::jsonb,
                          finished_at = now() WHERE id = %s""",
                ("succeeded" if ok else "failed", _json.dumps(summary), run_id))
    return ok, log, summary


def bulk_reset(job: dict) -> tuple[bool, str, dict]:
    """Un-verify all: clears approval flags in an explicit scope.
    payload: {tab_ids: [], subtab_ids: [], reset_files: bool, reset_caps: bool}"""
    p = job["payload"]
    tab_ids = p.get("tab_ids") or []
    sub_ids = p.get("subtab_ids") or []
    where, params = ["1=1"], []
    if sub_ids:
        where.append("a.subtab_id = ANY(%s::uuid[])"); params.append(sub_ids)
    elif tab_ids:
        where.append("s.tab_id = ANY(%s::uuid[])"); params.append(tab_ids)
    join = ("FROM files f JOIN assets a ON a.id = f.asset_id "
            "JOIN subtabs s ON s.id = a.subtab_id")
    counts = {}
    with db.get_conn() as conn, conn.cursor() as cur:
        if p.get("reset_files", True):
            # §54: the history keeps the revokes the bulk reset performs
            cur.execute(f"INSERT INTO approval_events "
                        f"(actor, measure, entity_id, approved, tab_id, "
                        f" subtab_id, asset_id, file_role) "
                        f"SELECT NULL, 'file', f.id, false, s.tab_id, "
                        f"       a.subtab_id, f.asset_id, f.role {join} "
                        f"WHERE f.approved AND {' AND '.join(where)}", params)
            cur.execute(f"UPDATE files SET approved = false, approved_by = NULL, "
                        f"updated_at = now() "
                        f"WHERE approved AND asset_id IN "
                        f"(SELECT f.asset_id {join} WHERE {' AND '.join(where)})",
                        params)
            counts["files_reset"] = cur.rowcount
        if p.get("reset_caps", True):
            capjoin = ("FROM capability_values cv JOIN assets a ON a.id = cv.asset_id "
                       "JOIN subtabs s ON s.id = a.subtab_id")
            cur.execute(f"INSERT INTO approval_events "
                        f"(actor, measure, entity_id, approved, tab_id, "
                        f" subtab_id, asset_id, cap_type_id) "
                        f"SELECT NULL, 'capability', cv.id, false, s.tab_id, "
                        f"       a.subtab_id, cv.asset_id, cv.type_id {capjoin} "
                        f"WHERE cv.approved AND {' AND '.join(where)}", params)
            cur.execute(f"UPDATE capability_values cv SET approved = false, "
                        f"approved_by = NULL, updated_at = now() "
                        f"WHERE cv.approved AND cv.asset_id IN "
                        f"(SELECT cv.asset_id {capjoin} "
                        f"WHERE {' AND '.join(where)})", params)
            counts["capabilities_reset"] = cur.rowcount
    if counts.get("files_reset") or counts.get("capabilities_reset"):
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                """SELECT DISTINCT a.subtab_id FROM files f
                   JOIN assets a ON a.id = f.asset_id
                   JOIN subtabs s ON s.id = a.subtab_id
                   WHERE """ + ' AND '.join(where), params)
            subs = [str(r[0]) for r in cur.fetchall()]
            cur.execute(
                """SELECT DISTINCT a.subtab_id FROM capability_values cv
                   JOIN assets a ON a.id = cv.asset_id
                   JOIN subtabs s ON s.id = a.subtab_id
                   WHERE """ + ' AND '.join(where), params)
            subs += [str(r[0]) for r in cur.fetchall()]
        manifests.sync_subtabs(subs)
    return True, "approval flags cleared", counts


def rebuild_run(job: dict) -> tuple[bool, str, dict]:
    """Adopt the library tree into the DB (M6 recovery). payload:
    {purge_orphans: bool}. The structured report rides back as summary."""
    from . import rebuild

    ok, logline, report = rebuild.run_rebuild(
        purge_orphans=bool(job["payload"].get("purge_orphans")),
        heartbeat=lambda: _heartbeat(job["id"]))
    return ok, logline, report


def retention_sweep(job: dict) -> tuple[bool, str, dict]:
    """Apply version retention to every asset (PLAN §68) after a global
    policy change."""
    from . import retention

    summary = retention.sweep(heartbeat=lambda: _heartbeat(job["id"]))
    return True, (f"retention: {summary['versions_purged']} version(s) "
                  f"purged on {summary['assets_purged']} asset(s)"), summary


HANDLERS = {"godot_render": godot_render, "python_render": python_render,
            "export": export_run, "bulk_reset": bulk_reset,
            "rebuild": rebuild_run, "retention_sweep": retention_sweep}

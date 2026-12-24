import asyncio
import contextlib
import hashlib
import logging
import os
import subprocess
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from . import (__version__, auth, config, db, editor_sessions, floorplans,
               instance_display, mcp_mode, mcpserver, mdns, migrations,
               name_normalization, validation, worker)
from .routers import (admin as admin_router, agents as agents_router,
                      assets as assets_router,
                      caps as caps_router,
                      codes as codes_router,
                      editor as editor_router,
                      export as export_router, files as files_router,
                      floorplans as floorplans_router,
                      jobs as jobs_router, links as links_router,
                      objects as objects_router,
                      raster as raster_router,
                      remote as remote_router,
                      reports as reports_router,
                      search as search_router,
                      settings as settings_router,
                      subtabs as subtabs_router, tabs as tabs_router,
                      templates as templates_router, users as users_router)

log = logging.getLogger("gam")

CANARY_TIMEOUT_S = 90


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.LIBRARY_ROOT.mkdir(parents=True, exist_ok=True)
    config.OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    config.RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    if db.wait_for_db(timeout_s=int(os.environ.get("GAM_DB_WAIT_S", "60"))):
        applied = migrations.run()
        log.info("migrations applied: %s", applied or "none (up to date)")
        if auth.ensure_bootstrap_admin():
            log.info("seeded bootstrap admin %r from GAM_USER (PLAN §33)",
                     config.ADMIN_USER)
        # §48: fold pre-rule typed names (spaces/case) to lowercase_underscore
        # in the DB and on disk. Idempotent; a failure retries next boot.
        try:
            name_normalization.apply()
        except Exception:
            log.exception("typed-name normalization failed; retrying next boot")
        # §37: mirror the enrollment gate into the sidecar's sentinel
        remote_router.refresh_sentinel()
    else:
        log.error("starting without DB; API routes that need it will report db:down")
    stop = asyncio.Event()
    tasks = []
    if os.environ.get("GAM_WORKER", "1") == "1":
        tasks.append(asyncio.create_task(worker.loop(stop)))
    # MCP session manager (streamable HTTP at /mcp): fresh per lifespan, the
    # SDK forbids re-running one instance (tests open several lifespans)
    async with mcpserver.make_session_manager().run():
        mdns.start_app_if_self()   # only in GAM_MDNS_ROLE=self installs (§23)
        try:
            yield
        finally:
            mdns.stop()
            editor_sessions.clear()
            stop.set()
            for t in tasks:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t


app = FastAPI(title="GAM", version=__version__, lifespan=lifespan, docs_url="/api/docs")
mcpserver.init_app(app)  # the MCP tools loop back into this ASGI app
app.add_middleware(auth.AuthMiddleware)
app.include_router(auth.router)
app.include_router(users_router.router)
app.include_router(tabs_router.router)
app.include_router(subtabs_router.router)
app.include_router(assets_router.router)
app.include_router(files_router.router)
app.include_router(objects_router.router)
app.include_router(editor_router.router)
app.include_router(raster_router.router)
app.include_router(search_router.router)
app.include_router(links_router.router)
app.include_router(caps_router.router)
app.include_router(floorplans_router.router)
app.include_router(jobs_router.router)
app.include_router(export_router.router)
app.include_router(settings_router.router)
app.include_router(templates_router.router)
app.include_router(admin_router.router)
app.include_router(remote_router.router)
app.include_router(reports_router.router)
app.include_router(codes_router.router)
app.include_router(agents_router.router)


@app.get("/api/health")
def health():
    up = db.db_up()
    payload = {"status": "ok" if up else "degraded", "version": __version__, "db": "up" if up else "down"}
    return JSONResponse(status_code=200 if up else 503, content=payload)


@app.get("/api/meta")
def meta():
    """Public bootstrap info: version, auth mode, validation ruleset."""
    return {
        "version": __version__,
        "auth_required": True,
        "ruleset": validation.ruleset_payload(),
        "paths": {
            "library": str(config.LIBRARY_ROOT),
            "output": str(config.OUTPUT_ROOT),
        },
        "godot": {"binary": config.GODOT_BIN, "runner": str(config.RUNNER_ROOT)},
        "mdns": mdns.publish_info(),   # LAN announcement (PLAN §23)
        # Floorplan editor dimension cap (PLAN §47), editable in Settings.
        "floorplan": {"max_dim": floorplans.max_dim()},
        # Banner label (PLAN §44): instance name plus the effective display
        # name (the Settings override, falling back to the instance name).
        "instance": {"name": instance_display.default_name(),
                     "display_name": instance_display.effective_name()},
    }


# ---------------------------------------------------------------------------
# M0 debug endpoint: prove headless Godot renders inside the running
# container. Replaced by the jobs worker in M4 (docs/PLAN.md §4.10).
# ---------------------------------------------------------------------------
@app.post("/api/admin/godot-canary")
def godot_canary():
    out_path = config.RUNTIME_DIR / f"canary-{int(time.time())}.png"
    cmd = [
        "xvfb-run", "-a", config.GODOT_BIN,
        "--headless", "--path", str(config.RUNNER_ROOT),
        "--display-driver", "x11",
        "--rendering-method", "gl_compatibility",
        "--script", "res://canary.gd",
        "--", "--out", str(out_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=CANARY_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return JSONResponse(status_code=500, content={"ok": False, "error": "timeout"})
    if proc.returncode != 0 or not out_path.exists() or out_path.stat().st_size == 0:
        return JSONResponse(status_code=500, content={
            "ok": False, "exit_code": proc.returncode,
            "stderr": (proc.stderr or "")[-2000:],
        })
    data = out_path.read_bytes()
    return {
        "ok": True,
        "path": str(out_path),
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "stdout": (proc.stdout or "")[-500:],
    }


# The shipped agent skill, read-only and public. Registered before the
# frontend mount so "/" does not swallow it.
app.mount("/skill", StaticFiles(directory=str(config.SKILL_DIR)), name="skill")

# Frontend shell (register AFTER API routes: the "/" mount catches the rest).
app.mount("/", StaticFiles(directory=str(config.FRONTEND_DIR), html=True), name="frontend")


class StaticNoCache(BaseHTTPMiddleware):
    """Always revalidate frontend shell files (HTML/JS/CSS): deployments change
    them together, and a browser mixing cached old files with new ones breaks
    silently. ETag revalidation keeps this cheap. /api/* keeps its own
    semantics (raw images carry ?t= cache-busters)."""

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        if not request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-cache"
        return response


app.add_middleware(StaticNoCache)


class CrossOriginIsolation(BaseHTTPMiddleware):
    """COOP/COEP only where they are needed: the hosted LibreSprite editor.
    Its Emscripten build uses pthreads, which need SharedArrayBuffer, which
    browsers grant only to cross-origin isolated pages. Scoped to the
    editor's wrapper page and its static folder so the rest of the app keeps
    normal embedding semantics."""

    PREFIXES = ("/libresprite-edit.html", "/libresprite/")

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        if request.url.path.startswith(self.PREFIXES):
            response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
            response.headers["Cross-Origin-Embedder-Policy"] = "require-corp"
            response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        return response


app.add_middleware(CrossOriginIsolation)


class MCPBridge:
    """Pure-ASGI edge for /mcp (streamable HTTP, PLAN §9): Basic auth with
    the same account as REST, then hand the scope to the MCP session
    manager. Added last so it is the outermost layer — SSE streams never
    touch the BaseHTTPMiddleware wrappers."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path", "") not in ("/mcp", "/mcp/"):
            return await self.app(scope, receive, send)
        # Settings > Agent / MCP can close the endpoint outright. Checked
        # before auth: while MCP is off nobody gets a challenge either. The
        # stdio bridge lands here too, it only forwards to this URL.
        if mcp_mode.mode() == "off":
            body = b'{"detail":"MCP is disabled (Settings > Agent / MCP)"}'
            await send({"type": "http.response.start", "status": 503,
                        "headers": [(b"content-type", b"application/json"),
                                    (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        manager = mcpserver.CURRENT_MANAGER
        if manager is None:  # lifespan not up (or torn down): not ready
            body = b'{"detail":"MCP endpoint not started."}'
            await send({"type": "http.response.start", "status": 503,
                        "headers": [(b"content-type", b"application/json"),
                                    (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        request = Request(scope, receive)
        if not auth.is_authorized(request):
            body = b'{"detail":"Authentication required (HTTP Basic)."}'
            await send({"type": "http.response.start", "status": 401,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"www-authenticate", b'Basic realm="GAM"'),
                            (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        await manager.handle_request(scope, receive, send)


app.add_middleware(MCPBridge)

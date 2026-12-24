"""/ws/editor plus the /api/editor relay surface.

A hosted editor page connects on /ws/editor with the GAM session cookie
and announces itself. The REST routes (and the MCP tools wrapping them)
drive that page over the socket: open, run an op batch, read the canvas as
PNG, save back into the asset pipeline.

Protocol, JSON text frames:

  page -> GAM  {"t":"hello","editor":"piskel","asset":"<uuid>",
                "ops":["set_pixels",...],"role":"live"|"worker"}
  GAM -> page  {"t":"ready","ok":true,"asset":...,"editor":...,"role":...,
                "ops":[...]}
  GAM -> page  {"t":"op","id":"<req>","ops":[{"op":"set_pixels","args":{}}]}
  page -> GAM  {"t":"result","id":"<req>","ok":true,"result":{...}}
               {"t":"result","id":"<req>","ok":false,"error":"..."}
  page -> GAM  {"t":"png","id":"<req>","data":"<base64>"}   (an
               export_png answer: shorthand for a result carrying the PNG)
  GAM -> page  {"t":"open","asset":"<uuid>"}
               a worker page also gets the document, since it has no GAM
               session to read it over REST:
               {"t":"open","asset":"<uuid>","document":{"name":...,
                "ext":".png","data":"<base64>"}}
  GAM -> page  {"t":"ping"}          heartbeat, every 15 s of silence
  page -> GAM  {"t":"pong"}          any frame counts as liveness

A {"t":"close"} frame is reserved for a forced close and is not sent by
this build: the page closes its own socket. A session is dropped after
three unanswered pings. Close codes: 4401 anonymous, 4400 bad hello or
malformed frame, 4403 no access to the asset's tab, 4408 heartbeat lost.

Worker token
------------
The headless worker pool (editor-worker/) has no account password, so
the socket also accepts the shared secret from GAM_EDITOR_WORKER_TOKEN,
presented as `Authorization: Bearer <token>` or as `?token=<token>`. The
compare is constant time and an empty or unset variable disables the
path. A token connection is narrower than a cookie one:

  * it may only register `role: "worker"` (4403 otherwise),
  * its hello must name the account it acts for: `"user_id": "<uuid>"`.
    The session registers for THAT account, so tab scopes and the
    session list show the named user, never the worker process,
  * an empty `asset` is allowed and marks a worker POOL CONTROLLER. It is
    not tied to one asset, advertises the editor names it can host in
    `ops`, and receives `{"t":"open","asset":...,"editor":...}` frames
    when GAM has no worker page for an asset yet.

A presented token is always checked: an invalid one is refused even when
a valid session cookie rides along. Without a token the cookie path is
unchanged, and an anonymous socket still closes 4401.
"""
import asyncio
import base64
import hmac
import json
import os

import httpx
from fastapi import (APIRouter, HTTPException, Request, WebSocket,
                     WebSocketDisconnect)
from pydantic import BaseModel

from .. import auth, db, editor_sessions, fsstore, scopes, sources
from ..deps import Conflict, Invalid

router = APIRouter()

HELLO_TIMEOUT_S = 15.0
WORKER_TOKEN_ENV = "GAM_EDITOR_WORKER_TOKEN"
OPEN_POLL_S = 0.1

# The source formats each hosted editor reads natively. A worker page gets
# anything else as the flattened PNG copy, the same route its REST reads take.
NATIVE_SOURCE_KINDS = {
    "piskel": frozenset({"piskel"}),
    "pixelorama": frozenset({"pxo"}),
    "libresprite": frozenset({"aseprite"}),
}

_DOC_QUERY = """SELECT a.name, a.source_path, f.path, f.original_path
                FROM assets a LEFT JOIN LATERAL (
                  SELECT path, original_path FROM files
                   WHERE asset_id = a.id AND role = 'final'
                   ORDER BY ordinal LIMIT 1) f ON TRUE
                WHERE a.id = %s"""


# --------------------------------------------------------------- helpers
def _missing_session(asset_id: str, role: str | None) -> HTTPException:
    return HTTPException(status_code=409, detail={
        "message": f"no editor session is connected for asset {asset_id}"
                   + (f" with role {role}" if role else ""),
        "hint": "open the asset in a hosted editor page first",
        "sessions": editor_sessions.list_sessions(),
    })


async def _spawn_worker(asset_id: str, editor: str = "") -> None:
    """Ask a worker pool controller to open a page, then wait for it.

    A no-op without a controller. The wait is bounded by the op timeout
    (GAM_EDITOR_TIMEOUT): the page boots the editor and registers itself
    on /ws/editor, exactly like a page a person opened.
    """
    controller = editor_sessions.pool_controller()
    if controller is None:
        return
    await _send(controller, {"t": "open", "asset": asset_id,
                             "editor": editor})
    loop = asyncio.get_running_loop()
    deadline = loop.time() + editor_sessions.default_timeout()
    while loop.time() < deadline:
        if editor_sessions.lookup(asset_id, "worker"):
            return
        await asyncio.sleep(OPEN_POLL_S)


async def _session_for(asset_id: str, role: str | None = None, *,
                       spawn: bool = False, editor: str = ""):
    session = editor_sessions.lookup(asset_id, role)
    if session is None and spawn:
        await _spawn_worker(asset_id, editor)
        session = editor_sessions.lookup(asset_id, role)
    if session is None:
        raise _missing_session(asset_id, role)
    return session


def _document(name: str, ext: str, data: bytes) -> dict:
    return {"name": name, "ext": ext,
            "data": base64.b64encode(data).decode("ascii")}


def _asset_document(asset_id: str, editor: str) -> dict | None:
    """The asset's document for a worker page, or None when it has none.

    A worker page has no GAM session, so it cannot read the REST API at
    boot. The open frame carries the bytes instead. This read mirrors the
    wrapper's REST order: the stored source when the editor reads that
    format, else the flattened PNG copy, else the final's PNG.
    """
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(_DOC_QUERY, (asset_id,))
        row = cur.fetchone()
    if not row:
        return None
    name, src_rel, work_rel, orig_rel = row
    # a final's original document is the legacy source slot (get_source)
    if not src_rel and orig_rel and sources.kind_from_path(orig_rel):
        src_rel = orig_rel
    if src_rel:
        p = fsstore.resolve(src_rel)
        if p.is_file():
            data = p.read_bytes()
            kind = sources.kind_from_path(src_rel)
            if kind in NATIVE_SOURCE_KINDS.get(editor.strip().lower(), ()):
                return _document(name, sources.SOURCE_EXT.get(kind, p.suffix),
                                 data)
            try:
                png, _meta = sources.to_png(kind, data)
            except sources.ConvertError:
                png = None                    # no preview: use the final
            if png:
                return _document(name, ".png", png)
    if work_rel:
        p = fsstore.resolve(work_rel)
        if p.is_file():
            return _document(name, ".png", p.read_bytes())
    return None


def _open_frame(session, asset_id: str) -> dict:
    """The open frame for one session. Worker pages also get the document:
    they cannot read it over REST."""
    frame = {"t": "open", "asset": asset_id}
    if session.role == "worker" and asset_id:
        document = _asset_document(asset_id, session.editor)
        if document:
            frame["document"] = document
    return frame


def _clean_ops(ops) -> list[dict]:
    if not isinstance(ops, list) or not ops:
        raise Invalid([{"field": "ops", "code": "empty",
                        "message": "send at least one op"}])
    out = []
    for i, op in enumerate(ops):
        if not isinstance(op, dict) or not isinstance(op.get("op"), str) \
                or not op["op"].strip():
            raise Invalid([{"field": f"ops[{i}]", "code": "bad_op",
                            "message": 'each op is {"op": "<name>", "args": {}}'}])
        args = op.get("args") or {}
        if not isinstance(args, dict):
            raise Invalid([{"field": f"ops[{i}].args", "code": "bad_args",
                            "message": "args must be an object"}])
        out.append({"op": op["op"].strip(), "args": args})
    return out


def _check_supported(session, ops: list[dict]) -> None:
    if not session.ops:
        return                      # the page did not advertise a subset
    missing = [o["op"] for o in ops if o["op"] not in session.ops]
    if missing:
        raise Conflict(
            f"{session.editor} does not support {', '.join(missing)} "
            f"(it advertises {', '.join(sorted(session.ops))})")


async def _relay(session, ops: list[dict]):
    """Run one batch, mapping relay failures onto HTTP errors."""
    _check_supported(session, ops)
    try:
        return await editor_sessions.request(session, ops)
    except editor_sessions.EditorTimeout as exc:
        raise HTTPException(status_code=504, detail=str(exc))
    except editor_sessions.EditorGone as exc:
        raise Conflict(str(exc))
    except editor_sessions.EditorError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


def _b64(value) -> str:
    """Pull base64 bytes out of a result shape (string, data or png key).
    A data URL prefix is dropped, browsers hand those out."""
    text = ""
    if isinstance(value, str):
        text = value
    elif isinstance(value, dict):
        for key in ("png_base64", "data", "png"):
            v = value.get(key)
            if isinstance(v, str) and v:
                text = v
                break
    if text.startswith("data:") and "," in text:
        text = text.split(",", 1)[1]
    return text


def _decode(b64: str, what: str) -> bytes:
    try:
        raw = base64.b64decode("".join(b64.split()), validate=True)
    except (ValueError, TypeError):
        raise HTTPException(status_code=502,
                            detail=f"the editor returned invalid {what} data")
    if not raw:
        raise HTTPException(status_code=502,
                            detail=f"the editor returned no {what}")
    return raw


class OpenBody(BaseModel):
    editor: str = ""


class EditBody(BaseModel):
    ops: list
    mode: str = "auto"


# ---------------------------------------------------------------- sockets
def _presented_token(ws: WebSocket) -> str:
    """The worker secret from the Authorization header or ?token=."""
    header = ws.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return (ws.query_params.get("token") or "").strip()


def _worker_token_ok(token: str) -> bool:
    expected = os.environ.get(WORKER_TOKEN_ENV, "") or ""
    if not expected or not token:
        return False                    # unset disables, never a wildcard
    return hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))


@router.websocket("/ws/editor")
async def editor_socket(ws: WebSocket):
    await ws.accept()
    token = _presented_token(ws)
    via_token = bool(token)
    if via_token and not _worker_token_ok(token):
        await ws.close(code=4401)
        return
    user = None
    if not via_token:
        user = auth.get_user_by_token(ws.cookies.get(auth.COOKIE_NAME) or "")
        if user is None:
            await ws.close(code=4401)
            return
    session = None
    try:
        try:
            hello = await asyncio.wait_for(ws.receive_json(),
                                          timeout=HELLO_TIMEOUT_S)
        except (asyncio.TimeoutError, WebSocketDisconnect, json.JSONDecodeError):
            return
        error = _hello_error(hello, via_token)
        if error:
            await ws.send_json({"t": "error", "error": error})
            await ws.close(code=4400)
            return
        role = hello.get("role") or "live"
        if via_token and role != "worker":
            await ws.send_json({"t": "error",
                                "error": "token connections register "
                                         "role=worker only"})
            await ws.close(code=4403)
            return
        if via_token:
            # The worker process has no account of its own: it acts for the
            # user named in the hello, and every scope check uses that user.
            user = auth.get_user_by_id(str(hello.get("user_id") or "").strip())
            if user is None:
                await ws.send_json({"t": "error", "error": "unknown user_id"})
                await ws.close(code=4403)
                return
        asset_id = str(hello["asset"]).strip()
        if asset_id:                    # empty = worker pool controller
            try:
                scopes.require(user, scopes.tab_of_asset(asset_id), "view")
            except HTTPException:
                await ws.send_json({"t": "error",
                                    "error": "no access to this asset"})
                await ws.close(code=4403)
                return
        session = editor_sessions.EditorSession(
            editor=str(hello["editor"]).strip()[:64],
            asset_id=asset_id,
            user_id=user["id"],
            username=user["username"],
            role=role,
            ops=frozenset(str(o) for o in hello.get("ops") or []),
            send=ws.send_json,
        )
        editor_sessions.register(session)
        await ws.send_json({"t": "ready", "ok": True,
                            "asset": session.asset_id,
                            "editor": session.editor, "role": session.role,
                            "ops": sorted(session.ops)})
        await _serve(ws, session)
    except WebSocketDisconnect:
        pass
    finally:
        if session is not None:
            editor_sessions.unregister(session)


def _hello_error(hello, via_token: bool = False) -> str | None:
    if not isinstance(hello, dict) or hello.get("t") != "hello":
        return "the first frame must be a hello"
    if not isinstance(hello.get("editor"), str) or not hello["editor"].strip():
        return "hello needs an editor name"
    asset = hello.get("asset")
    if not isinstance(asset, str) or (not asset.strip() and not via_token):
        return "hello needs an asset id"
    if (hello.get("role") or "live") not in editor_sessions.ROLES:
        return f"role must be one of {', '.join(editor_sessions.ROLES)}"
    if via_token and not (isinstance(hello.get("user_id"), str)
                          and hello["user_id"].strip()):
        return "token connections name the user_id they act for"
    ops = hello.get("ops") or []
    if not isinstance(ops, list) or not all(isinstance(o, str) for o in ops):
        return "ops must be a list of op names"
    return None


async def _serve(ws: WebSocket, session) -> None:
    """Receive loop: dispatch result frames, answer heartbeats."""
    missed = 0
    while True:
        try:
            msg = await asyncio.wait_for(
                ws.receive_json(), timeout=editor_sessions.PING_INTERVAL_S)
        except asyncio.TimeoutError:
            missed += 1
            if missed >= editor_sessions.MAX_MISSED_PINGS:
                await ws.close(code=4408)
                return
            await ws.send_json({"t": "ping"})
            continue
        except json.JSONDecodeError:
            await ws.send_json({"t": "error", "error": "frames must be JSON"})
            await ws.close(code=4400)
            return
        missed = 0                      # any frame proves the page is alive
        if not isinstance(msg, dict):
            continue
        kind = msg.get("t")
        if kind == "result":
            editor_sessions.resolve(session, msg)
        elif kind == "png":
            session.last_png = msg.get("data")
            editor_sessions.resolve(session, {
                "id": msg.get("id"), "ok": True,
                "result": {"png_base64": msg.get("data")}})
        elif kind == "error":
            editor_sessions.resolve(session, {
                "id": msg.get("id"), "ok": False,
                "error": msg.get("error") or "the editor reported an error"})
        # pong and unknown frame types need no action


# ------------------------------------------------------------------ REST
@router.get("/api/editor/sessions")
def list_editor_sessions():
    """Connected editor pages: asset id, editor, role, user and ops."""
    return editor_sessions.list_sessions()


@router.post("/api/editor/{asset_id}/open")
async def open_in_editor(asset_id: str, request: Request,
                         body: OpenBody | None = None):
    """Focus the asset's live editor page (sends it an open frame). With no
    page connected, the worker pool is asked to open one."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    wanted = (body.editor if body else "") or ""
    session = await _session_for(asset_id, spawn=True, editor=wanted)
    if wanted and session.editor.lower() != wanted.lower():
        raise HTTPException(status_code=409, detail={
            "message": f"the editor connected for this asset is "
                       f"{session.editor}, not {wanted}",
            "sessions": editor_sessions.list_sessions()})
    await _send(session, _open_frame(session, asset_id))
    return {"ok": True, "asset_id": asset_id, "editor": session.editor,
            "role": session.role, "ops": sorted(session.ops)}


async def _send(session, frame: dict) -> None:
    try:
        await session.send(frame)
    except Exception as exc:
        raise Conflict(f"could not reach the editor session: {exc}") from exc


@router.post("/api/editor/{asset_id}/edit")
async def editor_edit(asset_id: str, body: EditBody, request: Request):
    """Send one op batch to the asset's editor. mode picks the session
    role: auto (live first), live or headless (a worker page)."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    mode = body.mode or "auto"
    if mode not in ("auto", "live", "headless"):
        raise Invalid([{"field": "mode", "code": "bad_mode",
                        "message": "mode must be auto, live or headless"}])
    ops = _clean_ops(body.ops)
    role = {"live": "live", "headless": "worker"}.get(mode)
    session = await _session_for(asset_id, role, spawn=mode != "live")
    result = await _relay(session, ops)
    return {"ok": True, "asset_id": asset_id, "editor": session.editor,
            "role": session.role, "result": result}


@router.get("/api/editor/{asset_id}/png")
async def editor_read_png(asset_id: str, request: Request):
    """The editor's current canvas as base64 PNG (JSON, never binary)."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "view")
    session = await _session_for(asset_id)
    result = await _relay(session, [{"op": "export_png", "args": {}}])
    data = _b64(result) or session.last_png or ""
    raw = _decode(data, "PNG")
    return {"asset_id": asset_id, "editor": session.editor,
            "png_base64": data, "bytes": len(raw)}


@router.post("/api/editor/{asset_id}/save")
async def editor_save(asset_id: str, request: Request):
    """Ask the editor to save, then push the bytes through the normal upload
    pipeline: a PNG becomes the game art, a document the final's original.
    This mirrors what the hosted wrapper pages do from the browser."""
    scopes.require_request(request, scopes.tab_of_asset(asset_id), "edit")
    session = await _session_for(asset_id)
    result = await _relay(session, [{"op": "save", "args": {}}])
    data = _b64(result)
    raw = _decode(data, "save")
    ext = ".png"
    if isinstance(result, dict):
        name = str(result.get("filename") or "")
        ext = str(result.get("ext") or "") or (
            f".{name.rsplit('.', 1)[1]}" if "." in name else ext)
    is_png = len(raw) > 1 and raw[0] == 0x89 and raw[1] == 0x50
    row = await upload_back(request, asset_id, raw, ext, is_png)
    return {"ok": True, "asset_id": asset_id,
            "kind": "png" if is_png else "document", "file": row}


async def upload_back(request: Request, asset_id: str, data: bytes,
                      ext: str, is_png: bool) -> dict:
    """POST the saved bytes to /api/assets/{id}/files in-process.

    The loopback keeps the one upload path (archive, row update, mirror
    sync, retention) and its own permission and tab-scope checks. Calling
    uploads.save_upload here instead would skip those, so it is the HTTP
    route every hosted editor already saves through. The raster tier reuses
    it for the same reason.
    """
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT name FROM assets WHERE id = %s", (asset_id,))
        row = cur.fetchone()
    if not row:
        raise Conflict("asset not found")
    name = row[0]
    if is_png:
        files = {"file": (f"{name}.png", data, "image/png")}
    else:
        files = {"source_file": (f"{name}{ext or '.bin'}", data,
                                 "application/octet-stream")}
    headers = {}
    if request.headers.get("authorization"):
        headers["authorization"] = request.headers["authorization"]
    if request.headers.get("cookie"):
        headers["cookie"] = request.headers["cookie"]
    transport = httpx.ASGITransport(app=request.app)
    async with httpx.AsyncClient(transport=transport, headers=headers,
                                base_url="http://gam.loopback",
                                timeout=300) as client:
        resp = await client.post(f"/api/assets/{asset_id}/files",
                                 files=files, data={"role": "final"})
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail")
        except ValueError:
            detail = resp.text
        raise HTTPException(status_code=resp.status_code, detail=detail)
    return resp.json()

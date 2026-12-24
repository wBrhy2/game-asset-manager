"""Connected editor sessions: the relay half of editor control.

A hosted editor page opens a WebSocket to GAM and announces itself with a
hello frame. The registry below keeps those sessions in process memory,
keyed by asset id. Agent-facing calls (REST, or the MCP tools wrapping it)
look a session up and send an op batch over it. Each batch carries a
request id, and the page's result frame resolves the waiting future.

The registry is process-local on purpose: no DB rows, no shared state. GAM
runs one app process, and a session lives exactly as long as its socket.
A multi-process deployment would need a broker, which is out of scope.

One special shape: a worker POOL CONTROLLER registers with an empty
asset_id. It is not tied to one asset. It advertises the editor names it
can host in ops and receives open frames (the editor router asks it to
start a page when an asset has no worker session yet).
"""
import asyncio
import os
import threading
import time
import uuid
from dataclasses import dataclass, field

ROLES = ("live", "worker")
PING_INTERVAL_S = 15.0
MAX_MISSED_PINGS = 3
DEFAULT_TIMEOUT_S = 30.0


def default_timeout() -> float:
    """Op batch timeout. GAM_EDITOR_TIMEOUT tunes it for slow renders."""
    try:
        return max(0.1, float(os.environ.get("GAM_EDITOR_TIMEOUT",
                                            str(DEFAULT_TIMEOUT_S))))
    except ValueError:
        return DEFAULT_TIMEOUT_S


class EditorTimeout(Exception):
    """The editor did not answer an op batch in time."""

    def __init__(self, asset_id: str, timeout: float):
        self.asset_id, self.timeout = asset_id, timeout
        super().__init__(
            f"the editor session for asset {asset_id} did not answer "
            f"within {timeout:g}s")


class EditorGone(Exception):
    """The editor disconnected while a request was pending."""


class EditorError(Exception):
    """The editor itself refused or failed an op."""


@dataclass(eq=False)
class EditorSession:
    """One connected editor page.

    eq=False keeps identity hashing: two sessions may carry equal fields,
    and only the object itself is ever removed from the registry.
    """
    editor: str
    asset_id: str
    user_id: str
    role: str
    ops: frozenset
    send: object                          # async callable(dict) -> None
    username: str = ""
    connected_at: float = field(default_factory=time.time)
    last_png: str | None = None
    pending: dict = field(default_factory=dict)   # request id -> Future

    def summary(self) -> dict:
        """JSON-safe row for the session list and for 409 details."""
        return {"asset_id": self.asset_id, "editor": self.editor,
                "role": self.role, "user_id": self.user_id,
                "username": self.username, "ops": sorted(self.ops),
                "pending": len(self.pending),
                "connected_s": round(time.time() - self.connected_at)}


_LOCK = threading.Lock()
_SESSIONS: dict[str, list[EditorSession]] = {}


def register(session: EditorSession) -> None:
    with _LOCK:
        _SESSIONS.setdefault(session.asset_id, []).append(session)


def unregister(session: EditorSession) -> None:
    """Remove the session and fail every request still waiting on it."""
    with _LOCK:
        rows = _SESSIONS.get(session.asset_id) or []
        if session in rows:
            rows.remove(session)
        if not rows:
            _SESSIONS.pop(session.asset_id, None)
    _fail_pending(session, EditorGone(
        f"the editor session for asset {session.asset_id} disconnected"))


def lookup(asset_id: str, role: str | None = None) -> EditorSession | None:
    """The session to drive for one asset.

    A live page wins over a worker for the same asset, and the newest
    connection wins within a role. role narrows to exactly that kind.
    """
    with _LOCK:
        rows = [s for s in _SESSIONS.get(asset_id, [])
                if role is None or s.role == role]
    if not rows:
        return None
    return sorted(rows, key=lambda s: (s.role != "live", -s.connected_at))[0]


def pool_controller() -> EditorSession | None:
    """The newest connected worker pool controller, if any.

    A controller is a worker session that is not bound to one asset
    (asset_id ""). It advertises the editor names it can host in ops and
    receives open frames, never op batches. The editor router uses it to
    spawn a page when an asset has no session yet.
    """
    with _LOCK:
        rows = [s for group in _SESSIONS.values() for s in group
                if s.role == "worker" and not s.asset_id]
    return max(rows, key=lambda s: s.connected_at) if rows else None


def list_sessions() -> list[dict]:
    with _LOCK:
        rows = [s for group in _SESSIONS.values() for s in group]
    return [s.summary() for s in sorted(rows, key=lambda s: (s.asset_id,
                                                            -s.connected_at))]


def clear() -> None:
    """Drop every session. Called on app shutdown, so a stale socket can
    never outlive its lifespan."""
    with _LOCK:
        rows = [s for group in _SESSIONS.values() for s in group]
        _SESSIONS.clear()
    for s in rows:
        _fail_pending(s, EditorGone("the editor relay shut down"))


def _fail_pending(session: EditorSession, exc: Exception) -> None:
    for fut in list(session.pending.values()):
        if not fut.done():
            fut.set_exception(exc)
    session.pending.clear()


def resolve(session: EditorSession, message: dict) -> None:
    """Answer a pending request from a result frame. Unknown ids are
    ignored: a late answer after a timeout must not crash the socket."""
    fut = session.pending.get(str(message.get("id") or ""))
    if fut is None or fut.done():
        return
    fut.set_result({"ok": bool(message.get("ok")),
                    "result": message.get("result"),
                    "error": message.get("error")})


async def request(session: EditorSession, ops: list[dict],
                  timeout: float | None = None):
    """Send one op batch and await its result.

    Raises EditorTimeout when the page stays silent, EditorGone when it
    disconnects first, and EditorError when it answers ok=false.
    """
    if not ops:
        raise ValueError("ops must not be empty")
    timeout = default_timeout() if timeout is None else timeout
    req_id = uuid.uuid4().hex
    fut = asyncio.get_running_loop().create_future()
    session.pending[req_id] = fut
    try:
        try:
            await session.send({"t": "op", "id": req_id, "ops": ops})
        except Exception as exc:      # the socket closed under us
            raise EditorGone(
                f"could not reach the editor session for asset "
                f"{session.asset_id}: {exc}") from exc
        try:
            reply = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise EditorTimeout(session.asset_id, timeout) from None
    finally:
        session.pending.pop(req_id, None)
    if not reply["ok"]:
        raise EditorError(str(reply.get("error") or "the editor failed the op"))
    return reply["result"]

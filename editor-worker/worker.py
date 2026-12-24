#!/usr/bin/env python3
"""GAM editor worker: headless Chromium pages for the editor relay.

GAM asks this process to open hosted editor pages for an asset. It keeps one
warm browser page and grows to GAM_EDITOR_SESSIONS_MAX when jobs arrive,
then reaps idle extras. The process itself connects to GAM on /ws/editor as
a worker POOL CONTROLLER (role worker, empty asset, the editor names it can
host in "ops") and receives {"t":"open","asset":...,"editor":...} frames.
Each opened page is the normal hosted editor URL with ?worker=1, so the page
registers as a worker session and serves the op relay.

Configuration (see README.md and the compose service for the defaults):
  GAM_URL                    http://app:8420
  GAM_EDITOR_WORKER_TOKEN    shared secret, must match the app's value
  GAM_EDITOR_WORKER_USER     uuid of the account the pool acts for
  GAM_EDITOR_SESSIONS_MAX    4    total pages, 0 disables headless editing
  GAM_EDITOR_WARM           1    warm pages kept ready
  GAM_EDITOR_IDLE_REAP      120  seconds before an idle extra page closes
"""
import asyncio
import contextlib
import json
import logging
import os
import signal
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

from wsclient import WSError, WSClient

try:                                  # the runtime image ships Playwright
    from playwright.async_api import async_playwright
except ImportError:                   # see README.md for the exact dependency
    async_playwright = None

log = logging.getLogger("gam-editor-worker")

GAM_URL = (os.environ.get("GAM_URL") or "http://app:8420").rstrip("/")
TOKEN = (os.environ.get("GAM_EDITOR_WORKER_TOKEN") or "").strip()
USER_ID = (os.environ.get("GAM_EDITOR_WORKER_USER") or "").strip()


def _number(name: str, default, kind=int):
    try:
        return kind(os.environ.get(name, "") or default)
    except ValueError:
        log.warning("%s is not a number, using %s", name, default)
        return kind(default)


SESSIONS_MAX = max(0, _number("GAM_EDITOR_SESSIONS_MAX", 4))
WARM = max(0, _number("GAM_EDITOR_WARM", 1))
IDLE_REAP = max(1.0, _number("GAM_EDITOR_IDLE_REAP", 120, float))

# Editor names GAM may ask for, mapped to the hosted wrapper page. The first
# entry is the default when an open frame names none. The pages are GAM's own
# (frontend/*-edit.html), so a page update applies here without a rebuild.
EDITOR_PAGES = {
    "piskel": "piskel-edit.html",
    "pixelorama": "pixelorama-edit.html",
    "libresprite": "libresprite-edit.html",
    "blockbench": "blockbench-edit.html",
}
DEFAULT_EDITOR = next(iter(EDITOR_PAGES))

BLANK = Path(__file__).resolve().with_name("blank.html").as_uri()


def ws_url() -> str:
    parts = urlsplit(GAM_URL)
    scheme = "wss" if parts.scheme == "https" else "ws"
    return f"{scheme}://{parts.netloc}/ws/editor"


class Slot:
    """One browser page: a warm blank page or a loaded editor for an asset."""

    def __init__(self, page):
        self.page = page
        self.asset = ""
        self.last_used = time.time()

    def touch(self) -> None:
        self.last_used = time.time()


def _watch_activity(slot: Slot):
    """Best effort: the page's relay traffic counts as use, so a busy page
    is never reaped. Older Playwright builds without these events fall back
    to open-time tracking."""
    def on_ws(ws):
        try:
            ws.on("framesent", lambda _payload: slot.touch())
            ws.on("framereceived", lambda _payload: slot.touch())
        except Exception:
            pass
    return on_ws


class Pool:
    def __init__(self):
        self._pw = None
        self.browser = None
        self.context = None
        self.slots: list[Slot] = []
        self._lock = asyncio.Lock()

    async def _start(self) -> None:
        if self.browser is not None:
            return
        self._pw = await async_playwright().start()
        self.browser = await self._pw.chromium.launch(
            headless=True,
            args=[
                # WebGL without a GPU, for the Godot-based editors
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
                # the container's /dev/shm is small
                "--disable-dev-shm-usage",
            ])
        self.context = await self.browser.new_context()
        # The page-side relay reads these two cookies (see README.md). The
        # worker token never appears in a URL, so it stays out of logs.
        await self.context.add_cookies([
            {"name": "gam_worker_token", "value": TOKEN, "url": GAM_URL},
            {"name": "gam_worker_user", "value": USER_ID, "url": GAM_URL},
        ])

    async def _new_page(self) -> Slot:
        page = await self.context.new_page()
        slot = Slot(page)
        page.on("websocket", _watch_activity(slot))
        await page.goto(BLANK)
        self.slots.append(slot)
        return slot

    async def _ensure_warm(self) -> None:
        idle = sum(1 for s in self.slots if not s.asset)
        while idle < min(WARM, SESSIONS_MAX) and len(self.slots) < SESSIONS_MAX:
            await self._new_page()
            idle += 1

    async def open(self, asset: str, editor: str) -> None:
        """Load the editor page for one asset into a warm or new page."""
        if not asset:
            return
        name = (editor or DEFAULT_EDITOR).lower()
        page_name = EDITOR_PAGES.get(name)
        if page_name is None:
            log.warning("no hosted page for editor %r, ignoring", editor)
            return
        async with self._lock:
            existing = next((s for s in self.slots if s.asset == asset), None)
            if existing is not None:
                existing.touch()
                return
            await self._start()
            await self._ensure_warm()
            slot = next((s for s in self.slots if not s.asset), None)
            if slot is None and len(self.slots) < SESSIONS_MAX:
                slot = await self._new_page()
            if slot is None:
                # Every page holds a session. Never steal one: GAM's request
                # waits for the reaper or for a page to disconnect.
                log.warning("pool full (%d pages), ignoring the open request "
                            "for %s", len(self.slots), asset)
                return
            url = f"{GAM_URL}/{page_name}?asset={quote(asset)}&worker=1"
            slot.asset = asset
            slot.touch()
            log.info("open %s in %s", asset, page_name)
            try:
                await slot.page.goto(url, wait_until="domcontentloaded")
            except Exception:
                log.exception("could not load %s", url)
                slot.asset = ""
                with contextlib.suppress(Exception):
                    await slot.page.goto(BLANK)

    async def reap(self) -> None:
        """Close idle extra pages, keep GAM_EDITOR_WARM ready."""
        while True:
            await asyncio.sleep(max(1.0, min(15.0, IDLE_REAP / 4)))
            if self.browser is None:
                continue
            async with self._lock:
                now = time.time()
                for slot in list(self.slots):
                    if (slot.asset and now - slot.last_used > IDLE_REAP
                            and len(self.slots) > WARM):
                        log.info("reaping idle %s", slot.asset)
                        self.slots.remove(slot)
                        with contextlib.suppress(Exception):
                            await slot.page.close()
                await self._ensure_warm()

    async def stop(self) -> None:
        for slot in self.slots:
            with contextlib.suppress(Exception):
                await slot.page.close()
        self.slots.clear()
        if self.context is not None:
            with contextlib.suppress(Exception):
                await self.context.close()
        if self.browser is not None:
            with contextlib.suppress(Exception):
                await self.browser.close()
        if self._pw is not None:
            with contextlib.suppress(Exception):
                await self._pw.stop()


async def controller(pool: Pool, stop: asyncio.Event,
                     tasks: set) -> None:
    """Hold the pool's control socket to GAM and dispatch open frames."""
    attempt = 0
    while not stop.is_set():
        ws = None
        try:
            # The header keeps the token out of GAM's access log.
            ws = await WSClient.connect(
                ws_url(), headers={"Authorization": f"Bearer {TOKEN}"})
            await ws.send(json.dumps({
                "t": "hello", "editor": "pool", "asset": "",
                "ops": list(EDITOR_PAGES), "role": "worker",
                "user_id": USER_ID}))
            ready = json.loads(await asyncio.wait_for(ws.recv(), 30))
            if ready.get("t") != "ready" or not ready.get("ok"):
                raise WSError(f"the pool hello was refused: {ready}")
            attempt = 0
            log.info("pool controller registered (%s)",
                     ", ".join(EDITOR_PAGES))
            while not stop.is_set():
                msg = json.loads(await asyncio.wait_for(ws.recv(), 60))
                kind = msg.get("t")
                if kind == "open":
                    # Loading a page can take a while: never block pings.
                    job = asyncio.create_task(pool.open(
                        str(msg.get("asset") or ""),
                        str(msg.get("editor") or "")))
                    tasks.add(job)
                    job.add_done_callback(tasks.discard)
                elif kind == "ping":
                    await ws.send(json.dumps({"t": "pong"}))
        except asyncio.CancelledError:
            raise
        except (WSError, OSError, asyncio.TimeoutError, json.JSONDecodeError) as exc:
            log.warning("worker channel lost: %s", exc)
        finally:
            if ws is not None:
                with contextlib.suppress(Exception):
                    await ws.close()
        attempt += 1
        if not stop.is_set():
            await asyncio.sleep(min(30, 2 ** min(attempt, 5)))


async def run() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    pool = Pool()
    tasks: set = set()
    control = asyncio.create_task(controller(pool, stop, tasks))
    reaper = asyncio.create_task(pool.reap())
    await stop.wait()
    for task in (control, reaper):
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    for task in list(tasks):
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    await pool.stop()
    log.info("editor worker stopped")


def main() -> int:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    if not TOKEN or not USER_ID:
        log.warning("editor worker idle: set GAM_EDITOR_WORKER_TOKEN and "
                    "GAM_EDITOR_WORKER_USER (the acting account's uuid) to "
                    "enable headless editing")
        while True:
            time.sleep(3600)
    if SESSIONS_MAX == 0:
        log.info("headless editing disabled (GAM_EDITOR_SESSIONS_MAX=0)")
        while True:
            time.sleep(3600)
    if async_playwright is None:
        log.error("Playwright is not installed in this image: "
                  "pip install playwright && playwright install chromium")
        return 1
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

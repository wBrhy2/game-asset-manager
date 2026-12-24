"use strict";
/* GAM host for the vendored LibreSprite web editor (PLAN §79, GAM-FORK.md).
 *
 * No iframe: this page is the Emscripten shell. Before the runtime loads we
 * install Module.GAM, which the fork's C++ bridge reads
 * (libresprite/src/app/gam_bridge.cpp):
 *   openPath  the asset document, written into the editor's file system
 *   savePath  where Save As writes
 *   saveDone  receives the saved bytes and uploads them to GAM
 *   executeOp the editor MCP relay's op dispatcher (docs/plans/editor-mcp-plan.md)
 * A saved document goes back as the asset's content (the server derives the
 * PNG preview); a saved PNG publishes game art. The session, the checkout
 * and the version trail all stay here, like the other hosted editors.
 */
const assetId = new URLSearchParams(location.search).get("asset");
/* Worker mode (the headless editor pool, editor-worker/): ?worker=1 means
 * this page has no GAM session. The pool sets two cookies, the relay
 * authenticates with the token, and documents arrive in open frames
 * instead of the REST API. */
const workerMode = new URLSearchParams(location.search).get("worker") === "1";
const $ = (s) => document.querySelector(s);
const { jget, holdCheckout } = window.EditorHost;
const statusEl = $("#pe-status");
const titleEl = $("#pe-title");
const hintEl = $("#pe-hint");

const state = { me: null, asset: null, canWrite: false, saveExt: ".aseprite" };

/* Resolves once the Emscripten runtime has run bootBridge. */
let markEditorReady = () => {};
const editorReady = new Promise((resolve) => { markEditorReady = resolve; });

function setStatus(text, isError) {
  statusEl.textContent = text || "";
  statusEl.classList.toggle("error", !!isError);
}

/* The document to open: the stored one when the editor can read it, else the
 * flattened PNG copy, else the game art, else nothing (start empty). */
async function loadDocument() {
  const r = await fetch(`/api/assets/${assetId}/source`);
  if (r.ok) {
    const kind = r.headers.get("x-source-kind") || "";
    const bytes = new Uint8Array(await r.arrayBuffer());
    if (kind === "aseprite") return { bytes, ext: ".aseprite" };
    const png = await fetch(`/api/assets/${assetId}/source.png`);
    if (png.ok) return { bytes: new Uint8Array(await png.arrayBuffer()), ext: ".png" };
    return null;
  }
  if (r.status !== 409) throw new Error(`could not read the document (${r.status})`);
  const files = await jget(`/api/assets/${assetId}/files`);
  const fin = files.find((f) => f.role === "final");
  if (!fin) return null;
  const raw = await fetch(`/api/files/${fin.id}/raw`);
  return { bytes: new Uint8Array(await raw.arrayBuffer()), ext: ".png" };
}

/* Set while an agent save op runs: that op's answer already carries the
 * bytes to GAM's server-side save route, so the page's saveDone hook must
 * not upload the same file a second time. */
let inAgentSave = false;

async function onSaved(path, bytes) {
  if (inAgentSave) return;
  if (workerMode) return;   // no session: the relay carries the save answer
  if (!state.canWrite) return setStatus("read-only: this account cannot save", true);
  try {
    const isPng = bytes.length > 1 && bytes[0] === 0x89 && bytes[1] === 0x50;
    setStatus("saving to GAM...");
    const fd = new FormData();
    fd.append("role", "final");
    let row;
    if (isPng) {
      fd.append("file", new Blob([bytes], { type: "image/png" }),
                `${state.asset.name}.png`);
    } else {
      const ext = (path.split(".").pop() || "aseprite").toLowerCase();
      fd.append("source_file", new Blob([bytes]), `${state.asset.name}.${ext}`);
    }
    row = await jget(`/api/assets/${assetId}/files`, { method: "POST", body: fd });
    setStatus(`saved to GAM (${row.width}x${row.height})`
      + (row.version ? ` - previous version archived as ${row.version}`
                     : " - first version"));
  } catch (e) {
    setStatus(`save failed: ${e.message}`, true);
  }
}

/* The C++ dispatcher (gam_execute_op) is the op implementation. cwrap is the
 * only runtime method the wasm build exports, so the binding goes through it.
 * A missing export leaves the relay off, the editor page keeps working. */
function installOpDispatcher() {
  try {
    const callOp = Module.cwrap("gam_execute_op", "string", ["string", "string"]);
    Module.GAM.executeOp = (op, args) => {
      let text;
      try {
        text = callOp(String(op), JSON.stringify(args || {}));
      } catch (e) {
        return { ok: false, error: String((e && e.message) || e) };
      }
      try {
        return JSON.parse(text);
      } catch {
        return { ok: false, error: "the editor returned an unreadable op answer" };
      }
    };
  } catch (e) {
    console.warn("editor op dispatcher not installed:", e);
  }
}

let bridgeReady = false;
let pendingDocument = null;

/* Write a document into MEMFS and point the bridge at it. The C++ side reads
 * openPath when its file dialogs run. */
function writeDocument(bytes, ext) {
  const fs = (typeof FS !== "undefined") ? FS : Module.FS;
  if (!fs) throw new Error("the editor runtime has no file system");
  ext = (ext || ".png").toLowerCase();
  const path = "/gam/in" + ext;
  fs.writeFile(path, bytes);
  Module.GAM.openPath = path;
  state.saveExt = ext === ".png" ? ".aseprite" : ext;
  Module.GAM.savePath = "/gam/out" + state.saveExt;
  setStatus(`opened ${ext} (${bytes.length} bytes)`);
}

/* Worker open: no session means no REST, so the frame carries the bytes.
 * They are staged in MEMFS exactly like the REST boot read would stage them,
 * buffered until the runtime has a file system. */
function applyWorkerDocument(doc) {
  if (!doc) { setStatus("worker: open requested, no document stored"); return; }
  const ext = (doc.ext || ".png").toLowerCase();
  const bytes = Uint8Array.from(atob(doc.data), (c) => c.charCodeAt(0));
  if (!bridgeReady) { pendingDocument = { bytes, ext }; return; }
  try {
    writeDocument(bytes, ext);
  } catch (e) {
    setStatus(`worker: could not stage the document: ${e.message}`, true);
  }
}

/* Runs once the Emscripten runtime exists: drop the document into MEMFS and
 * tell the C++ bridge where to read and write. */
async function bootBridge() {
  try {
    installOpDispatcher();
    const fs = (typeof FS !== "undefined") ? FS : Module.FS;
    if (!fs) throw new Error("the editor runtime has no file system");
    try { fs.mkdir("/gam"); } catch (e) { /* exists */ }
    bridgeReady = true;
    const doc = pendingDocument || (workerMode ? null : await loadDocument());
    pendingDocument = null;
    if (doc) writeDocument(doc.bytes, doc.ext);
    else if (workerMode) setStatus("worker session: waiting for a document");
    else setStatus("nothing to open yet - File > New, then Save As goes to GAM");
    Module.GAM.savePath = "/gam/out" + state.saveExt;
    Module.GAM.saveDone = onSaved;
  } catch (e) {
    setStatus(e.message, true);
  } finally {
    markEditorReady();
  }
}

/* ------------------------------------------------------- editor MCP relay */
/* GAM routes agent ops here over /ws/editor (docs/plans/editor-mcp-plan.md).
 * The socket is optional: a failed connection or a broken op must never take
 * the editor page down. Reconnects use capped exponential backoff. */

/* Exactly the ops the C++ dispatcher answers. Keep in sync with the table
 * in libresprite/src/app/gam_bridge.cpp. */
const EDITOR_OPS = ["status", "undo", "redo", "add_frame", "add_layer",
                    "export_png", "save"];

const relay = {
  ws: null, timer: 0, attempts: 0, stopped: false,
  queue: Promise.resolve()
};

function relaySend(msg) {
  if (relay.ws && relay.ws.readyState === WebSocket.OPEN) {
    relay.ws.send(JSON.stringify(msg));
  }
}

function relaySchedule() {
  if (relay.stopped) return;
  // A late close of an old socket must not open a second one.
  if (relay.ws && relay.ws.readyState <= WebSocket.OPEN) return;
  const delay = Math.min(15000, 1000 * Math.pow(2, Math.min(relay.attempts, 6)));
  relay.attempts += 1;
  clearTimeout(relay.timer);
  relay.timer = setTimeout(relayConnect, delay);
}

function executeEditorOp(op, args) {
  if (!Module.GAM || typeof Module.GAM.executeOp !== "function") {
    return { ok: false, error: "the editor op dispatcher is not ready" };
  }
  let out;
  const agentSave = op === "save";
  if (agentSave) inAgentSave = true;
  try {
    out = Module.GAM.executeOp(op, args || {});
  } finally {
    if (agentSave) inAgentSave = false;
  }
  if (typeof out === "string") {
    try { out = JSON.parse(out); } catch { out = null; }
  }
  return (out && typeof out === "object") ? out
    : { ok: false, error: "the op dispatcher returned no answer" };
}

/* Run a batch in order and stop at the first failure. Earlier ops of the
 * batch stay applied, the editor's own undo reverts them. */
async function runRelayOps(msg) {
  const ops = Array.isArray(msg.ops) ? msg.ops : null;
  if (!ops) {
    relaySend({ t: "result", id: msg.id, ok: false, error: "no ops in message" });
    return;
  }
  const results = [];
  for (let i = 0; i < ops.length; i++) {
    const entry = ops[i] || {};
    let out;
    try {
      out = executeEditorOp(entry.op, entry.args || {});
    } catch (e) {
      out = { ok: false, error: String((e && e.message) || e) };
    }
    if (!out.ok) {
      const error = out.error || "op failed";
      relaySend({ t: "result", id: msg.id, ok: false,
                  error: `${entry.op} (op ${i + 1}/${ops.length}): ${error}` });
      return;
    }
    results.push(out.result);
  }
  relaySend({ t: "result", id: msg.id, ok: true,
              result: results.length === 1 ? results[0] : results });
}

function relayMessage(raw) {
  let msg;
  try { msg = JSON.parse(raw); } catch { return; }
  if (!msg || typeof msg !== "object") return;
  if (msg.t === "ping") { relaySend({ t: "pong" }); return; }
  if (msg.t === "open") {
    // Worker pages get their document here: no GAM session means no REST.
    // Live pages read it at boot, and this page hosts one asset.
    if (workerMode) {
      relay.queue = relay.queue.then(() => applyWorkerDocument(msg.document))
        .catch(() => {});
    }
    return;
  }
  if (msg.t === "op") {
    // One op message at a time: a slow save finishes before the next op.
    relay.queue = relay.queue.then(() => runRelayOps(msg)).catch(() => {});
  }
}

/* The worker's cookie values: the relay token and the account it acts for. */
function workerCookie(name) {
  const hit = document.cookie.split(";").map((s) => s.trim())
    .find((s) => s.startsWith(name + "="));
  if (!hit) return "";
  const raw = hit.slice(name.length + 1);
  try { return decodeURIComponent(raw); } catch { return raw; }
}

function relayConnect() {
  if (relay.stopped) return;
  let ws;
  try {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const token = workerMode ? workerCookie("gam_worker_token") : "";
    const query = token ? `?token=${encodeURIComponent(token)}` : "";
    ws = new WebSocket(`${proto}://${location.host}/ws/editor${query}`);
  } catch {
    relaySchedule();
    return;
  }
  relay.ws = ws;
  ws.onopen = () => {
    relay.attempts = 0;
    const hello = { t: "hello", editor: "libresprite", asset: assetId,
                    ops: EDITOR_OPS, role: workerMode ? "worker" : "live" };
    if (workerMode) hello.user_id = workerCookie("gam_worker_user");
    ws.send(JSON.stringify(hello));
  };
  ws.onmessage = (ev) => relayMessage(ev.data);
  ws.onclose = () => {
    if (relay.ws === ws) relay.ws = null;
    relaySchedule();
  };
  ws.onerror = () => { /* onclose follows and reschedules */ };
}

function startRelay() {
  try {
    if (!("WebSocket" in window)) return;
    // A worker registers before its runtime boots, so GAM can hand it a
    // document while the wasm loads. Open frames buffer until MEMFS exists.
    if (!workerMode && (!Module.GAM ||
        typeof Module.GAM.executeOp !== "function")) return;
    window.addEventListener("pagehide", () => {
      relay.stopped = true;
      clearTimeout(relay.timer);
      if (relay.ws) relay.ws.close();
    });
    relayConnect();
  } catch (e) {
    console.warn("editor relay not started:", e);
  }
}

Module.GAM = {};
Module.onRuntimeInitialized = bootBridge;

(async function boot() {
  try {
    if (!assetId) throw new Error("missing ?asset= in the URL");
    if (workerMode) {
      // No session: skip metadata, checkout and the REST document read.
      // The relay joins as a worker and open frames stage the content.
      titleEl.textContent = `worker (${assetId.slice(0, 8)})`;
      document.title = "GAM - worker editor";
      hintEl.textContent = "worker session: GAM drives this page";
      startRelay();
      await editorReady;
      return;
    }
    state.me = await jget("/api/users/me").catch(() => null);
    if (!state.me) throw new Error("sign in to GAM first - this page shares the app session");
    const perms = state.me.perms || [];
    state.canWrite = perms.includes("*") || perms.includes("files.write");
    state.asset = await jget(`/api/assets/${assetId}`);
    titleEl.textContent = state.asset.name;
    document.title = `GAM - ${state.asset.name} in LibreSprite`;
    if (state.canWrite) {
      holdCheckout(assetId, (st) => {
        if (!st.held) setStatus(`${st.message} - editing anyway (soft lock)`, true);
      });
    } else {
      setStatus("read-only account: saves are disabled", true);
    }
    await editorReady;
    startRelay();
  } catch (e) {
    setStatus(e.message || String(e), true);
  }
})();

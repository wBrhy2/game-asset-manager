"use strict";
/* GAM host page for the vendored Blockbench editor (PLAN §77).
 *
 * Opens ONE asset. The editor runs in an iframe of the same origin, and we
 * hand its GAM plugin (blockbench/plugins/gam.js) a GAM_HOST object:
 *   loadDocument()            -> {text, name, filename} | null
 *   saveDocument(text, name)  -> row   (PUT /source, document only)
 *   publishFinal(dataUrl, documentText, filename)
 *                             -> row   (POST /files: PNG + .bbmodel together)
 * The plugin never talks HTTP itself, and every save keeps the version trail.
 * It also hosts the editor MCP relay socket (/ws/editor) for agent ops.
 */
const assetId = new URLSearchParams(location.search).get("asset");
const $ = (s) => document.querySelector(s);
const { jget, holdCheckout } = window.EditorHost;
const frameEl = $("#pe-frame");
const statusEl = $("#pe-status");
const titleEl = $("#pe-title");
const failEl = $("#pe-fail");

const state = { me: null, asset: null, canWrite: false };

function setStatus(text, isError) {
  statusEl.textContent = text || "";
  statusEl.classList.toggle("error", !!isError);
}

function fail(text) {
  frameEl.classList.add("hidden");
  failEl.textContent = text;
  failEl.classList.remove("hidden");
  setStatus("", true);
}

/* A minimal .bbmodel so an asset with nothing yet starts on a blank project
 * (Blockbench's project format is JSON; the free format accepts any model). */
function blankModel(asset) {
  return JSON.stringify({
    meta: { format_version: "4.10", model_format: "free", box_uv: false },
    name: asset.name,
    resolution: { width: asset.target_w || 16, height: asset.target_h || 16 },
    elements: [], outliner: [], textures: []
  });
}

async function loadDocument() {
  const r = await fetch(`/api/assets/${assetId}/source`);
  if (r.ok) {
    const kind = r.headers.get("x-source-kind") || "";
    const text = await r.text();
    if (kind === "bbmodel") {
      setStatus("opened the saved Blockbench document");
      return { text, name: state.asset.name,
               filename: `${state.asset.name}.bbmodel` };
    }
    setStatus(`the stored document is a ${kind || "unknown format"} - Blockbench starts a new project`, true);
  } else if (r.status === 409) {
    setStatus("no document yet - a new Blockbench project");
  } else {
    throw new Error(`could not read the document (${r.status})`);
  }
  return { text: blankModel(state.asset), name: state.asset.name,
           filename: `${state.asset.name}.bbmodel` };
}

async function saveDocument(text) {
  if (!state.canWrite) throw new Error("read-only: this account cannot save");
  const r = await fetch(`/api/assets/${assetId}/source`, {
    method: "PUT",
    headers: { "content-type": "application/octet-stream" },
    body: text
  });
  if (!r.ok) {
    let msg = `${r.status}`;
    try { const j = await r.json(); msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch { /* not JSON */ }
    throw new Error(msg);
  }
  const row = await r.json();
  setStatus(`document saved${row.version ? ` - previous archived as ${row.version}` : ""}`);
  return row;
}

async function publishFinal(dataUrl, documentText, filename) {
  if (!state.canWrite) throw new Error("read-only: this account cannot save");
  const blob = await (await fetch(dataUrl)).blob();
  const fd = new FormData();
  fd.append("file", blob, `${state.asset.name}.png`);
  fd.append("role", "final");
  if (documentText) {
    fd.append("source_file", new Blob([documentText], { type: "application/json" }),
              filename || `${state.asset.name}.bbmodel`);
  }
  const row = await jget(`/api/assets/${assetId}/files`, { method: "POST", body: fd });
  setStatus(`saved to GAM (${row.width}x${row.height})`
    + (row.version ? ` - previous version archived as ${row.version}` : " - first version"));
  return row;
}

/* ------------------------------------------------------- editor MCP relay */
/* GAM routes agent ops here over /ws/editor (docs/plans/editor-mcp-plan.md).
 * The plugin inside the iframe owns the op implementations and advertises
 * them through GAM_HOST (ops + executeOp). The socket is optional: a failed
 * connection or a broken message must never take the editor page down.
 * Reconnects use capped exponential backoff. */

const relay = {
  ws: null, timer: 0, attempts: 0, stopped: false,
  queue: Promise.resolve(), ops: []
};

/* The bridge object lives on THIS window, because the plugin reads it as
 * window.parent.GAM_HOST. The plugin fills in ops and executeOp once it
 * boots, so the relay waits for those. */
const editorHost = { loadDocument, saveDocument, publishFinal };
window.GAM_HOST = editorHost;

function liveHost() {
  return (typeof editorHost.executeOp === "function"
          && Array.isArray(editorHost.ops)) ? editorHost : null;
}

function editorReady() {
  return new Promise((resolve, reject) => {
    const t0 = Date.now();
    const timer = setInterval(() => {
      const h = liveHost();
      if (h) {
        clearInterval(timer);
        resolve(h);
      } else if (Date.now() - t0 > 30000) {
        clearInterval(timer);
        reject(new Error("the Blockbench GAM plugin did not load - is this deployment built with it?"));
      }
    }, 150);
  });
}

async function ensureHost() {
  return liveHost() || editorReady();
}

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

/* Run a batch in order and stop at the first failure. Earlier ops of the
 * batch stay applied, the editor's own undo reverts them. */
async function runRelayOps(msg) {
  const ops = Array.isArray(msg.ops) ? msg.ops : null;
  if (!ops) {
    relaySend({ t: "result", id: msg.id, ok: false, error: "no ops in message" });
    return;
  }
  let host;
  try {
    host = await ensureHost();
  } catch (e) {
    relaySend({ t: "result", id: msg.id, ok: false, error: e.message });
    return;
  }
  const results = [];
  for (let i = 0; i < ops.length; i++) {
    const entry = ops[i] || {};
    let out;
    try {
      out = await host.executeOp(entry.op, entry.args || {});
    } catch (e) {
      out = { ok: false, error: String((e && e.message) || e) };
    }
    if (!out || !out.ok) {
      const error = (out && out.error) || "op failed";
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
  if (msg.t === "open") return;   // one asset per page, it is already open
  if (msg.t === "op") {
    // One op message at a time: a slow render finishes before the next op.
    relay.queue = relay.queue.then(() => runRelayOps(msg)).catch(() => {});
  }
}

function relayConnect() {
  if (relay.stopped) return;
  let ws;
  try {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(`${proto}://${location.host}/ws/editor`);
  } catch {
    relaySchedule();
    return;
  }
  relay.ws = ws;
  ws.onopen = () => {
    relay.attempts = 0;
    ws.send(JSON.stringify({ t: "hello", editor: "blockbench", asset: assetId,
                             ops: relay.ops, role: "live" }));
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
    ensureHost().then((host) => {
      relay.ops = host.ops.slice();
      window.addEventListener("pagehide", () => {
        relay.stopped = true;
        clearTimeout(relay.timer);
        if (relay.ws) relay.ws.close();
      });
      relayConnect();
    }).catch((e) => console.warn("editor relay not started:", e.message));
  } catch (e) {
    console.warn("editor relay not started:", e);
  }
}

(async function boot() {
  try {
    if (!assetId) throw new Error("missing ?asset= in the URL");
    state.me = await jget("/api/users/me").catch(() => null);
    if (!state.me) throw new Error("sign in to GAM first - this page shares the app session");
    const perms = state.me.perms || [];
    state.canWrite = perms.includes("*") || perms.includes("files.write");
    state.asset = await jget(`/api/assets/${assetId}`);
    titleEl.textContent = state.asset.name;
    document.title = `GAM - ${state.asset.name} in Blockbench`;
    if (state.canWrite) {
      holdCheckout(assetId, (st) => {
        if (!st.held) setStatus(`${st.message} - editing anyway (soft lock)`, true);
      });
    } else {
      setStatus("read-only account: saves are disabled", true);
    }
    frameEl.classList.remove("hidden");
    startRelay();
  } catch (e) {
    fail(e.message || String(e));
  }
})();

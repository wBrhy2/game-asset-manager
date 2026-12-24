"use strict";
/* GAM host page for the vendored Pixelorama editor (docs/PLAN.md §65).
 *
 * Opens ONE asset, feeds the editable source into the Godot web editor (or
 * the final PNG, normalized to a one-row framesheet with the asset's sprite
 * strip settings), and routes the editor's GAM menu actions back:
 *   - save source   -> PUT /api/assets/{id}/source        (source only)
 *   - publish final -> POST /api/assets/{id}/files role=final (replacement)
 * The editor runs in a same-origin iframe; window.GAM is its bridge
 * (pixelorama/src/Autoload/GamBridge.gd) and messages carry JSON payloads.
 */

const assetId = new URLSearchParams(location.search).get("asset");
/* Worker mode (the headless editor pool, editor-worker/): ?worker=1 means
 * this page has no GAM session. The pool sets two cookies, the relay
 * authenticates with the token, and documents arrive in open frames
 * instead of the REST API. */
const workerMode = new URLSearchParams(location.search).get("worker") === "1";
const $ = (s) => document.querySelector(s);
const { api, jget, blobImage, framesheetFromImage, offerStripSync, spriteName,
        holdCheckout, sourcePng } = window.EditorHost;
const frameEl = $("#pe-frame");
const statusEl = $("#pe-status");
const titleEl = $("#pe-title");
const failEl = $("#pe-fail");
const hintEl = $("#pe-hint");

const state = { me: null, asset: null, final: null, canWrite: false };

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

function b64ToBytes(b64) {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

function bytesToB64(bytes) {
  let bin = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
  }
  return btoa(bin);
}

function editorReady() {
  return new Promise((resolve, reject) => {
    const t0 = Date.now();
    const timer = setInterval(() => {
      const w = frameEl.contentWindow;
      if (w && w.GAM && w.GAM.ready) {
        clearInterval(timer);
        resolve(w.GAM);
      } else if (Date.now() - t0 > 120000) {
        clearInterval(timer);
        reject(new Error("the Pixelorama editor did not load - is this deployment built with it?"));
      }
    }, 250);
  });
}

/* One shared editor promise. Worker mode connects the relay first, so an
 * open or op frame may arrive while the Godot editor is still booting. */
let editorPromise = null;
function ensureEditor() {
  if (!editorPromise) {
    editorPromise = editorReady().then((editor) => {
      state.editor = editor;
      return editor;
    });
  }
  return editorPromise;
}

/* The worker's cookie values: the relay token and the account it acts for. */
function workerCookie(name) {
  const hit = document.cookie.split(";").map((s) => s.trim())
    .find((s) => s.startsWith(name + "="));
  if (!hit) return "";
  const raw = hit.slice(name.length + 1);
  try { return decodeURIComponent(raw); } catch { return raw; }
}

/* --------------------------------------------------------- save routing */
async function saveSource(b64) {
  if (workerMode) return;   // no session: agent save ops go over the relay
  if (!state.canWrite) return setStatus("read-only: this account cannot save", true);
  try {
    setStatus("saving to GAM...");
    const fd = new FormData();
    fd.append("role", "final");
    fd.append("source_file",
              new Blob([b64ToBytes(b64)], { type: "application/zip" }),
              `${state.asset.name}.pxo`);
    const row = await jget(`/api/assets/${assetId}/files`, { method: "POST", body: fd });
    state.final = row;
    setStatus(`saved to GAM (${row.width}x${row.height})`
      + (row.version ? ` - previous version archived as ${row.version}` : " - first version"));
  } catch (e) {
    setStatus(`save failed: ${e.message}`, true);
  }
}

async function publishFinal(msg) {
  if (workerMode) return;   // no session: agent save ops go over the relay
  if (!state.canWrite) return setStatus("read-only: this account cannot save", true);
  try {
    setStatus("saving game art...");
    const png = b64ToBytes(msg.b64);
    const fd = new FormData();
    fd.append("file", new Blob([png], { type: "image/png" }), `${state.asset.name}.png`);
    fd.append("role", "final");
    if (msg.source_b64) {
      fd.append("source_file",
                new Blob([b64ToBytes(msg.source_b64)], { type: "application/zip" }),
                `${state.asset.name}.pxo`);
    }
    const row = await jget(`/api/assets/${assetId}/files`, { method: "POST", body: fd });
    state.final = row;
    setStatus(`saved to GAM (${row.width}x${row.height})`
      + (row.version ? ` - previous version archived as ${row.version}` : " - first version"));
    const updated = await offerStripSync(
      assetId, state.asset,
      { frames: msg.columns, width: msg.width, height: msg.height },
      { columns: msg.columns, rows: msg.rows });
    if (updated) {
      state.asset = updated;
      setStatus("sprite strip settings updated");
    }
  } catch (e) {
    setStatus(`game art save failed: ${e.message}`, true);
  }
}

window.addEventListener("message", (e) => {
  if (e.source !== frameEl.contentWindow) return;
  const kind = e.data && e.data.gam;
  let msg = {};
  try { msg = JSON.parse(e.data.payload || "{}"); } catch { /* not ours */ }
  if (kind === "source") void saveSource(msg.b64);
  else if (kind === "final") void publishFinal(msg);
});

/* ------------------------------------------------------- editor MCP relay */
/* GAM routes agent ops here over /ws/editor (docs/plans/editor-mcp-plan.md).
 * The socket is optional: a failed connection or a broken message must never
 * take the editor page down. Reconnects use capped exponential backoff. */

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

/* The op list GamBridge advertises as JSON (EDITOR_OPS on the GDScript side). */
function editorOps() {
  try {
    const ops = JSON.parse((state.editor && state.editor.ops_json) || "[]");
    return Array.isArray(ops) ? ops : [];
  } catch {
    return [];
  }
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
      out = await state.editor.executeOp(entry.op, entry.args || {});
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

/* Worker open: no session means no REST, so the frame carries the bytes.
 * GAM sends the .pxo source when Pixelorama reads it, else a PNG copy. */
async function openFromRelay(msg) {
  const doc = msg.document;
  if (!doc) { setStatus("worker: open requested, no document stored"); return; }
  const editor = await ensureEditor();
  try {
    const ext = (doc.ext || "").toLowerCase();
    const name = doc.name || `worker (${assetId.slice(0, 8)})`;
    if (ext === ".pxo") {
      editor.loadProject(doc.data, name);
    } else if (ext === ".png") {
      const img = await blobImage(new Blob([b64ToBytes(doc.data)],
                                           { type: "image/png" }));
      editor.loadSpritesheet(doc.data, name, img.width, img.height);
    } else {
      setStatus(`worker: Pixelorama cannot open a ${doc.ext} document`, true);
      return;
    }
    setStatus(`worker: opened ${name} (${ext})`);
  } catch (e) {
    setStatus(`worker: open failed: ${e.message}`, true);
  }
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
      relay.queue = relay.queue.then(() => openFromRelay(msg)).catch(() => {});
    }
    return;
  }
  if (msg.t === "op") {
    // One op message at a time: a slow undo finishes before the next op.
    relay.queue = relay.queue.then(async () => {
      await ensureEditor();
      return runRelayOps(msg);
    }).catch(() => {});
  }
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
    const hello = { t: "hello", editor: "pixelorama", asset: assetId,
                    ops: editorOps(), role: workerMode ? "worker" : "live" };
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
    // A worker registers before its editor boots, so GAM can hand it a
    // document while the Godot runtime loads. Frames wait on ensureEditor().
    if (!workerMode && (!state.editor ||
        typeof state.editor.executeOp !== "function")) return;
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

/* ---------------------------------------------------------------- startup */
/* Worker boot: no GAM session, so no metadata, checkout or document reads.
 * The relay joins as a worker and open frames deliver the content. */
async function bootWorker() {
  titleEl.textContent = `worker (${assetId.slice(0, 8)})`;
  document.title = "GAM - worker editor";
  hintEl.textContent = "worker session: GAM drives this page";
  frameEl.classList.remove("hidden");
  setStatus("loading Pixelorama...");
  // The blank load goes first in the relay queue, so an open frame that
  // arrives while the editor boots can never be overwritten by it.
  relay.queue = ensureEditor().then((editor) => {
    const c = document.createElement("canvas");
    c.width = 32;
    c.height = 32;
    editor.loadSpritesheet(c.toDataURL("image/png").split(",")[1],
                           `worker (${assetId.slice(0, 8)})`, 32, 32);
    setStatus("worker session: waiting for a document");
  }).catch(() => {});
  startRelay();                     // register before the Godot editor boots
  await relay.queue;
}

(async function boot() {
  try {
    if (!assetId) throw new Error("missing ?asset= in the URL");
    if (workerMode) { await bootWorker(); return; }
    state.me = await jget("/api/users/me").catch(() => null);
    if (!state.me) throw new Error("sign in to GAM first - this page shares the app session");
    const perms = state.me.perms || [];
    state.canWrite = perms.includes("*") || perms.includes("files.write");
    state.asset = await jget(`/api/assets/${assetId}`);
    const files = await jget(`/api/assets/${assetId}/files`);
    state.final = files.find((f) => f.role === "final") || null;
    titleEl.textContent = state.asset.name;
    document.title = `GAM - ${state.asset.name} in Pixelorama`;
    if (state.canWrite) {
      holdCheckout(assetId, (st) => {
        hintEl.textContent = st.held ? "checked out for editing"
          : `${st.message} - editing anyway (soft lock)`;
      });
    } else {
      hintEl.textContent = "read-only account: saves are disabled";
    }

    let source = null, hasDoc = false;
    const sr = await fetch(`/api/assets/${assetId}/source`);
    if (sr.ok) {
      hasDoc = true;
      if ((sr.headers.get("x-source-kind") || "") === "pxo")
        source = new Uint8Array(await sr.arrayBuffer());
    } else if (sr.status !== 409) throw new Error(`could not read the document (${sr.status})`);

    frameEl.classList.remove("hidden");
    setStatus("loading Pixelorama...");
    state.editor = await ensureEditor();
    const editor = state.editor;

    if (source) {
      editor.loadProject(bytesToB64(source), spriteName(assetId, state.asset));
      setStatus("opening the saved document");
    } else if (hasDoc) {
      // a .piskel or .kra document: open the flattened PNG copy (PLAN §67)
      const conv = await sourcePng(assetId);
      const bytes = new Uint8Array(await conv.blob.arrayBuffer());
      editor.loadSpritesheet(bytesToB64(bytes), spriteName(assetId, state.asset),
                             conv.fw, conv.fh);
      setStatus(`opened a flattened PNG copy of the ${conv.kind} document - saving replaces it`);
    } else if (state.final) {
      const blob = await (await api(`/api/files/${state.final.id}/raw`)).blob();
      const img = await blobImage(blob);
      const sheet = await framesheetFromImage(img, state.asset);
      editor.loadSpritesheet(sheet.canvas.toDataURL("image/png").split(",")[1],
                             spriteName(assetId, state.asset), sheet.fw, sheet.fh);
      setStatus(sheet.sliced ? `opening ${sheet.count} frames from the sprite strip`
                             : "opening the game art image");
    } else {
      // "+ new" on an asset with nothing yet: one blank frame at the typed
      // target size (fallback 32x32)
      const w = state.asset.target_w || 32;
      const h = state.asset.target_h || 32;
      const c = document.createElement("canvas");
      c.width = w;
      c.height = h;
      editor.loadSpritesheet(c.toDataURL("image/png").split(",")[1],
                             spriteName(assetId, state.asset), w, h);
      setStatus(`new blank file ${w}x${h} - save it to start the document`);
    }
    startRelay();
  } catch (e) {
    fail(e.message || String(e));
  }
})();

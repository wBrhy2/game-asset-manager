"use strict";
/* GAM host page for the vendored Piskel editor (docs/PLAN.md §53).
 *
 * Opens ONE asset, feeds the editable source into the editor (or the final
 * PNG, with an existing sprite strip split into frames), and routes the
 * editor's own save/export downloads back into GAM:
 *   - .piskel -> PUT /api/assets/{id}/source           (source only)
 *   - .png    -> POST /api/assets/{id}/files role=final (replacement: -vN bump)
 *   - anything else keeps the normal browser download.
 * After a PNG export it offers to sync the asset's sprite strip settings.
 * It also hosts the editor MCP relay socket (/ws/editor) for agent ops.
 */

const assetId = new URLSearchParams(location.search).get("asset");
/* Worker mode (the headless editor pool, editor-worker/): ?worker=1 means
 * this page has no GAM session. The pool sets two cookies, the relay
 * authenticates with the token, and documents arrive in open frames
 * instead of the REST API. */
const workerMode = new URLSearchParams(location.search).get("worker") === "1";
const $ = (s) => document.querySelector(s);
const { api, jget, blobImage, stripCells, stripPayload, offerStripSync,
        spriteName, holdCheckout, sourcePng } = window.EditorHost;
const frameEl = $("#pe-frame");
const statusEl = $("#pe-status");
const titleEl = $("#pe-title");
const failEl = $("#pe-fail");
const hintEl = $("#pe-hint");

const state = { me: null, asset: null, final: null, canWrite: false, editor: null };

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

function editorReady() {
  return new Promise((resolve, reject) => {
    const t0 = Date.now();
    const timer = setInterval(() => {
      const w = frameEl.contentWindow;
      if (w && w.GAM && w.GAM.ready) {
        clearInterval(timer);
        resolve(w.GAM);
      } else if (Date.now() - t0 > 30000) {
        clearInterval(timer);
        reject(new Error("the Piskel editor did not load - is this deployment built with it?"));
      }
    }, 150);
  });
}

/* One shared editor promise. Worker mode connects the relay first, so an
 * open or op frame may arrive while the iframe is still booting. */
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

async function modelFromFinal() {
  const blob = await (await api(`/api/files/${state.final.id}/raw`)).blob();
  const img = await blobImage(blob);
  const sliced = stripPayload(state.asset)
    ? stripCells(stripPayload(state.asset), img.width, img.height) : null;
  const count = sliced ? sliced.cells.length : 1;
  const fw = sliced ? sliced.fw : img.width;
  const fh = sliced ? sliced.fh : img.height;
  const sheet = document.createElement("canvas");
  sheet.width = fw * count;
  sheet.height = fh;
  const g = sheet.getContext("2d");
  if (sliced) {
    sliced.cells.forEach((c, i) => g.drawImage(img, c.sx, c.sy, fw, fh, i * fw, 0, fw, fh));
  } else {
    g.drawImage(img, 0, 0);
  }
  const model = {
    modelVersion: 2,
    piskel: {
      name: spriteName(assetId, state.asset), description: "", fps: 12,
      width: fw, height: fh,
      layers: [JSON.stringify({
        name: "Layer 1", opacity: 1, frameCount: count,
        base64PNG: sheet.toDataURL("image/png")
      })]
    }
  };
  return {
    json: JSON.stringify(model),
    note: sliced ? `opened ${count} frames from the sprite strip`
                 : "opened the game art image"
  };
}

/* The stored source is a .pxo or .kra: Piskel cannot read it, so open the
 * flattened PNG copy instead (PLAN §67). Saving replaces the source format;
 * the old document is kept in the trash by the server. */
async function modelFromSourcePng(conv) {
  const img = await blobImage(conv.blob);
  const count = conv.count || 1;
  const fw = conv.fw || img.width;
  const fh = conv.fh || img.height;
  const sheet = document.createElement("canvas");
  sheet.width = fw * count;
  sheet.height = fh;
  const g = sheet.getContext("2d");
  for (let i = 0; i < count; i++) g.drawImage(img, i * fw, 0, fw, fh, i * fw, 0, fw, fh);
  const model = {
    modelVersion: 2,
    piskel: {
      name: spriteName(assetId, state.asset), description: "", fps: 12,
      width: fw, height: fh,
      layers: [JSON.stringify({
        name: "Layer 1", opacity: 1, frameCount: count,
        base64PNG: sheet.toDataURL("image/png")
      })]
    }
  };
  return {
    json: JSON.stringify(model),
    note: `opened a flattened PNG copy of the ${conv.kind} document - saving replaces it`
  };
}

/* "+ new" on an asset with nothing yet: a blank canvas at the typed target
 * size (fallback 32x32), one layer, one frame. A worker has no asset
 * metadata, so it always gets the fallback. */
function blankModel() {
  const w = (state.asset && state.asset.target_w) || 32;
  const h = (state.asset && state.asset.target_h) || 32;
  const c = document.createElement("canvas");
  c.width = w;
  c.height = h;
  const model = {
    modelVersion: 2,
    piskel: {
      name: state.asset ? spriteName(assetId, state.asset)
                        : `worker (${assetId.slice(0, 8)})`,
      description: "", fps: 12,
      width: w, height: h,
      layers: [JSON.stringify({
        name: "Layer 1", opacity: 1, frameCount: 1,
        base64PNG: c.toDataURL("image/png")
      })]
    }
  };
  return {
    json: JSON.stringify(model),
    note: `new blank file ${w}x${h} - save it to start the document`
  };
}

/* --------------------------------------------------- save / export routing */
function onDownload(blob, filename) {
  const ext = (filename.split(".").pop() || "").toLowerCase();
  if (ext === "piskel") {
    void saveSource(blob);
    return true;
  }
  return false;  // exports keep Piskel's native download
}

async function saveSource(blob) {
  if (workerMode) return;   // no session: agent save ops go over the relay
  if (!state.canWrite) return setStatus("read-only: this account cannot save", true);
  try {
    setStatus("saving to GAM...");
    const fd = new FormData();
    fd.append("role", "final");
    fd.append("source_file", blob, `${state.asset.name}.piskel`);
    const row = await jget(`/api/assets/${assetId}/files`, { method: "POST", body: fd });
    state.final = row;
    setStatus(`saved to GAM (${row.width}x${row.height})`
      + (row.version ? ` - previous version archived as ${row.version}` : " - first version"));
  } catch (e) {
    setStatus(`save failed: ${e.message}`, true);
  }
}

/* The save menu's "Save spritesheet as .png": publish the current framesheet as the
 * asset's final art through the normal replacement path (old version
 * archives, source rides along). */
async function publishFinal(pngDataUrl) {
  if (workerMode) return;   // no session: agent save ops go over the relay
  if (!state.canWrite) return setStatus("read-only: this account cannot save", true);
  try {
    setStatus("saving game art...");
    const blob = await (await fetch(pngDataUrl)).blob();
    const sheet = await blobImage(blob);
    const size = state.editor.getSize();
    const columns = size.width ? Math.max(1, Math.round(sheet.width / size.width)) : 1;
    const rows = size.height ? Math.max(1, Math.round(sheet.height / size.height)) : 1;
    const fd = new FormData();
    fd.append("file", blob, `${state.asset.name}.png`);
    fd.append("role", "final");
    fd.append("source", state.editor.serialize());
    const row = await jget(`/api/assets/${assetId}/files`, { method: "POST", body: fd });
    state.final = row;
    setStatus(`saved to GAM (${row.width}x${row.height})`
      + (row.version ? ` - previous version archived as ${row.version}` : " - first version"));
    const updated = await offerStripSync(assetId, state.asset,
                                         state.editor.getSize(), { columns, rows });
    if (updated) {
      state.asset = updated;
      setStatus("sprite strip settings updated");
    }
  } catch (e) {
    setStatus(`game art save failed: ${e.message}`, true);
  }
}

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
 * GAM sends the source in a format Piskel reads, else a PNG copy. */
async function openFromRelay(msg) {
  const doc = msg.document;
  if (!doc) { setStatus("worker: open requested, no document stored"); return; }
  const editor = await ensureEditor();
  try {
    const ext = (doc.ext || "").toLowerCase();
    const bytes = Uint8Array.from(atob(doc.data), (c) => c.charCodeAt(0));
    if (ext === ".piskel") {
      await editor.loadModel(new TextDecoder().decode(bytes));
    } else if (ext === ".png") {
      const img = await blobImage(new Blob([bytes], { type: "image/png" }));
      const canvas = document.createElement("canvas");
      canvas.width = img.width;
      canvas.height = img.height;
      canvas.getContext("2d").drawImage(img, 0, 0);
      const model = {
        modelVersion: 2,
        piskel: {
          name: doc.name || `worker (${assetId.slice(0, 8)})`,
          description: "", fps: 12,
          width: img.width, height: img.height,
          layers: [JSON.stringify({
            name: "Layer 1", opacity: 1, frameCount: 1,
            base64PNG: canvas.toDataURL("image/png")
          })]
        }
      };
      await editor.loadModel(JSON.stringify(model));
    } else {
      setStatus(`worker: Piskel cannot open a ${doc.ext} document`, true);
      return;
    }
    setStatus(`worker: opened ${doc.name || "the document"} (${ext})`);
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
    const ops = (state.editor && state.editor.ops) || [];
    const hello = { t: "hello", editor: "piskel", asset: assetId, ops,
                    role: workerMode ? "worker" : "live" };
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
    // document while the iframe loads. Frames wait on ensureEditor().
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
  // The blank load goes first in the relay queue, so an open frame that
  // arrives while the editor boots can never be overwritten by it.
  relay.queue = ensureEditor().then(async (editor) => {
    editor.download = () => false;   // nothing to save through without a session
    editor.publishFinal = () => {};
    await editor.loadModel(blankModel().json);
    setStatus("worker session: waiting for a document");
  }).catch(() => {});
  startRelay();                     // register before the editor finishes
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
    document.title = `GAM - ${state.asset.name} in Piskel`;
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
      if ((sr.headers.get("x-source-kind") || "") === "piskel") source = await sr.text();
    } else if (sr.status !== 409) throw new Error(`could not read the document (${sr.status})`);

    frameEl.classList.remove("hidden");
    state.editor = await ensureEditor();
    state.editor.download = onDownload;
    state.editor.publishFinal = publishFinal;

    if (source) {
      await state.editor.loadModel(source);
      setStatus("opened the saved Piskel document");
    } else if (hasDoc) {
      const built = await modelFromSourcePng(await sourcePng(assetId));
      await state.editor.loadModel(built.json);
      setStatus(built.note);
    } else if (state.final) {
      const built = await modelFromFinal();
      await state.editor.loadModel(built.json);
      setStatus(built.note);
    } else {
      const built = blankModel();
      await state.editor.loadModel(built.json);
      setStatus(built.note);
    }
    startRelay();
  } catch (e) {
    fail(e.message || String(e));
  }
})();

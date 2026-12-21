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

/* --------------------------------------------------------- save routing */
async function saveSource(b64) {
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

/* ---------------------------------------------------------------- startup */
(async function boot() {
  try {
    if (!assetId) throw new Error("missing ?asset= in the URL");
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
    const editor = await editorReady();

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
  } catch (e) {
    fail(e.message || String(e));
  }
})();

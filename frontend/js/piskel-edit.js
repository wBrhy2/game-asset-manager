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
 */

const assetId = new URLSearchParams(location.search).get("asset");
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
 * size (fallback 32x32), one layer, one frame. */
function blankModel() {
  const w = state.asset.target_w || 32;
  const h = state.asset.target_h || 32;
  const c = document.createElement("canvas");
  c.width = w;
  c.height = h;
  const model = {
    modelVersion: 2,
    piskel: {
      name: spriteName(assetId, state.asset), description: "", fps: 12,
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
    state.editor = await editorReady();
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
  } catch (e) {
    fail(e.message || String(e));
  }
})();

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

function esc(s) {
  return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`;
    try {
      const j = await r.json();
      if (j.detail) msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
    } catch { /* not JSON */ }
    throw new Error(msg);
  }
  return r;
}
const jget = async (p, o) => (await api(p, o)).json();
const jsend = (p, method, body) =>
  jget(p, { method, headers: { "content-type": "application/json" }, body: JSON.stringify(body) });

function blobImage(blob) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("the file is not a decodable image"));
    img.src = URL.createObjectURL(blob);
  });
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

function spriteName() {
  return `${state.asset.name} (${assetId.slice(0, 8)})`;
}

function stripPayload() {
  const cap = (state.asset.caps || []).find((c) => c.builtin_key === "sprite_strip");
  return cap ? cap.payload : null;
}

/* The asset's strip settings decide where each frame sits in the final
 * (same math as frontend/js/anim.js gridSize + frame placement). */
function stripCells(sp, width, height) {
  const fw = (sp.frame_size || {}).w || 0;
  const fh = (sp.frame_size || {}).h || 0;
  const total = sp.frame_count || 0;
  if (!fw || !fh || !total) return null;
  const perRow = sp.frames_per_row > 0 ? sp.frames_per_row : Math.max(1, total);
  const cells = [];
  for (let i = 0; i < total; i++) {
    const col = i % perRow;
    const row = Math.floor(i / perRow);
    const sx = (sp.offset_x || 0) + col * (fw + (sp.pad_x || 0));
    const sy = (sp.offset_y || 0) + row * (fh + (sp.pad_y || 0));
    if (sx + fw > width || sy + fh > height) break;
    cells.push({ sx, sy });
  }
  return cells.length > 1 ? { cells, fw, fh } : null;
}

async function modelFromFinal() {
  const blob = await (await api(`/api/files/${state.final.id}/raw`)).blob();
  const img = await blobImage(blob);
  const sliced = stripPayload() ? stripCells(stripPayload(), img.width, img.height) : null;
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
      name: spriteName(), description: "", fps: 12,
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
                 : "opened the final image"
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
    setStatus("saving source...");
    await api(`/api/assets/${assetId}/source`, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: await blob.text()
    });
    setStatus("source saved to GAM");
  } catch (e) {
    setStatus(`source save failed: ${e.message}`, true);
  }
}

/* The save menu's "Save spritesheet as .png": publish the current framesheet as the
 * asset's final art through the normal replacement path (old version
 * archives, source rides along). */
async function publishFinal(pngDataUrl) {
  if (!state.canWrite) return setStatus("read-only: this account cannot save", true);
  try {
    setStatus("saving final...");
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
    setStatus(`final saved (${row.width}x${row.height}) - the previous version is archived`);
    await offerStripSync({ columns, rows });
  } catch (e) {
    setStatus(`final save failed: ${e.message}`, true);
  }
}

/* --------------------------------------------------------- strip sync ask */
function ask(title, body, okLabel, cancelLabel) {
  return new Promise((resolve) => {
    const back = document.createElement("div");
    back.style.cssText = "position:fixed;inset:0;background:rgba(0,0,0,.6);" +
      "display:flex;align-items:center;justify-content:center;z-index:1000";
    back.innerHTML = `<div class="card" style="max-width:560px;padding:18px">
      <h3 style="margin-top:0">${esc(title)}</h3>
      <p style="white-space:pre-line">${esc(body)}</p>
      <div style="display:flex;gap:8px;justify-content:flex-end">
        <button class="ghost" data-a="0">${esc(cancelLabel)}</button>
        <button data-a="1">${esc(okLabel)}</button>
      </div></div>`;
    back.addEventListener("click", (ev) => {
      const b = ev.target.closest("button");
      if (!b) return;
      back.remove();
      resolve(b.dataset.a === "1");
    });
    document.body.appendChild(back);
  });
}

async function offerStripSync(lay) {
  const size = state.editor.getSize();
  if (!lay || !size.frames || !size.width) return;
  const sp = stripPayload() || {};
  const want = {
    frame_count: size.frames,
    frame_size: { w: size.width, h: size.height },
    frames_per_row: lay.columns,
    rows: lay.rows
  };
  const curSize = sp.frame_size || {};
  const same = sp.frame_count === want.frame_count &&
    curSize.w === want.frame_size.w && curSize.h === want.frame_size.h &&
    (sp.frames_per_row || 0) === want.frames_per_row &&
    (sp.rows || 0) === want.rows;
  if (same) return;
  const lines = [
    `frame count: ${sp.frame_count || "none"} -> ${want.frame_count}`,
    `frame size: ${curSize.w || "?"}x${curSize.h || "?"} -> ${want.frame_size.w}x${want.frame_size.h}`,
    `frames per row: ${sp.frames_per_row || 0} -> ${want.frames_per_row}`,
    `rows: ${sp.rows || 0} -> ${want.rows}`
  ];
  if (!(await ask("Update the sprite strip settings?",
                  lines.join("\n"), "Update", "Keep"))) return;
  try {
    const cap = (state.asset.caps || []).find((c) => c.builtin_key === "sprite_strip");
    if (cap) {
      await jsend(`/api/capability-values/${cap.id}`, "PATCH",
                  { payload: { ...cap.payload, ...want } });
    } else {
      const types = await jget("/api/capability-types");
      const type = (types || []).find((t) => t.builtin_key === "sprite_strip");
      if (!type) return setStatus("no sprite strip type to create", true);
      await jsend(`/api/assets/${assetId}/capabilities/${type.id}`, "POST",
                  { payload: want });
    }
    state.asset = await jget(`/api/assets/${assetId}`);
    setStatus("sprite strip settings updated");
  } catch (e) {
    setStatus(`strip update failed: ${e.message}`, true);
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
    if (!state.canWrite) hintEl.textContent = "read-only account: saves are disabled";

    let source = null;
    const sr = await fetch(`/api/assets/${assetId}/source`);
    if (sr.ok) source = await sr.text();
    else if (sr.status !== 409) throw new Error(`could not read the source (${sr.status})`);
    if (!source && !state.final) {
      throw new Error("this asset has no final art and no editable source yet");
    }

    frameEl.classList.remove("hidden");
    state.editor = await editorReady();
    state.editor.download = onDownload;
    state.editor.publishFinal = publishFinal;

    if (source) {
      await state.editor.loadModel(source);
      setStatus("opened the saved Piskel source");
    } else {
      const built = await modelFromFinal();
      await state.editor.loadModel(built.json);
      setStatus(built.note);
    }
  } catch (e) {
    fail(e.message || String(e));
  }
})();

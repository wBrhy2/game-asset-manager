"use strict";
/* Shared host helpers for the GAM editor wrapper pages (Piskel, Pixelorama).
 *
 * Both pages open ONE asset, feed it to an embedded editor, and route the
 * editor's saves back into GAM. This file owns the parts that do not depend
 * on which editor is running: the API helpers, reading a final PNG into
 * frames with the asset's sprite strip settings, and the strip-sync ask.
 */

window.EditorHost = (() => {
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

  const spriteName = (assetId, asset) =>
    `${asset.name} (${assetId.slice(0, 8)})`;

  function stripPayload(asset) {
    const cap = (asset.caps || []).find((c) => c.builtin_key === "sprite_strip");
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

  /* Normalize a final PNG into a one-row framesheet using the strip
   * settings, or one flat frame when there are none. Returns
   * { canvas, fw, fh, count, sliced }. */
  async function framesheetFromImage(img, asset) {
    const sp = stripPayload(asset);
    const sliced = sp ? stripCells(sp, img.width, img.height) : null;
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
    return { canvas: sheet, fw, fh, count, sliced: !!sliced };
  }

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

  const esc = (s) => String(s).replace(/[&<>"]/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  /* Offer to write the editor's sheet layout into the asset's sprite strip
   * settings. size = { frames, width, height } from the editor. Returns the
   * refreshed asset when something changed, else null. */
  async function offerStripSync(assetId, asset, size, lay) {
    if (!lay || !size.frames || !size.width) return null;
    const sp = stripPayload(asset) || {};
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
    if (same) return null;
    const lines = [
      `frame count: ${sp.frame_count || "none"} -> ${want.frame_count}`,
      `frame size: ${curSize.w || "?"}x${curSize.h || "?"} -> ${want.frame_size.w}x${want.frame_size.h}`,
      `frames per row: ${sp.frames_per_row || 0} -> ${want.frames_per_row}`,
      `rows: ${sp.rows || 0} -> ${want.rows}`
    ];
    if (!(await ask("Update the sprite strip settings?",
                    lines.join("\n"), "Update", "Keep"))) return null;
    const cap = (asset.caps || []).find((c) => c.builtin_key === "sprite_strip");
    if (cap) {
      await jsend(`/api/capability-values/${cap.id}`, "PATCH",
                  { payload: { ...cap.payload, ...want } });
    } else {
      const types = await jget("/api/capability-types");
      const type = (types || []).find((t) => t.builtin_key === "sprite_strip");
      if (!type) throw new Error("no sprite strip type to create");
      await jsend(`/api/assets/${assetId}/capabilities/${type.id}`, "POST",
                  { payload: want });
    }
    return jget(`/api/assets/${assetId}`);
  }

  /* Advisory edit lock (PLAN §66): acquire on open, renew every 30 s,
   * release on page close (beacon). A conflict is a note, not a block:
   * the next renewal retries in case someone cancels the holder's lock. */
  function holdCheckout(assetId, onState) {
    let held = false;
    const beat = async () => {
      try {
        await jget(`/api/assets/${assetId}/checkout`, { method: "POST" });
        held = true;
        onState({ held: true });
      } catch (e) {
        held = false;
        onState({ held: false, message: e.message });
      }
    };
    void beat();
    const timer = setInterval(beat, 30000);
    window.addEventListener("pagehide", () => {
      clearInterval(timer);
      if (held) navigator.sendBeacon(`/api/assets/${assetId}/checkout/release`);
    });
  }

  /* The flattened PNG copy of an asset's source (PLAN §67), for editors that
   * cannot read the stored format. Frame size/count ride the response
   * headers, so the caller can slice the sheet without decoding settings. */
  async function sourcePng(assetId) {
    const r = await api(`/api/assets/${assetId}/source.png`);
    return {
      blob: await r.blob(),
      kind: r.headers.get("x-source-kind") || "",
      fw: Number(r.headers.get("x-frame-width")) || 0,
      fh: Number(r.headers.get("x-frame-height")) || 0,
      count: Number(r.headers.get("x-frame-count")) || 1
    };
  }

  /* The stored source's extension, without the dot ("piskel", "pxo", "kra"). */
  const sourceKind = (asset) => {
    const p = (asset.source_path || "").toLowerCase();
    return p.slice(p.lastIndexOf(".") + 1);
  };

  return { api, jget, jsend, blobImage, spriteName, stripPayload, stripCells,
           framesheetFromImage, ask, offerStripSync, holdCheckout, sourcePng,
           sourceKind };
})();

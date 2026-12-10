"use strict";
/* GAMAnim: canvas sprite-sheet previewer for sprite_strip + animation_clip
 * (behaviour ported from the lightspeed registry drawer, PLAN §20). Views
 * read their payloads live (getStrip/getClips closures into the form drafts),
 * so adjusting frames, grid, offsets or standby re-renders the canvas
 * instantly — no save, no re-render of the row. Playback order is a grid
 * traversal (gridScan): runs off a row/column edge continue in the next
 * row/column, and the info line states the direction (PLAN §20.7). */
window.GAMAnim = (() => {
  /* grid math: perRow falls back to the whole strip (single row), rows to
   * ceil(total / perRow); explicit rows (migration 016) wins over auto. */
  function gridSize(sp) {
    const fw = (sp.frame_size || {}).w || 0;
    const fh = (sp.frame_size || {}).h || 0;
    const total = sp.frame_count || 0;
    const perRow = sp.frames_per_row > 0 ? sp.frames_per_row : Math.max(1, total);
    const rows = sp.rows > 0 ? sp.rows : Math.max(1, Math.ceil(total / perRow));
    return { fw, fh, total, perRow, rows };
  }

  /* grid traversal: the valid cells (< total) in playback order for one
   * direction. Horizontal reads along the rows; vertical walks each column
   * top-down (phantom cells of a partially filled last row are skipped). */
  function gridScan(g, vertical) {
    const cells = [];
    if (vertical) {
      for (let c = 0; c < g.perRow; c++)
        for (let r = 0; r < g.rows; r++)
          if (r * g.perRow + c < g.total) cells.push(r * g.perRow + c);
    } else {
      for (let i = 0; i < g.total; i++) cells.push(i);
    }
    return cells;
  }

  /* clip frames walk the gridScan of their direction, cyclically, from the
   * (start_row, start_col) cell: a run off the right edge continues at the
   * next row, off the bottom edge at the next column's top, and past the
   * sheet's last cell it wraps back to (0,0). */
  function clipOrder(p, g) {
    const scan = gridScan(g, p.direction === "vertical");
    if (!scan.length) return [0];
    let start = ((p.start_row || 0) * g.perRow + (p.start_col || 0)) % g.total;
    if (start < 0) start += g.total;
    const at = Math.max(0, scan.indexOf(start));
    const n = Math.max(1, p.frame_count || 1);
    const order = [];
    for (let i = 0; i < n; i++) order.push(scan[(at + i) % scan.length]);
    return order;
  }

  function stripOrder(sp, g) {
    const scan = gridScan(g, sp.play_direction === "vertical");
    return scan.length ? scan : [0];
  }

  /** attach(el, o): o = { finalFile, getStrip(), getClips(), clip?, detect? }
   *  clip: { id, label } fixes playback to one clip (no dropdown);
   *  detect: fn({frame_size, note}) enables the detect-from-image button. */
  function attach(el, o) {
    el.innerHTML = "";
    if (!o.finalFile) {
      el.innerHTML = `<span class="dim">upload the final art to preview</span>`;
      return;
    }
    const sel = o.clip ? null : el2(`<select class="anim-sel">
      <option value="-1">(standby)</option>
      <option value="-2">(full strip)</option></select>`);
    if (sel) for (const c of o.getClips()) sel.append(new Option(c.label || "clip", c.id));
    const bar = el2(`<div class="anim-ctrl">
      <button class="ghost a-prev" title="previous frame">⏮</button>
      <button class="ghost a-play" title="play / pause">⏸</button>
      <button class="ghost a-next" title="next frame">⏭</button>
      <select class="anim-spd" title="full-strip playback speed">
        ${[0.05, 0.1, 0.2, 0.25, 0.4, 0.6, 1].map(d =>
          `<option value="${d}"${d === 0.25 ? " selected" : ""}>${d}s</option>`).join("")}
      </select></div>`);
    if (sel) bar.insertBefore(sel, bar.firstChild);
    if (o.detect) {
      const d = el2(`<button class="ghost a-detect"
        title="guess frame size from the final image + current grid">⊞ detect size</button>`);
      d.onclick = () => detect(d);
      bar.appendChild(d);
    }
    const info = el2(`<span class="dim anim-info"></span>`);
    bar.appendChild(info);
    const canvas = document.createElement("canvas");
    canvas.className = "anim-canvas";
    el.append(bar, canvas);
    const ctx = canvas.getContext("2d");
    ctx.imageSmoothingEnabled = false;

    const img = new Image();
    img.src = rawUrl(o.finalFile);

    let order = [], pos = 0, playing = true, ended = false, sig = "";
    let loop = true;              // updated by draw(); read by the step buttons

    function mode() {                       // what the dropdown/select targets
      if (o.clip) return { kind: "clip", id: o.clip.id };
      const v = sel.value;
      if (v === "-1") return { kind: "standby" };
      if (v === "-2") return { kind: "strip" };
      return { kind: "clip", id: v };
    }

    function rebuild() {
      const sp = o.getStrip();
      const g = gridSize(sp);
      const m = mode();
      let dur = parseFloat($(".anim-spd", bar).value) || 0.25;
      let loop = sp.loop !== false;
      if (m.kind === "clip") {
        const c = o.getClips().find(x => x.id === m.id) || {};
        const p = c.payload || {};
        order = clipOrder(p, g);
        dur = p.duration > 0 ? p.duration : 0.25;
        loop = p.loop !== false;
      } else if (m.kind === "strip") {
        order = stripOrder(sp, g);
      } else {
        order = [Math.min(Math.max(0, sp.standby_frame || 0), Math.max(0, g.total - 1))];
        loop = true;                        // single frame: no end marker
      }
      const newSig = JSON.stringify([m, order, g, loop, dur]);
      if (newSig !== sig) {
        sig = newSig;
        if (pos >= order.length) { pos = 0; playing = true; ended = false; }
      }
      return { sp, g, m, dur, loop };
    }

    function draw(ts, force) {
      const st = rebuild();
      const { sp, g, m, dur } = st;
      loop = st.loop;
      if (!force && (!img.complete || !img.naturalWidth)) {
        info.textContent = "loading final image…";
        return;
      }
      if (playing && !loop && pos >= order.length - 1) { playing = false; ended = true; }
      if (playing && order.length > 1 && ts - last > dur * 1000) {
        last = ts;
        pos = pos + 1 < order.length ? pos + 1 : (loop ? 0 : order.length - 1);
      }
      const scale = Math.max(1, Math.min(4, Math.floor(200 / Math.max(1, g.fw))));
      if (canvas.width !== g.fw * scale || canvas.height !== g.fh * scale) {
        canvas.width = Math.max(4, g.fw * scale);
        canvas.height = Math.max(4, g.fh * scale);
        ctx.imageSmoothingEnabled = false;
      }
      const i = order[Math.min(pos, order.length - 1)] ?? 0;
      const col = g.perRow ? i % g.perRow : 0, row = g.perRow ? Math.floor(i / g.perRow) : 0;
      const sx = (sp.offset_x || 0) + col * (g.fw + (sp.pad_x || 0));
      const sy = (sp.offset_y || 0) + row * (g.fh + (sp.pad_y || 0));
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      if (g.fw && g.fh && img.naturalWidth) {
        try { ctx.drawImage(img, sx, sy, g.fw, g.fh, 0, 0, canvas.width, canvas.height); }
        catch { /* region off-sheet: blank frame beats a crash */ }
      }
      const name = m.kind === "clip" ? `clip ${(o.getClips().find(x => x.id === m.id) || {}).label || "?"} `
        : m.kind === "standby" ? "standby " : "full strip ";
      const dir = m.kind === "clip"
        ? ((o.getClips().find(x => x.id === m.id) || {}).payload || {}).direction
        : sp.play_direction;
      const dirTxt = m.kind === "standby" ? ""
        : dir === "vertical" ? " · ↓ vertical" : " · → horizontal";
      info.textContent = g.fw && g.fh
        ? `${name}frame ${i + 1}/${g.total} · ${g.fw}×${g.fh} · grid ${g.perRow}×${g.rows}`
          + dirTxt
          + (ended ? " · end" : m.kind !== "standby" ? (loop ? " · loop" : " · once") : "")
        : "strip needs frame count + frame size";
      $(".a-play", bar).textContent = playing ? "⏸" : "▶";
    }

    let raf = null, last = 0;
    function loopFrame(ts) {
      if (!document.body.contains(el)) { raf = null; return; }
      draw(ts);
      raf = requestAnimationFrame(loopFrame);
    }
    function kick() { if (!raf) raf = requestAnimationFrame(loopFrame); }

    img.onload = () => draw(performance.now(), true);
    img.onerror = () => { el.innerHTML = `<span class="dim">final art failed to load</span>`; };
    if (sel) sel.onchange = () => { pos = 0; playing = true; ended = false; $(".anim-spd", bar).hidden = sel.value !== "-2"; };
    $(".anim-spd", bar).hidden = o.clip ? true : sel.value !== "-2";
    $(".a-play", bar).onclick = () => {
      if (!playing && ended) { pos = 0; ended = false; playing = true; }
      else playing = !playing;
      last = performance.now();
    };
    $(".a-prev", bar).onclick = () => {
      playing = false; ended = false;
      pos = pos <= 0 ? Math.max(0, order.length - 1) : pos - 1;
    };
    $(".a-next", bar).onclick = () => {
      playing = false;
      // stepping wraps for a looping run, same rule as auto-advance;
      // the freeze-at-last-frame ("end") only applies to a once-run
      // (PLAN §20.7: a looping run never stalls when stepped off its edge)
      pos = pos + 1 < order.length ? pos + 1 : (loop ? 0 : order.length - 1);
      ended = !loop && pos >= order.length - 1;
    };

    function detect(btn) {
      if (!img.naturalWidth) { info.textContent = "image not loaded yet"; return; }
      const sp = o.getStrip(), g = gridSize(sp);
      const W = img.naturalWidth, H = img.naturalHeight;
      const fw = Math.floor((W - 2 * (sp.offset_x || 0) - (g.perRow - 1) * (sp.pad_x || 0)) / g.perRow);
      const fh = Math.floor((H - 2 * (sp.offset_y || 0) - (g.rows - 1) * (sp.pad_y || 0)) / g.rows);
      if (fw > 0 && fh > 0) o.detect({ frame_size: { w: fw, h: fh },
                                       note: `${fw}×${fh} from ${W}×${H} @ ${g.perRow} cols × ${g.rows} rows` });
      else info.textContent = "grid doesn't fit the image";
    }

    draw(performance.now(), true);
    kick();
  }

  function el2(html) {
    const t = document.createElement("template");
    t.innerHTML = html.trim();
    return t.content.firstElementChild;
  }

  return { attach, gridSize };
})();

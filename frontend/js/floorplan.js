"use strict";
/* GAMFloorplan: the floorplan editor (PLAN §47).
 *
 * One canvas shows the cell layer (filled squares), the edge layer (lines on
 * cell borders) and the in-cell layer (glyph stacks). The sidebar edits the
 * plan's type selection and the global object library. Every change is local
 * until Save: the aggregate PUT carries the revision, so a stale editor gets
 * a 409 instead of silently overwriting another session.
 *
 * Tools:
 *   cell    drag a rectangle: cells take the selected type (add-only)
 *   erase   drag a rectangle: deletes cells + their edges + overlays
 *   edge    pick an edge type, Add or Remove, then two adjacent cells
 *   overlay pick an in-cell type, Single/Many/Large, Add or Remove, drag
 */
window.GAMFloorplan = (() => {
  let ov = null;          // the full-screen editor element
  let asset = null;
  let plan = null;        // aggregate from the API
  let types = [];         // the plan's selected types (objects from the API)
  let library = [];       // every global object type
  let palettes = [];
  let cellMap = new Map();   // "x,y" -> type id
  let edgeMap = new Map();   // "x1,y1,x2,y2" canonical -> type id
  let placements = [];      // {type_id,x,y,w,h,mode,sort_order}
  let portals = [];         // {id|null, key, name, label, x, y, link}
  let newSeq = 0;           // local keys for portals not yet saved
  let portalPartners = [];  // unlinked portals elsewhere, for the link select
  let spawns = [];          // {key, id|null, tag, x, y, trigger, entries, mechanism}
  let spawnSeq = 0;         // local keys for spawns not yet saved
  let triggerKinds = [];    // spawn_trigger vocab for the datalist
  let eventSchema = null;   // the Event builtin's field_schema (cached)
  let dirty = false;
  let view = { cell: 24, ox: 30, oy: 30 };
  let drag = null;          // {kind, start, cur} | {kind:"pan", ...}
  let edgeAnchor = null;    // {x,y}
  let sel = {tool: "cell", cellType: null, edgeType: null, edgeMode: "add",
             overlayType: null, overlayMode: "add", shape: "single",
             portalId: null, portalMode: "add", spawnKey: null,
             moveOverlay: false};

  const MAX_OVERLAYS = 4;
  const $o = sel => ov && ov.querySelector(sel);
  const $oa = sel => ov ? [...ov.querySelectorAll(sel)] : [];
  const typeById = id => types.find(t => t.id === id) ||
                         library.find(t => t.id === id) || null;
  const libById = id => library.find(t => t.id === id) || null;

  /* ------------------------------------------------------------ boot/open */
  async function open(a) {
    asset = a;
    try {
      plan = await api(`/api/assets/${a.id}/floorplan`);
    } catch (err) {
      alert(`could not load the floorplan: ${err.message}`);
      return;
    }
    types = plan.types || [];
    cellMap = new Map((plan.cells || []).map(([x, y, t]) => [`${x},${y}`, t]));
    edgeMap = new Map((plan.edges || []).map(([x1, y1, x2, y2, t]) =>
      [`${x1},${y1},${x2},${y2}`, t]));
    placements = (plan.placements || []).map(p => ({...p}));
    portals = (plan.portals || []).map(p => ({...p, link: p.link ? {...p.link} : null}));
    spawns = (plan.spawns || []).map(spawnFromApi);
    dirty = false;
    drag = null; edgeAnchor = null;
    sel = {tool: "cell", cellType: types.find(t => t.category === "cell")?.id || null,
           edgeType: types.find(t => t.category === "edge")?.id || null,
           edgeMode: "add", overlayType: types.find(t => t.category === "overlay")?.id || null,
           overlayMode: "add", shape: "single",
           portalId: portals[0]?.id || null, portalMode: "add",
           spawnKey: spawns[0]?.key || null,
           moveOverlay: false};
    await refreshLibraries();
    await loadPortalPartners();
    triggerKinds = window.GAMForms
      ? await window.GAMForms.getVocab("spawn_trigger").catch(() => []) : [];
    await loadEventSchema();
    build();
    fitView();
    renderSidebar();
    draw();
  }

  async function refreshLibraries() {
    [library, palettes] = await Promise.all([
      api("/api/floorplan/object-types").catch(() => []),
      api("/api/floorplan/palettes").catch(() => []),
    ]);
  }

  let portalIndex = [];   // every portal in the library (names, link state)

  async function loadPortalPartners() {
    portalIndex = await api("/api/floorplan/portals?limit=500").catch(() => []);
    portalPartners = portalIndex.filter(p => !p.linked);
  }

  function nextPortalName() {
    const used = new Set([...portals.map(p => (p.name || "").toLowerCase()),
                          ...portalIndex.map(p => (p.name || "").toLowerCase())]);
    let n = 1;
    while (used.has(`portal-${n}`)) n++;
    return `portal-${n}`;
  }

  function portalAt(x, y) {
    return portals.find(p => p.x === x && p.y === y) || null;
  }

  function currentPortal() {
    return portals.find(p => (p.id || p.key) === sel.portalId) || null;
  }

  /* ------------------------------------------------------------- spawns */
  function spawnFromApi(s) {
    return {...s, key: s.id || `new-${++spawnSeq}`,
            trigger: {...(s.trigger || {kind: "on_load", key: ""})},
            mechanism: (s.mechanism && typeof s.mechanism === "object")
              ? s.mechanism : {segments: []},
            entries: (s.entries || []).map(e => ({...e}))};
  }

  function currentSpawn() {
    return spawns.find(s => s.key === sel.spawnKey) || null;
  }

  function nextSpawnTag() {
    const used = new Set(spawns.map(s => (s.tag || "").toLowerCase()));
    let n = 1;
    while (used.has(`spawn-${n}`)) n++;
    return `spawn-${n}`;
  }

  async function loadEventSchema() {
    if (eventSchema) return;
    const list = await api("/api/capability-types?include_owned=true").catch(() => []);
    eventSchema = list.find(t => t.builtin_key === "event")?.field_schema || null;
  }

  const assetsCache = new Map();   // subtab id -> [{id,name}] | null (loading)
  function assetsOf(subId) {
    if (!subId) return [];
    if (assetsCache.has(subId)) return assetsCache.get(subId) || [];
    assetsCache.set(subId, null);
    api(`/api/subtabs/${subId}/assets`).then(rows => {
      assetsCache.set(subId, rows);
      if (ov) renderSidebar();
    }).catch(() => assetsCache.set(subId, []));
    return [];
  }

  function entryTarget(e) {
    const t = e.target || {};
    return {tab: t.tab_id || "", subtab: t.subtab_id || "",
            asset: t.kind === "asset" ? t.id : ""};
  }

  function entryPct(sp, e) {
    const total = sp.entries.reduce((n, x) => n + (parseInt(x.weight, 10) || 0), 0);
    if (!total) return "0%";
    const pct = (parseInt(e.weight, 10) || 0) / total * 100;
    return `${pct >= 10 ? Math.round(pct) : pct.toFixed(1)}%`;
  }

  function entryRow(sp, e, i) {
    const p = entryTarget(e);
    const tab = S.tabs.find(t => t.id === p.tab);
    const subs = tab?.subtabs || [];
    const assets = assetsOf(p.subtab);
    return `<div class="fp-entry" data-i="${i}">
      <select class="fp-e-tab"><option value="">- tab -</option>
        ${S.tabs.map(t => `<option value="${t.id}" ${p.tab === t.id ? "selected" : ""}>${esc(t.name)}</option>`).join("")}
      </select>
      <select class="fp-e-sub" ${tab ? "" : "disabled"}>
        <option value="">whole tab</option>
        ${subs.map(s => `<option value="${s.id}" ${p.subtab === s.id ? "selected" : ""}>${esc(s.name)}</option>`).join("")}
      </select>
      <select class="fp-e-asset" ${p.subtab ? "" : "disabled"}>
        <option value="">whole subtab</option>
        ${assets.map(a => `<option value="${a.id}" ${p.asset === a.id ? "selected" : ""}>${esc(a.name)}</option>`).join("")}
      </select>
      <input type="number" class="fp-e-weight" min="1" value="${e.weight ?? 100}" title="weight">
      <span class="fp-e-pct dim" title="share of the pool">${entryPct(sp, e)}</span>
      <button class="ghost danger fp-e-del" title="remove entry">✕</button>
    </div>`;
  }

  function spawnSection() {
    const cur = currentSpawn();
    return `<section class="fp-sec">
      <div class="fp-sec-head"><b>Spawn points</b></div>
      <div class="fp-tools">
        <button class="fp-tool ${sel.tool === "spawn" ? "active" : ""}" data-tool="spawn">spawn</button>
        <select class="fp-spawn-sel"><option value="">- spawn -</option>
          ${spawns.map(s => `<option value="${escAttr(s.key)}" ${sel.spawnKey === s.key ? "selected" : ""}>${esc(s.tag)} (${s.entries.length})</option>`).join("")}
        </select>
        <button class="ghost fp-spawn-del" ${cur ? "" : "disabled"} title="delete this spawn">✕</button>
      </div>
      ${cur ? `<div class="fp-spawn-fields">
        <div class="fp-tools">
          <label>tag <input class="fp-spawn-tag" maxlength="64" value="${escAttr(cur.tag)}" title="the plan-local state variable key"></label>
          <label>trigger <input class="fp-spawn-trigger" list="fp-trigger-kinds" value="${escAttr(cur.trigger.kind || "")}" placeholder="on_load"></label>
          <datalist id="fp-trigger-kinds">${triggerKinds.map(k => `<option value="${escAttr(k)}">`).join("")}</datalist>
          <label>key <input class="fp-spawn-key" value="${escAttr(cur.trigger.key || "")}" placeholder="var / seconds / event"></label>
        </div>
        <div class="fp-tools">
          <label>count <input type="number" min="1" class="fp-spawn-count" value="${cur.count}"></label>
          <label>max active <input type="number" min="0" class="fp-spawn-max" value="${cur.max_active}"></label>
          <label>cooldown s <input type="number" min="0" class="fp-spawn-cd" value="${cur.cooldown}"></label>
        </div>
        <div class="fp-sec-head"><b>Pool</b><button class="ghost fp-entry-add" title="add a pool entry">+</button></div>
        ${cur.entries.map((e, i) => entryRow(cur, e, i)).join("") ||
          `<span class="dim">no targets - one entry at 100% is a fixed sprite</span>`}
        <div class="fp-spawn-mech"></div>
      </div>` : `<div class="dim">no spawn yet - pick the spawn tool and click a cell</div>`}
    </section>`;
  }

  let mechSeq = 0;
  async function fillMechanism(sp) {
    const slot = $o(".fp-spawn-mech");
    if (!slot || !eventSchema || !window.GAMForms) return;
    const seq = ++mechSeq;
    const ctx = {vocabExtras: {game_var: spawns.map(s => (s.tag || "").trim())
      .filter(Boolean)}};
    const grid = await window.GAMForms.buildForm(
      eventSchema, sp.mechanism,
      patch => { sp.mechanism = patch; markDirty(); }, ctx);
    if (seq !== mechSeq || !slot.isConnected) return;
    slot.replaceChildren(grid);
  }

  function build() {
    closeOverlay();
    ov = document.createElement("div");
    ov.className = "fp-overlay";
    ov.innerHTML = `
      <header class="fp-head">
        <button class="ghost fp-close" title="close">✕</button>
        <b class="fp-title"></b>
        <span class="fp-dirty dim"></span>
        <span class="spacer"></span>
        <label class="dim">w <input type="number" class="fp-w" min="1" style="width:5em"></label>
        <label class="dim">h <input type="number" class="fp-h" min="1" style="width:5em"></label>
        <label class="dim">default edge <select class="fp-defedge"></select></label>
        <button class="ghost fp-json" title="view the plan as JSON">JSON</button>
        <button class="fp-save" data-perm="library.write">Save</button>
      </header>
      <div class="fp-body">
        <div class="fp-canvas-wrap">
          <canvas class="fp-canvas"></canvas>
          <div class="fp-status dim"></div>
        </div>
        <aside class="fp-side"></aside>
      </div>`;
    document.body.appendChild(ov);
    $o(".fp-title").textContent = `${asset.name} - floorplan`;
    $o(".fp-close").onclick = () => close();
    $o(".fp-save").onclick = save;
    $o(".fp-json").onclick = jsonView;
    $o(".fp-w").value = plan.width;
    $o(".fp-h").value = plan.height;
    $o(".fp-w").onblur = () => setDim("w", parseInt($o(".fp-w").value, 10));
    $o(".fp-h").onblur = () => setDim("h", parseInt($o(".fp-h").value, 10));
    fillDefaultEdge();
    $o(".fp-defedge").onchange = () => {
      plan.default_edge_type_id = $o(".fp-defedge").value || null;
      markDirty();
    };
    const cv = $o(".fp-canvas");
    cv.addEventListener("mousedown", onDown);
    cv.addEventListener("mousemove", onMove);
    cv.addEventListener("mouseup", onUp);
    cv.addEventListener("mouseleave", onLeave);
    cv.addEventListener("wheel", onWheel, {passive: false});
    cv.addEventListener("contextmenu", e => e.preventDefault());
    window.addEventListener("resize", draw);
    window.addEventListener("keydown", onKey, true);
    permFilter(ov);
  }

  function closeOverlay(remove) {
    window.removeEventListener("resize", draw);
    window.removeEventListener("keydown", onKey, true);
    if (ov && remove !== false) ov.remove();
    ov = null;
  }

  function close() {
    if (!ov) return;
    if (!dirty) { closeOverlay(); return; }
    confirmDialog("Discard unsaved floorplan changes?", () => {
      dirty = false;
      closeOverlay();
    }, "Discard");
  }

  function onKey(e) {
    // capture phase: the generic modal Escape handler runs later on bubble,
    // so this check still sees an open dialog and leaves the editor alone
    if (!document.getElementById("modal-backdrop").classList.contains("hidden")) return;
    if (["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName)) return;
    if (e.key === "Escape" && ov) { e.preventDefault(); close(); }
  }

  function fillDefaultEdge() {
    const s = $o(".fp-defedge");
    if (!s) return;
    const edges = types.filter(t => t.category === "edge");
    s.innerHTML = `<option value="">none</option>` + edges.map(t =>
      `<option value="${t.id}">${esc(t.name)}</option>`).join("");
    s.value = plan.default_edge_type_id || "";
  }

  function markDirty() {
    dirty = true;
    if ($o(".fp-dirty")) $o(".fp-dirty").textContent = "unsaved";
  }

  function setDim(axis, v) {
    const cap = S.meta?.floorplan?.max_dim || 250;
    if (!Number.isInteger(v) || v < 1) { flashDim(); return; }
    if (v > cap) { status(`dimensions are capped at ${cap} in Settings`, true); flashDim(); return; }
    if (axis === "w") plan.width = v; else plan.height = v;
    markDirty(); draw();
  }

  function flashDim() {
    $o(".fp-w").value = plan.width;
    $o(".fp-h").value = plan.height;
  }

  /* --------------------------------------------------------------- canvas */
  function fitView() {
    const cv = $o(".fp-canvas");
    if (!cv) return;
    const w = cv.clientWidth || 800, h = cv.clientHeight || 500;
    const cell = Math.max(4, Math.min(48, Math.floor(Math.min(
      (w - 40) / Math.max(1, plan.width), (h - 40) / Math.max(1, plan.height)))));
    view = {cell, ox: 20, oy: 20};
  }

  function draw() {
    const cv = $o(".fp-canvas");
    if (!cv) return;
    const dpr = window.devicePixelRatio || 1;
    const W = cv.clientWidth || 800, H = cv.clientHeight || 500;
    if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) {
      cv.width = Math.round(W * dpr);
      cv.height = Math.round(H * dpr);
    }
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    const cs = view.cell;
    const px = x => view.ox + x * cs;
    const py = y => view.oy + y * cs;
    const strokeEdge = (x1, y1, x2, y2, lw, style, dash = []) => {
      ctx.strokeStyle = style;
      ctx.lineWidth = lw;
      ctx.lineCap = "round";
      ctx.setLineDash(dash);
      ctx.beginPath();
      if (y1 === y2) {   // horizontal neighbours: vertical border at max x
        const bx = Math.max(x1, x2);
        ctx.moveTo(px(bx), py(y1) + lw / 2);
        ctx.lineTo(px(bx), py(y1 + 1) - lw / 2);
      } else {          // vertical neighbours: horizontal border at max y
        const by = Math.max(y1, y2);
        ctx.moveTo(px(x1) + lw / 2, py(by));
        ctx.lineTo(px(x1 + 1) - lw / 2, py(by));
      }
      ctx.stroke();
      ctx.setLineDash([]);
    };
    // plan bounds
    ctx.fillStyle = "#14161a";
    ctx.fillRect(px(0), py(0), plan.width * cs, plan.height * cs);
    // cells
    for (const [k, tid] of cellMap) {
      const [x, y] = k.split(",").map(Number);
      const t = typeById(tid);
      ctx.fillStyle = t ? t.color : "#666";
      ctx.fillRect(px(x), py(y), cs, cs);
    }
    // movement overlay: blocked cells tint, read-only from the type flags
    if (sel.moveOverlay) {
      for (const [k, tid] of cellMap) {
        const t = typeById(tid);
        if (!t || t.passable !== false) continue;
        const [x, y] = k.split(",").map(Number);
        ctx.fillStyle = "rgba(255,68,68,0.4)";
        ctx.fillRect(px(x), py(y), cs, cs);
      }
    }
    // grid
    if (cs >= 8) {
      ctx.strokeStyle = "rgba(255,255,255,0.08)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let x = 0; x <= plan.width; x++) {
        ctx.moveTo(px(x) + 0.5, py(0)); ctx.lineTo(px(x) + 0.5, py(plan.height));
      }
      for (let y = 0; y <= plan.height; y++) {
        ctx.moveTo(px(0), py(y) + 0.5); ctx.lineTo(px(plan.width), py(y) + 0.5);
      }
      ctx.stroke();
    }
    // plan border
    ctx.strokeStyle = "rgba(255,255,255,0.45)";
    ctx.lineWidth = 1;
    ctx.strokeRect(px(0) + 0.5, py(0) + 0.5, plan.width * cs, plan.height * cs);
    // edges
    const lw = Math.max(2, cs * 0.2);
    for (const [k, tid] of edgeMap) {
      const [x1, y1, x2, y2] = k.split(",").map(Number);
      const t = typeById(tid);
      strokeEdge(x1, y1, x2, y2, lw, t ? t.color : "#aaa");
    }
    if (sel.moveOverlay) {
      for (const [k, tid] of edgeMap) {
        const t = typeById(tid);
        if (!t || (!t.blocks_movement && !t.is_door)) continue;
        const [x1, y1, x2, y2] = k.split(",").map(Number);
        strokeEdge(x1, y1, x2, y2, Math.max(2, cs * 0.12),
                   t.is_door ? "#4dd0e1" : "#ff4444",
                   t.is_door ? [4, 3] : []);
      }
    }
    // overlays: per-cell glyph stacks, slots derived from the count
    const byCell = new Map();
    placements.forEach((p, idx) => {
      for (let yy = p.y; yy < p.y + p.h; yy++)
        for (let xx = p.x; xx < p.x + p.w; xx++) {
          const k = `${xx},${yy}`;
          if (!byCell.has(k)) byCell.set(k, []);
          byCell.get(k).push({p, idx, xx, yy});
        }
    });
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    for (const [k, list] of byCell) {
      const [x, y] = k.split(",").map(Number);
      const n = Math.min(MAX_OVERLAYS, list.length);
      list.slice(0, MAX_OVERLAYS).forEach((entry, i) => {
        const t = typeById(entry.p.type_id);
        if (!t) return;
        const pos = slotPos(i, n);
        let glyph = t.symbol || "?";
        if (entry.p.mode === "large")
          glyph += String.fromCharCode(97 + (entry.yy - entry.p.y) * entry.p.w
                                          + (entry.xx - entry.p.x));
        ctx.fillStyle = t.color;
        ctx.strokeStyle = "rgba(0,0,0,0.75)";
        ctx.lineWidth = Math.max(1, cs * 0.08);
        ctx.font = `bold ${Math.max(7, Math.floor(cs * 0.34))}px sans-serif`;
        ctx.strokeText(glyph, px(x + pos.fx), py(y + pos.fy));
        ctx.fillText(glyph, px(x + pos.fx), py(y + pos.fy));
      });
    }
    // portals: diamond marker in the cell centre, pair colour shared by
    // both ends (stored once on the link), label above it
    for (const p of portals) {
      const cx = px(p.x) + cs / 2, cy = py(p.y) + cs / 2;
      const col = p.link?.color || "#c58af9";
      const rad = Math.max(3, cs * 0.28);
      ctx.beginPath();
      ctx.moveTo(cx, cy - rad);
      ctx.lineTo(cx + rad, cy);
      ctx.lineTo(cx, cy + rad);
      ctx.lineTo(cx - rad, cy);
      ctx.closePath();
      ctx.fillStyle = col;
      ctx.fill();
      ctx.strokeStyle = "rgba(0,0,0,0.8)";
      ctx.lineWidth = Math.max(1, cs * 0.06);
      ctx.stroke();
      const text = p.label || p.name || "";
      if (text && cs >= 14) {
        ctx.font = `${Math.max(8, Math.floor(cs * 0.28))}px sans-serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "bottom";
        ctx.fillStyle = "#fff";
        ctx.strokeStyle = "rgba(0,0,0,0.85)";
        ctx.lineWidth = 2;
        ctx.strokeText(text, cx, cy - rad - 1);
        ctx.fillText(text, cx, cy - rad - 1);
      }
    }
    // spawn points: ring + tag, always visible so they cannot be lost.
    // Several spawns on one cell stack as growing rings.
    const perCell = new Map();
    for (const sp of spawns) {
      const k = `${sp.x},${sp.y}`;
      const n = perCell.get(k) || 0;
      perCell.set(k, n + 1);
      const cx = px(sp.x) + cs / 2, cy = py(sp.y) + cs / 2;
      const rad = Math.max(4, cs * 0.3) + n * Math.max(2, cs * 0.12);
      const active = sp.key === sel.spawnKey;
      ctx.strokeStyle = active ? "#fff" : "#7cfc5a";
      ctx.lineWidth = Math.max(active ? 3 : 2, cs * (active ? 0.12 : 0.09));
      ctx.beginPath();
      ctx.arc(cx, cy, rad, 0, Math.PI * 2);
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(cx - rad, cy); ctx.lineTo(cx + rad, cy);
      ctx.moveTo(cx, cy - rad); ctx.lineTo(cx, cy + rad);
      ctx.stroke();
      if (active && cs >= 12) {
        ctx.font = `${Math.max(8, Math.floor(cs * 0.26))}px sans-serif`;
        ctx.textAlign = "left";
        ctx.textBaseline = "bottom";
        ctx.fillStyle = "#fff";
        ctx.strokeStyle = "rgba(0,0,0,0.85)";
        ctx.lineWidth = 2;
        ctx.strokeText(sp.tag, cx + rad + 2, cy - rad);
        ctx.fillText(sp.tag, cx + rad + 2, cy - rad);
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
      }
    }
    // edge anchor + drag ghost
    if (edgeAnchor) {
      ctx.strokeStyle = "#fff";
      ctx.lineWidth = 2;
      ctx.setLineDash([4, 3]);
      ctx.strokeRect(px(edgeAnchor.x) + 1, py(edgeAnchor.y) + 1, cs - 2, cs - 2);
      ctx.setLineDash([]);
    }
    if (drag && drag.start && drag.cur) {
      const r = rect(drag.start, drag.cur);
      ctx.fillStyle = "rgba(255,255,255,0.22)";
      ctx.strokeStyle = "#fff";
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 3]);
      ctx.fillRect(px(r.x), py(r.y), r.w * cs, r.h * cs);
      ctx.strokeRect(px(r.x) + 0.5, py(r.y) + 0.5, r.w * cs, r.h * cs);
      ctx.setLineDash([]);
    }
    const st = $o(".fp-status");
    if (st) st.textContent =
      `${plan.width}x${plan.height} · ${cellMap.size} cells · ${edgeMap.size} edges · ` +
      `${placements.length} in-cell · ${spawns.length} spawns · zoom ${Math.round(cs)}px`;
  }

  function slotPos(i, n) {
    if (n <= 1) return {fx: .5, fy: .5};
    if (n === 2) return [{fx: .27, fy: .5}, {fx: .73, fy: .5}][i];
    if (n === 3) return [{fx: .25, fy: .5}, {fx: .75, fy: .25},
                        {fx: .75, fy: .75}][i];
    return [{fx: .25, fy: .25}, {fx: .75, fy: .25},
            {fx: .25, fy: .75}, {fx: .75, fy: .75}][i];
  }

  function rect(a, b) {
    return {x: Math.min(a.x, b.x), y: Math.min(a.y, b.y),
            w: Math.abs(a.x - b.x) + 1, h: Math.abs(a.y - b.y) + 1};
  }

  function cellAt(e) {
    const cv = $o(".fp-canvas");
    const r = cv.getBoundingClientRect();
    return {x: Math.floor((e.clientX - r.left - view.ox) / view.cell),
            y: Math.floor((e.clientY - r.top - view.oy) / view.cell)};
  }

  function onWheel(e) {
    e.preventDefault();
    const cv = $o(".fp-canvas");
    const r = cv.getBoundingClientRect();
    const mx = e.clientX - r.left, my = e.clientY - r.top;
    const wx = (mx - view.ox) / view.cell, wy = (my - view.oy) / view.cell;
    const next = Math.max(4, Math.min(64, view.cell * (e.deltaY < 0 ? 1.15 : 1 / 1.15)));
    view.cell = Math.round(next);
    view.ox = mx - wx * view.cell;
    view.oy = my - wy * view.cell;
    draw();
  }

  function onDown(e) {
    if (!ov) return;
    if (e.button === 1 || (e.button === 0 && e.shiftKey)) {
      drag = {kind: "pan", sx: e.clientX, sy: e.clientY, ox: view.ox, oy: view.oy};
      e.preventDefault();
      return;
    }
    if (e.button !== 0) return;
    if (!can("library.write")) return;   // readers pan and zoom, they cannot edit
    const c = cellAt(e);
    if (sel.tool === "portal") {
      if (c.x < 0 || c.y < 0 || c.x >= plan.width || c.y >= plan.height) return;
      if (sel.portalMode === "add") {
        const hit = portalAt(c.x, c.y);
        if (hit) sel.portalId = hit.id || hit.key;
        else {
          const p = {key: `new-${++newSeq}`, id: null, name: nextPortalName(),
                     label: "", x: c.x, y: c.y, link: null};
          portals.push(p);
          sel.portalId = p.key;
          markDirty();
        }
      } else {
        const hit = portalAt(c.x, c.y);
        if (hit) {
          portals = portals.filter(x => x !== hit);
          if (sel.portalId === (hit.id || hit.key)) sel.portalId = null;
          markDirty();
        }
      }
      renderSidebar();
      draw();
      return;
    }
    if (sel.tool === "edge") {
      if (!edgeAnchor) { edgeAnchor = c; draw(); return; }
      commitEdge(edgeAnchor, c);
      edgeAnchor = null;
      draw();
      return;
    }
    if (sel.tool === "spawn") {
      if (c.x < 0 || c.y < 0 || c.x >= plan.width || c.y >= plan.height) return;
      const hit = spawns.find(s => s.x === c.x && s.y === c.y);
      if (hit) {
        sel.spawnKey = hit.key;
      } else {
        const sp = {key: `new-${++spawnSeq}`, id: null, tag: nextSpawnTag(),
                    x: c.x, y: c.y, trigger: {kind: "on_load", key: ""},
                    count: 1, max_active: 0, cooldown: 0,
                    mechanism: {segments: []}, entries: []};
        spawns.push(sp);
        sel.spawnKey = sp.key;
      }
      markDirty();
      renderSidebar();
      draw();
      return;
    }
    drag = {kind: sel.tool, start: c, cur: c};
    draw();
  }

  function onMove(e) {
    if (!ov) return;
    if (drag && drag.kind === "pan") {
      view.ox = drag.ox + (e.clientX - drag.sx);
      view.oy = drag.oy + (e.clientY - drag.sy);
      draw();
      return;
    }
    if (!drag) return;
    drag.cur = cellAt(e);
    draw();
  }

  function onUp() {
    if (!ov || !drag) return;
    if (drag.kind === "pan") { drag = null; return; }
    const r = rect(drag.start, drag.cur);
    const kind = drag.kind;
    drag = null;
    if (kind === "cell") paintCells(r, sel.cellType);
    else if (kind === "erase") paintCells(r, null);
    else if (kind === "overlay") {
      if (sel.overlayMode === "add") addPlacements(r, sel.shape, sel.overlayType);
      else removePlacements(r, sel.overlayType);
    }
    draw();
  }

  function onLeave() {
    if (drag && drag.kind !== "pan") { drag = null; draw(); }
  }

  /* ------------------------------------------------------------- painting */
  function cellTypeAt(x, y) {
    const tid = cellMap.get(`${x},${y}`);
    return tid ? libById(tid) || typeById(tid) : null;
  }

  function removeEdgesAt(x, y) {
    for (const k of [...edgeMap.keys()]) {
      const [x1, y1, x2, y2] = k.split(",").map(Number);
      if ((x1 === x && y1 === y) || (x2 === x && y2 === y)) edgeMap.delete(k);
    }
  }

  function removePlacementsAt(x, y) {
    placements = placements.filter(p =>
      !(x >= p.x && x < p.x + p.w && y >= p.y && y < p.y + p.h));
  }

  function paintCells(r, typeId) {
    if (!typeId && sel.tool !== "erase") return;
    if (typeId && (libById(typeId)?.category || typeById(typeId)?.category) !== "cell") return;
    for (let y = r.y; y < r.y + r.h; y++)
      for (let x = r.x; x < r.x + r.w; x++) {
        if (x < 0 || y < 0) continue;
        const k = `${x},${y}`;
        if (typeId === null) {          // eraser
          if (!cellMap.has(k)) continue;
          cellMap.delete(k);
          removeEdgesAt(x, y);
          removePlacementsAt(x, y);
        } else {
          if (cellMap.get(k) === typeId) continue;
          removeEdgesAt(x, y);          // a changed cell loses its borders
          cellMap.set(k, typeId);
        }
      }
    if (typeId !== null) autoWalls(r);
    growTo(r);
    markDirty();
  }

  function autoWalls(r) {
    const defaultEdge = plan.default_edge_type_id;
    for (let y = r.y; y < r.y + r.h; y++)
      for (let x = r.x; x < r.x + r.w; x++) {
        const me = cellTypeAt(x, y);
        if (!me) continue;
        for (const [dx, dy] of [[0, -1], [0, 1], [-1, 0], [1, 0]]) {
          const nx = x + dx, ny = y + dy;
          const nb = cellTypeAt(nx, ny);
          if (nb && nb.id === me.id) continue;        // same room interior
          const walled = me.auto_wall || (nb && nb.auto_wall);
          if (!walled) continue;
          const key = dx === 0
            ? `${x},${Math.min(y, ny)},${x},${Math.max(y, ny)}`
            : `${Math.min(x, nx)},${y},${Math.max(x, nx)},${y}`;
          if (edgeMap.has(key)) continue;             // explicit door/wall wins
          const t = me.auto_wall
            ? (me.default_edge_type_id || defaultEdge)
            : (nb.default_edge_type_id || defaultEdge);
          if (t) edgeMap.set(key, t);
        }
      }
  }

  function growTo(r) {
    let changed = false;
    if (r.x + r.w > plan.width) { plan.width = r.x + r.w; changed = true; }
    if (r.y + r.h > plan.height) { plan.height = r.y + r.h; changed = true; }
    if (changed) {
      $o(".fp-w").value = plan.width;
      $o(".fp-h").value = plan.height;
    }
  }

  function commitEdge(a, b) {
    if (Math.abs(a.x - b.x) + Math.abs(a.y - b.y) !== 1) {
      status("edge endpoints must be adjacent cells", true);
      return;
    }
    const key = a.x < b.x || (a.x === b.x && a.y <= b.y)
      ? `${a.x},${a.y},${b.x},${b.y}` : `${b.x},${b.y},${a.x},${a.y}`;
    if (sel.edgeMode === "remove") {
      if (!edgeMap.has(key)) { status("no edge object there", true); return; }
      if (sel.edgeType && edgeMap.get(key) !== sel.edgeType) {
        status(`that edge holds '${typeById(edgeMap.get(key))?.name || "another type"}' - select it to remove`, true);
        return;
      }
      edgeMap.delete(key);
    } else {
      if (!sel.edgeType) { status("pick an edge type first", true); return; }
      edgeMap.set(key, sel.edgeType);
    }
    markDirty();
  }

  function placementsCovering(x, y) {
    return placements.filter(p => x >= p.x && x < p.x + p.w
                                  && y >= p.y && y < p.y + p.h);
  }

  function addPlacements(r, shape, typeId) {
    if (!typeId) { status("pick an in-cell type first", true); return; }
    if (shape === "single") r = {x: r.x, y: r.y, w: 1, h: 1};
    if (shape === "many") {
      for (let y = r.y; y < r.y + r.h; y++)
        for (let x = r.x; x < r.x + r.w; x++)
          if (placementsCovering(x, y).length + 1 > MAX_OVERLAYS) {
            status(`cell ${x},${y} already holds ${MAX_OVERLAYS} in-cell objects`, true);
            return;
          }
      for (let y = r.y; y < r.y + r.h; y++)
        for (let x = r.x; x < r.x + r.w; x++)
          placements.push({type_id: typeId, x, y, w: 1, h: 1, mode: "single",
                           sort_order: (placements.length + 1) * 1000});
    } else {   // large: one spanning object, letters per cell
      for (let y = r.y; y < r.y + r.h; y++)
        for (let x = r.x; x < r.x + r.w; x++)
          if (placementsCovering(x, y).length + 1 > MAX_OVERLAYS) {
            status(`cell ${x},${y} already holds ${MAX_OVERLAYS} in-cell objects`, true);
            return;
          }
      placements.push({type_id: typeId, x: r.x, y: r.y, w: r.w, h: r.h,
                       mode: "large", sort_order: (placements.length + 1) * 1000});
    }
    markDirty();
  }

  function removePlacements(r, typeId) {
    const before = placements.length;
    placements = placements.filter(p => {
      if (typeId && p.type_id !== typeId) return true;
      const hit = p.x < r.x + r.w && r.x < p.x + p.w
               && p.y < r.y + r.h && r.y < p.y + p.h;
      return !hit;
    });
    if (placements.length !== before) markDirty();
  }

  function status(msg, isErr = false) {
    const el = $o(".fp-status");
    if (!el) return;
    el.textContent = msg;
    el.classList.toggle("error", isErr);
    setTimeout(draw, 2500);
  }

  /* -------------------------------------------------------------- sidebar */
  function renderSidebar() {
    const side = $o(".fp-side");
    if (!side) return;
    const byCat = {cell: [], edge: [], overlay: []};
    for (const t of types) (byCat[t.category] ||= []).push(t);
    const cur = currentPortal();
    const partnerOpts = portalPartners.filter(p =>
      p.id !== cur?.id && !portals.some(x => x.id === p.id)).map(p =>
      `<option value="${p.id}">${esc(p.name)} - ${esc(p.tab)} / ${esc(p.subtab)} / ${esc(p.asset)}</option>`).join("");
    const row = (t, cat) => `
      <div class="fp-type-row">
        <button class="fp-type ${sel[cat + "Type"] === t.id ? "active" : ""}"
                data-cat="${cat}" data-id="${t.id}" title="${escAttr(t.name)}">
          <i style="background:${escAttr(t.color)}"></i>${esc(t.name)}
          ${t.category === "overlay" && t.symbol ? `<span class="fp-glyph">${esc(t.symbol)}</span>` : ""}
          ${t.linked_asset ? `<span class="fp-link" title="linked to ${escAttr(t.linked_asset.tab + " / " + t.linked_asset.subtab + " / " + t.linked_asset.name)}">↗</span>` : ""}
        </button>
        <button class="ghost fp-edit" data-id="${t.id}" title="edit type">✎</button>
      </div>`;
    side.innerHTML = `
      <section class="fp-sec">
        <div class="fp-sec-head"><b>Plan</b></div>
        <div class="fp-tools">
          <label class="dim"><input type="checkbox" class="fp-move-view" ${sel.moveOverlay ? "checked" : ""}> movement</label>
        </div>
      </section>
      <section class="fp-sec">
        <div class="fp-sec-head"><b>Cells</b>
          <button class="ghost fp-new" data-cat="cell" data-perm="library.write">+</button></div>
        <div class="fp-tools">
          <button class="fp-tool ${sel.tool === "cell" ? "active" : ""}" data-tool="cell">paint</button>
          <button class="fp-tool ${sel.tool === "erase" ? "active" : ""}" data-tool="erase">erase</button>
        </div>
        <div class="fp-type-list">${byCat.cell.map(t => row(t, "cell")).join("") ||
          `<span class="dim">no cell types yet</span>`}</div>
      </section>
      <section class="fp-sec">
        <div class="fp-sec-head"><b>Between cells</b>
          <button class="ghost fp-new" data-cat="edge" data-perm="library.write">+</button></div>
        <div class="fp-tools">
          <button class="fp-tool ${sel.tool === "edge" && sel.edgeMode === "add" ? "active" : ""}" data-edge="add">add</button>
          <button class="fp-tool ${sel.tool === "edge" && sel.edgeMode === "remove" ? "active" : ""}" data-edge="remove">remove</button>
        </div>
        <div class="fp-type-list">${byCat.edge.map(t => row(t, "edge")).join("") ||
          `<span class="dim">no edge types yet</span>`}</div>
      </section>
      <section class="fp-sec">
        <div class="fp-sec-head"><b>In-cell</b>
          <button class="ghost fp-new" data-cat="overlay" data-perm="library.write">+</button></div>
        <div class="fp-tools">
          <button class="fp-tool ${sel.tool === "overlay" && sel.overlayMode === "add" ? "active" : ""}" data-over="add">add</button>
          <button class="fp-tool ${sel.tool === "overlay" && sel.overlayMode === "remove" ? "active" : ""}" data-over="remove">remove</button>
          <select class="fp-shape">
            ${["single", "many", "large"].map(m => `<option value="${m}" ${sel.shape === m ? "selected" : ""}>${m}</option>`).join("")}
          </select>
        </div>
        <div class="fp-type-list">${byCat.overlay.map(t => row(t, "overlay")).join("") ||
          `<span class="dim">no in-cell types yet</span>`}</div>
      </section>
      <section class="fp-sec">
        <div class="fp-sec-head"><b>Portals</b></div>
        <div class="fp-tools">
          <select class="fp-portal-sel">
            <option value="">- portal -</option>
            ${portals.map(p => `<option value="${p.id || p.key}" ${sel.portalId === (p.id || p.key) ? "selected" : ""}>${esc(p.name)}${p.link ? " ↔ " + esc(p.link.name) : ""}</option>`).join("")}
          </select>
          <button class="fp-tool ${sel.tool === "portal" && sel.portalMode === "add" ? "active" : ""}" data-portal="add">add</button>
          <button class="fp-tool ${sel.tool === "portal" && sel.portalMode === "remove" ? "active" : ""}" data-portal="remove">remove</button>
        </div>
        ${cur ? `<div class="fp-portal-fields">
          <label>name <input class="fp-portal-name" maxlength="64" value="${escAttr(cur.name)}"></label>
          <label>label <input class="fp-portal-label" value="${escAttr(cur.label || "")}"></label>
          <div class="fp-tools">
            <label>colour <input type="color" class="fp-portal-color"
              value="${escAttr(cur.link?.color || "#c58af9")}" ${cur.link ? "" : "disabled"}></label>
            <span class="dim">${cur.link ? "shared by both ends" : "link first to pick a colour"}</span>
          </div>
          <div class="fp-tools">
            <select class="fp-portal-partner"><option value="">link to…</option>${partnerOpts}</select>
            <button class="ghost fp-portal-link" ${cur.link || !cur.id ? "disabled" : ""}>link</button>
            <button class="ghost fp-portal-unlink" ${cur.link ? "" : "disabled"}>unlink</button>
          </div>
          <div class="dim fp-portal-info">${cur.link
            ? `↔ ${esc(cur.link.name)} (${esc(cur.link.tab)} / ${esc(cur.link.subtab)} / ${esc(cur.link.asset)})`
            : (cur.id ? "not linked" : "save the plan to link this portal")}</div>
        </div>` : `<span class="dim">no portal yet - pick add and click a cell</span>`}
      </section>
      ${spawnSection()}
      <section class="fp-sec">
        <div class="fp-sec-head"><b>Library</b></div>
        <div class="fp-tools">
          <select class="fp-palette"><option value="">apply palette…</option>
            ${palettes.map(p => `<option value="${p.id}">${esc(p.name)} (${p.types.length})</option>`).join("")}
          </select>
          <button class="ghost fp-pal-apply" data-perm="library.write">apply</button>
        </div>
        <div class="fp-tools">
          <button class="ghost fp-browse" data-perm="library.write">add types from library…</button>
          <button class="ghost fp-save-pal" data-perm="library.write">save palette…</button>
        </div>
      </section>`;
    $oa(".fp-type").forEach(b => b.onclick = () => {
      const cat = b.dataset.cat;
      sel[cat + "Type"] = b.dataset.id;
      sel.tool = cat === "cell" ? "cell" : cat === "edge" ? "edge" : "overlay";
      if (cat === "edge") sel.edgeMode = sel.edgeMode || "add";
      renderSidebar(); draw();
    });
    $oa(".fp-tool[data-tool]").forEach(b => b.onclick = () => {
      sel.tool = b.dataset.tool; edgeAnchor = null; renderSidebar(); draw();
    });
    $oa(".fp-tool[data-edge]").forEach(b => b.onclick = () => {
      sel.tool = "edge"; sel.edgeMode = b.dataset.edge; edgeAnchor = null;
      renderSidebar(); draw();
    });
    $oa(".fp-tool[data-over]").forEach(b => b.onclick = () => {
      sel.tool = "overlay"; sel.overlayMode = b.dataset.over; renderSidebar(); draw();
    });
    $o(".fp-shape").onchange = e => { sel.shape = e.target.value; };
    const curSpawn = currentSpawn();
    const ssel = $o(".fp-spawn-sel");
    if (ssel) ssel.onchange = () => {
      sel.spawnKey = ssel.value || null;
      renderSidebar(); draw();
    };
    $o(".fp-spawn-del").onclick = () => {
      if (!curSpawn) return;
      spawns = spawns.filter(s => s.key !== curSpawn.key);
      sel.spawnKey = spawns[0]?.key || null;
      markDirty(); renderSidebar(); draw();
    };
    if (curSpawn) {
      $o(".fp-spawn-tag").oninput = e => {
        curSpawn.tag = e.target.value; markDirty(); draw();
      };
      $o(".fp-spawn-trigger").oninput = e => {
        curSpawn.trigger.kind = e.target.value; markDirty();
      };
      $o(".fp-spawn-key").oninput = e => {
        curSpawn.trigger.key = e.target.value; markDirty();
      };
      $o(".fp-spawn-count").oninput = e => {
        curSpawn.count = Math.max(1, parseInt(e.target.value, 10) || 1); markDirty();
      };
      $o(".fp-spawn-max").oninput = e => {
        curSpawn.max_active = Math.max(0, parseInt(e.target.value, 10) || 0); markDirty();
      };
      $o(".fp-spawn-cd").oninput = e => {
        curSpawn.cooldown = Math.max(0, parseInt(e.target.value, 10) || 0); markDirty();
      };
      $o(".fp-entry-add").onclick = () => {
        const t = S.tabs[0];
        curSpawn.entries.push({target: t ? {kind: "tab", id: t.id,
          tab_id: t.id, tab: t.name} : null, weight: 100});
        markDirty(); renderSidebar();
      };
      $oa(".fp-entry").forEach(rowEl => {
        const i = parseInt(rowEl.dataset.i, 10);
        const e = curSpawn.entries[i];
        if (!e) return;
        const tabSel = rowEl.querySelector(".fp-e-tab");
        const subSel = rowEl.querySelector(".fp-e-sub");
        const assetSel = rowEl.querySelector(".fp-e-asset");
        const setTarget = (kind, id, extra = {}) => {
          e.target = id ? {kind, id, ...extra} : null;
          markDirty(); renderSidebar();
        };
        tabSel.onchange = () => {
          const t = S.tabs.find(x => x.id === tabSel.value);
          setTarget("tab", t?.id, t ? {tab_id: t.id, tab: t.name} : {});
        };
        subSel.onchange = () => {
          const t = S.tabs.find(x => x.id === tabSel.value);
          const s = t?.subtabs.find(x => x.id === subSel.value);
          if (s) setTarget("subtab", s.id, {tab_id: t.id, subtab_id: s.id,
                                           tab: t.name, subtab: s.name});
          else if (t) setTarget("tab", t.id, {tab_id: t.id, tab: t.name});
        };
        assetSel.onchange = () => {
          const t = S.tabs.find(x => x.id === tabSel.value);
          const s = t?.subtabs.find(x => x.id === subSel.value);
          const a = assetsOf(s?.id).find(x => x.id === assetSel.value);
          if (a) setTarget("asset", a.id, {tab_id: t.id, subtab_id: s.id,
                                          tab: t.name, subtab: s.name, asset: a.name});
          else if (s) setTarget("subtab", s.id, {tab_id: t.id, subtab_id: s.id,
                                                tab: t.name, subtab: s.name});
          else if (t) setTarget("tab", t.id, {tab_id: t.id, tab: t.name});
        };
        const w = rowEl.querySelector(".fp-e-weight");
        w.oninput = () => {
          e.weight = Math.max(1, parseInt(w.value, 10) || 1);
          markDirty();
          // every chip depends on the total, so refresh the whole pool
          $oa(".fp-entry").forEach(r2 => {
            const e2 = curSpawn.entries[parseInt(r2.dataset.i, 10)];
            const pct = r2.querySelector(".fp-e-pct");
            if (e2 && pct) pct.textContent = entryPct(curSpawn, e2);
          });
        };
        rowEl.querySelector(".fp-e-del").onclick = () => {
          curSpawn.entries.splice(i, 1);
          markDirty(); renderSidebar();
        };
      });
    }
    $o(".fp-move-view").onchange = e => {
      sel.moveOverlay = e.target.checked;
      draw();
    };
    $oa(".fp-edit").forEach(b => b.onclick = () =>
      typeDialog(libById(b.dataset.id) || typeById(b.dataset.id)));
    $oa(".fp-new").forEach(b => b.onclick = () => typeDialog(null, b.dataset.cat));
    $o(".fp-pal-apply").onclick = applyPalette;
    $o(".fp-browse").onclick = browseTypes;
    $o(".fp-save-pal").onclick = savePalette;
    const psel = $o(".fp-portal-sel");
    if (psel) psel.onchange = () => {
      sel.portalId = psel.value || null;
      renderSidebar(); draw();
    };
    $oa(".fp-tool[data-portal]").forEach(b => b.onclick = () => {
      sel.tool = "portal"; sel.portalMode = b.dataset.portal;
      renderSidebar(); draw();
    });
    if (cur) {
      $o(".fp-portal-name").oninput = e => { cur.name = e.target.value; markDirty(); };
      $o(".fp-portal-label").oninput = e => {
        cur.label = e.target.value; markDirty(); draw();
      };
      const pcol = $o(".fp-portal-color");
      if (pcol && cur.link) pcol.onchange = () => setPortalColor(cur, pcol.value);
      $o(".fp-portal-link").onclick = () =>
        linkPortal(cur, $o(".fp-portal-partner").value);
      $o(".fp-portal-unlink").onclick = () => unlinkPortal(cur);
    }
    permFilter(side);
    if (curSpawn) fillMechanism(curSpawn);
  }

  async function applyPalette() {
    const id = $o(".fp-palette").value;
    if (!id) return;
    const p = palettes.find(x => x.id === id);
    if (!p) return;
    for (const t of p.types)
      if (!types.some(x => x.id === t.id)) types.push(t);
    markDirty(); renderSidebar(); draw();
  }

  async function savePalette() {
    const name = prompt("Palette name:");
    if (!name || !name.trim()) return;
    try {
      await jget("/api/floorplan/palettes", "POST",
                 {name: name.trim(), type_ids: types.map(t => t.id)});
      await refreshLibraries();
      renderSidebar();
    } catch (err) { alert(err.message); }
  }

  function herePath() {
    const tab = S.tabs.find(t => t.id === S.tabId);
    const sub = tab?.subtabs.find(s => s.id === S.subId);
    return {tab: tab?.name || "", subtab: sub?.name || "",
            asset: asset?.name || ""};
  }

  async function setPortalColor(portal, color) {
    if (!portal.link) return;
    try {
      const r = await jget(`/api/floorplan/portals/${portal.link.id}/link`,
                           "PATCH", {color});
      // the pair colour is one row: every local end of this link updates
      for (const p of portals)
        if (p.link && p.link.id === portal.link.id) p.link.color = r.color;
      renderSidebar();
      draw();
    } catch (err) { status(err.message, true); }
  }

  async function linkPortal(portal, targetId) {
    if (!portal.id || !targetId) return;
    const target = portalPartners.find(p => p.id === targetId);
    if (!target) return;
    try {
      const r = await jget(`/api/floorplan/portals/${portal.id}/link`,
                           "POST", {target_id: targetId});
      const here = herePath();
      portal.link = {id: target.id, name: target.name, tab: target.tab,
                     subtab: target.subtab, asset: target.asset,
                     color: r.color};
      const other = portals.find(p => p.id === target.id);
      if (other) other.link = {id: portal.id, name: portal.name, ...here,
                               color: r.color};
      await loadPortalPartners();
      renderSidebar();
      draw();
    } catch (err) { status(err.message, true); }
  }

  async function unlinkPortal(portal) {
    if (!portal.link) return;
    try {
      const r = await jget(`/api/floorplan/portals/${portal.id}/link`, "DELETE");
      const ids = new Set(r.portal_ids || []);
      for (const p of portals)
        if (ids.has(p.id) || (p.link && ids.has(p.link.id))) p.link = null;
      await loadPortalPartners();
      renderSidebar();
      draw();
    } catch (err) { status(err.message, true); }
  }

  function browseTypes() {
    const have = new Set(types.map(t => t.id));
    const rows = library.filter(t => !have.has(t.id));
    modal(`<h3>Add object types</h3>
      <input id="fb-q" placeholder="filter…">
      <div class="fp-pick-list" id="fb-list">${rows.map(t => `
        <label class="fp-pick"><input type="checkbox" value="${t.id}">
          <i style="background:${escAttr(t.color)}"></i>${esc(t.name)}
          <span class="dim">${t.category}</span></label>`).join("") ||
        `<p class="dim">every library type is already in this plan.</p>`}</div>
      <div class="row"><button id="fb-ok">Add selected</button>
      <button class="ghost" id="fb-cancel">Cancel</button></div>`, m => {
      $("#fb-cancel", m).onclick = closeModal;
      $("#fb-q", m).oninput = e => {
        const q = e.target.value.toLowerCase();
        $all(".fp-pick", m).forEach(l => l.classList.toggle(
          "hidden", q && !l.textContent.toLowerCase().includes(q)));
      };
      $("#fb-ok", m).onclick = () => {
        for (const cb of $all("#fb-list input:checked", m)) {
          const t = library.find(x => x.id === cb.value);
          if (t) types.push(t);
        }
        closeModal(); markDirty(); renderSidebar(); draw();
      };
    });
  }

  /* ---------------------------------------------------------- type dialog */
  async function typeDialog(existing, category) {
    const t = existing || {category: category || "cell", name: "", color: "#888888",
                           symbol: "", auto_wall: true, default_edge_type_id: null,
                           linked_asset: null, passable: true, blocks_movement: false,
                           blocks_sight: false, is_door: false};
    const edges = library.filter(x => x.category === "edge");
    let link = t.linked_asset;
    modal(`<h3>${existing ? "Edit" : "New"} object type</h3>
      <div class="row">
        <label>category <select id="ft-cat" ${existing ? "disabled" : ""}>
          ${["cell", "edge", "overlay"].map(c => `<option value="${c}" ${t.category === c ? "selected" : ""}>${c}</option>`).join("")}
        </select></label>
        <label>name <input id="ft-name" maxlength="64" value="${escAttr(t.name)}"></label>
        <label>colour <input type="color" id="ft-color" value="${escAttr(t.color)}"></label>
      </div>
      <div class="row" id="ft-overlay-row">
        <label>glyph <input id="ft-symbol" maxlength="8" value="${escAttr(t.symbol || "")}" placeholder="1"></label>
        <span class="dim">shown in the cell centre (unique among in-cell types)</span>
      </div>
      <div class="row" id="ft-cell-row">
        <label><input type="checkbox" id="ft-autowall" ${t.auto_wall ? "checked" : ""}> wall the perimeter by default</label>
        <label>wall type <select id="ft-defedge"><option value="">plan default</option>
          ${edges.map(e => `<option value="${e.id}" ${t.default_edge_type_id === e.id ? "selected" : ""}>${esc(e.name)}</option>`).join("")}
        </select></label>
        <label><input type="checkbox" id="ft-passable" ${t.passable !== false ? "checked" : ""}> passable</label>
      </div>
      <div class="row" id="ft-edge-row">
        <label><input type="checkbox" id="ft-blockmove" ${t.blocks_movement ? "checked" : ""}> blocks movement</label>
        <label><input type="checkbox" id="ft-blocksight" ${t.blocks_sight ? "checked" : ""}> blocks sight</label>
        <label><input type="checkbox" id="ft-door" ${t.is_door ? "checked" : ""}> door</label>
        <span class="dim">movement data for exported maps</span>
      </div>
      <div class="fp-link-box">
        <div>linked asset: <span id="ft-link-label" class="dim">${link ? esc(link.tab + " / " + link.subtab + " / " + link.name) : "none"}</span>
          <button class="ghost" id="ft-link-clear" type="button">clear</button></div>
        <input id="ft-search" placeholder="search assets to link…" autocomplete="off">
        <div id="ft-results" class="fp-pick-list"></div>
      </div>
      <p class="error" id="ft-err"></p>
      <div class="card hidden" id="ft-split">
        <p>This style is also used by <b id="ft-split-n"></b> other
          floorplan(s). Propagate the change to all of them, or split off
          a copy with these edits for this floorplan only?</p>
        <div class="row"><button id="ft-split-all">Propagate to all</button>
          <button id="ft-split-one">Split off copy for this floorplan</button>
          <button class="ghost" id="ft-split-cancel">Keep editing</button></div>
      </div>
      <div class="row"><button id="ft-ok">Save</button>
      <button class="ghost" id="ft-cancel">Cancel</button>
      ${existing ? `<button class="danger" id="ft-del">Delete</button>` : ""}</div>`, m => {
      const cat = () => $("#ft-cat", m).value;
      const syncRows = () => {
        $("#ft-overlay-row", m).classList.toggle("hidden", cat() !== "overlay");
        $("#ft-cell-row", m).classList.toggle("hidden", cat() !== "cell");
        $("#ft-edge-row", m).classList.toggle("hidden", cat() !== "edge");
      };
      $("#ft-cat", m).onchange = syncRows;
      syncRows();
      $("#ft-cancel", m).onclick = closeModal;
      $("#ft-link-clear", m).onclick = () => {
        link = null; $("#ft-link-label", m).textContent = "none";
      };
      let timer = null;
      $("#ft-search", m).oninput = e => {
        clearTimeout(timer);
        const q = e.target.value.trim();
        timer = setTimeout(async () => {
          const rows = (await api(`/api/objects?q=${encodeURIComponent(q)}&limit=20`))
            .filter(r => r.kind === "asset");
          $("#ft-results", m).innerHTML = rows.map(r =>
            `<button type="button" class="fp-pick-link" data-id="${r.id}"
               data-ref="${escAttr(r.label)}">${esc(r.label)}</button>`).join("") ||
            `<span class="dim">no matching asset</span>`;
          $all(".fp-pick-link", m).forEach(b => b.onclick = () => {
            link = {id: b.dataset.id, tab: b.dataset.ref.split(" / ")[0],
                    subtab: b.dataset.ref.split(" / ")[1],
                    name: b.dataset.ref.split(" / ")[2]};
            $("#ft-link-label", m).textContent = b.dataset.ref;
            $("#ft-results", m).innerHTML = "";
          });
        }, 200);
      };
      const ok = $("#ft-ok", m);
      if (!can("library.write")) ok.disabled = true;
      const splitBox = $("#ft-split", m);
      const semNow = () => ({
        passable: cat() === "cell" ? $("#ft-passable", m).checked : true,
        blocks_movement: cat() === "edge" ? $("#ft-blockmove", m).checked : false,
        blocks_sight: cat() === "edge" ? $("#ft-blocksight", m).checked : false,
        is_door: cat() === "edge" ? $("#ft-door", m).checked : false,
      });
      const semOld = () => ({
        passable: existing?.passable !== false,
        blocks_movement: !!existing?.blocks_movement,
        blocks_sight: !!existing?.blocks_sight,
        is_door: !!existing?.is_door,
      });
      async function submit(mode) {
        const body = {
          name: $("#ft-name", m).value.trim(),
          color: $("#ft-color", m).value,
          symbol: cat() === "overlay" ? $("#ft-symbol", m).value.trim() : "",
          auto_wall: cat() === "cell" ? $("#ft-autowall", m).checked : false,
          default_edge_type_id: cat() === "cell" ? ($("#ft-defedge", m).value || null) : null,
          linked_asset_id: link ? link.id : null,
          ...semNow(),
        };
        if (!existing) body.category = cat();
        if (existing && mode) { body.mode = mode; body.asset_id = asset.id; }
        try {
          let out;
          if (existing) out = await jget(`/api/floorplan/object-types/${existing.id}`, "PATCH", body);
          else out = await jget("/api/floorplan/object-types", "POST", body);
          if (existing && out.id !== existing.id) {
            // split-off copy (PLAN §48): this plan now paints the new type
            for (const [k, v] of cellMap) if (v === existing.id) cellMap.set(k, out.id);
            for (const [k, v] of edgeMap) if (v === existing.id) edgeMap.set(k, out.id);
            placements.forEach(p => { if (p.type_id === existing.id) p.type_id = out.id; });
            if (plan?.default_edge_type_id === existing.id)
              plan.default_edge_type_id = out.id;
            const i = types.findIndex(x => x.id === existing.id);
            if (i >= 0) types[i] = out; else types.push(out);
          } else {
            const i = types.findIndex(x => x.id === out.id);
            if (i >= 0) types[i] = out; else types.push(out);
          }
          await refreshLibraries();
          closeModal(); markDirty(); renderSidebar(); fillDefaultEdge(); draw();
        } catch (err) {
          const fe = err.fieldErrors?.();
          $("#ft-err", m).textContent = fe ? fe.map(x => x.message).join("; ") : err.message;
          splitBox.classList.add("hidden");
        }
      }
      ok.onclick = async () => {
        if (!existing) return submit(null);
        const bodyName = $("#ft-name", m).value.trim();
        const now = semNow(), old = semOld();
        const changed =
          bodyName !== existing.name ||
          $("#ft-color", m).value !== existing.color ||
          (cat() === "overlay" ? $("#ft-symbol", m).value.trim() : "") !== (existing.symbol || "") ||
          (cat() === "cell" && $("#ft-autowall", m).checked) !== !!existing.auto_wall ||
          (cat() === "cell" ? ($("#ft-defedge", m).value || null) : null) !==
            (existing.default_edge_type_id || null) ||
          (link ? link.id : null) !== ((existing.linked_asset || {}).id || null) ||
          Object.keys(now).some(k => now[k] !== old[k]);
        const curUses = [...cellMap.values()].includes(existing.id) ||
          [...edgeMap.values()].includes(existing.id) ||
          placements.some(p => p.type_id === existing.id);
        const otherContent = (existing.content_assets || 0) - (curUses ? 1 : 0);
        const otherSelected = (existing.selected_assets || 0) -
          (types.some(x => x.id === existing.id) ? 1 : 0);
        const others = Math.max(otherContent, otherSelected);
        if (changed && others > 0) {
          $("#ft-split-n", m).textContent = others;
          splitBox.classList.remove("hidden");
          return;
        }
        return submit("propagate");
      };
      $("#ft-split-all", m).onclick = () => submit("propagate");
      $("#ft-split-one", m).onclick = () => submit("split");
      $("#ft-split-cancel", m).onclick = () => splitBox.classList.add("hidden");
      const del = $("#ft-del", m);
      if (del) del.onclick = async () => {
        if (!existing) return;
        try {
          await jget(`/api/floorplan/object-types/${existing.id}`, "DELETE");
          types = types.filter(x => x.id !== existing.id);
          await refreshLibraries();
          closeModal(); markDirty(); renderSidebar(); fillDefaultEdge(); draw();
        } catch (err) { $("#ft-err", m).textContent = err.message; }
      };
    }, {wide: true});
  }

  /* ------------------------------------------------------------ save/json */
  async function save() {
    const cells = [...cellMap].map(([k, tid]) => {
      const [x, y] = k.split(",").map(Number);
      return [x, y, tid];
    });
    const edges = [...edgeMap].map(([k, tid]) => {
      const [x1, y1, x2, y2] = k.split(",").map(Number);
      return [x1, y1, x2, y2, tid];
    });
    const body = {
      revision: plan.revision, width: plan.width, height: plan.height,
      default_edge_type_id: plan.default_edge_type_id,
      type_ids: types.map(t => t.id), cells, edges,
      placements: placements.map(p => ({
        type_id: p.type_id, x: p.x, y: p.y, w: p.w, h: p.h,
        mode: p.mode, sort_order: p.sort_order})),
      portals: portals.map(p => ({id: p.id, name: p.name.trim(),
                                  label: p.label || "", x: p.x, y: p.y})),
      spawns: spawns.map(sp => ({
        id: sp.id, tag: (sp.tag || "").trim(), x: sp.x, y: sp.y,
        trigger: {kind: (sp.trigger.kind || "").trim() || "on_load",
                  key: sp.trigger.key || ""},
        count: sp.count, max_active: sp.max_active, cooldown: sp.cooldown,
        mechanism: sp.mechanism,
        entries: sp.entries.filter(e => e.target).map(e => ({
          kind: e.target.kind, id: e.target.id, weight: e.weight}))})),
    };
    try {
      const curName = currentPortal()?.name;
      const curSpawnTag = currentSpawn()?.tag;
      const out = await jget(`/api/assets/${asset.id}/floorplan`, "PUT", body);
      plan = out;
      types = out.types || [];
      placements = (out.placements || []).map(p => ({...p}));
      portals = (out.portals || []).map(p =>
        ({...p, link: p.link ? {...p.link} : null}));
      spawns = (out.spawns || []).map(spawnFromApi);
      sel.portalId = portals.find(p => p.name === curName)?.id
        || portals[0]?.id || null;
      sel.spawnKey = spawns.find(s => s.tag === curSpawnTag)?.key
        || spawns[0]?.key || null;
      await loadPortalPartners();
      dirty = false;
      $o(".fp-dirty").textContent = "saved";
      fillDefaultEdge();
      renderSidebar();
      draw();
      thumbCache.set(asset.id, out);   // subtab previews repaint from the save
      for (const tp of thumbPainters) {
        if (tp.assetId === asset.id) tp.paint(out);
      }
    } catch (err) {
      if (err.status === 409) {
        confirmDialog(`${esc(err.message)}<br><br>Reload the editor from the server?`,
          () => open(asset), "Reload");
      } else {
        const fe = err.fieldErrors?.();
        status(fe ? fe.map(x => x.message).join("; ") : err.message, true);
      }
    }
  }

  function jsonView() {
    const cells = [...cellMap].map(([k, tid]) => {
      const [x, y] = k.split(",").map(Number);
      return [x, y, typeById(tid)?.name || tid];
    });
    const edges = [...edgeMap].map(([k, tid]) => {
      const [x1, y1, x2, y2] = k.split(",").map(Number);
      return [x1, y1, x2, y2, typeById(tid)?.name || tid];
    });
    const doc = {
      format: "gam-floorplan/3",
      name: asset.name, width: plan.width, height: plan.height,
      default_edge: typeById(plan.default_edge_type_id)?.name || null,
      spawn: (() => {
        const p = spawns.find(s => (s.tag || "").toLowerCase() === "player");
        return p ? [p.x, p.y] : null;
      })(),
      spawns: spawns.map(sp => {
        const total = sp.entries.reduce(
          (n, x) => n + (parseInt(x.weight, 10) || 0), 0) || 1;
        return {
          tag: sp.tag, cell: [sp.x, sp.y], trigger: sp.trigger,
          count: sp.count, max_active: sp.max_active, cooldown: sp.cooldown,
          mechanism: sp.mechanism,
          entries: sp.entries.filter(e => e.target).map(e => ({
            target: e.target.kind === "tab" ? e.target.tab
              : e.target.kind === "subtab"
                ? `${e.target.tab}/${e.target.subtab}`
                : `${e.target.tab}/${e.target.subtab}/${e.target.asset}`,
            kind: e.target.kind, weight: e.weight,
            chance: Math.round((parseInt(e.weight, 10) || 0) / total * 1000) / 10})),
        };
      }),
      types: types.map(t => {
        const rec = {category: t.category, name: t.name, color: t.color,
          linked_asset: t.linked_asset ? `${t.linked_asset.tab}/${t.linked_asset.subtab}/${t.linked_asset.name}` : null};
        if (t.category === "cell") {
          rec.auto_wall = t.auto_wall;
          rec.default_edge = typeById(t.default_edge_type_id)?.name || null;
          rec.passable = t.passable;
        } else if (t.category === "edge") {
          rec.blocks_movement = t.blocks_movement;
          rec.blocks_sight = t.blocks_sight;
          rec.is_door = t.is_door;
        } else if (t.category === "overlay") {
          rec.symbol = t.symbol;
        }
        return rec;
      }),
      cells, edges,
      placements: placements.map(p => ({type: typeById(p.type_id)?.name,
        x: p.x, y: p.y, w: p.w, h: p.h, mode: p.mode})),
      portals: portals.map(p => ({name: p.name, label: p.label, x: p.x,
        y: p.y, link: p.link ? p.link.name : null,
        color: p.link ? p.link.color : null})),
    };
    modal(`<h3>Floorplan JSON</h3>
      <p class="dim">The editor's current state. The export writes the same
         data run-length encoded plus the generic importer.</p>
      <pre class="fp-json-pre">${esc(JSON.stringify(doc, null, 2))}</pre>
      <div class="row"><button id="fj-copy">Copy</button>
      <button class="ghost" id="fj-close">Close</button></div>`, m => {
      $("#fj-close", m).onclick = closeModal;
      $("#fj-copy", m).onclick = async () => {
        try { await navigator.clipboard.writeText(JSON.stringify(doc, null, 2)); }
        catch { /* clipboard unavailable */ }
      };
    }, {wide: true});
  }

  /* ---------------------------------------------------- subtab previews */
  // A mini rendering of the plan for list row thumbs and gallery cards.
  // Plans are fetched once per asset and cached until the editor saves.
  const thumbCache = new Map();       // asset id -> plan payload
  const thumbPainters = [];           // {assetId, paint(plan)}

  function drawPreview(cv, plan, px) {
    const W = Math.max(1, plan.width || 1), H = Math.max(1, plan.height || 1);
    const cs = Math.max(2, Math.floor((px || 192) / Math.max(W, H)));
    cv.width = W * cs;
    cv.height = H * cs;
    const ctx = cv.getContext("2d");
    const byId = new Map((plan.types || []).map(t => [t.id, t]));
    ctx.fillStyle = "#14161a";
    ctx.fillRect(0, 0, cv.width, cv.height);
    for (const [x, y, tid] of plan.cells || []) {
      const t = byId.get(tid);
      ctx.fillStyle = t ? t.color : "#666";
      ctx.fillRect(x * cs, y * cs, cs, cs);
    }
    const lw = Math.max(1.5, cs * 0.22);
    ctx.lineCap = "round";
    for (const [x1, y1, x2, y2, tid] of plan.edges || []) {
      const t = byId.get(tid);
      ctx.strokeStyle = t ? t.color : "#aaa";
      ctx.lineWidth = lw;
      ctx.beginPath();
      if (y1 === y2) {
        const bx = Math.max(x1, x2);
        ctx.moveTo(bx * cs, y1 * cs + lw / 2);
        ctx.lineTo(bx * cs, (y1 + 1) * cs - lw / 2);
      } else {
        const by = Math.max(y1, y2);
        ctx.moveTo(x1 * cs + lw / 2, by * cs);
        ctx.lineTo((x1 + 1) * cs - lw / 2, by * cs);
      }
      ctx.stroke();
    }
    for (const p of plan.placements || []) {
      const t = byId.get(p.type_id);
      if (!t) continue;
      ctx.fillStyle = t.color;
      const s = Math.max(1.5, cs * 0.36);
      for (let yy = p.y; yy < p.y + p.h; yy++)
        for (let xx = p.x; xx < p.x + p.w; xx++)
          ctx.fillRect(xx * cs + cs / 2 - s / 2, yy * cs + cs / 2 - s / 2, s, s);
    }
    for (const p of plan.portals || []) {
      const cx = p.x * cs + cs / 2, cy = p.y * cs + cs / 2;
      const rad = Math.max(2, cs * 0.3);
      ctx.beginPath();
      ctx.moveTo(cx, cy - rad);
      ctx.lineTo(cx + rad, cy);
      ctx.lineTo(cx, cy + rad);
      ctx.lineTo(cx - rad, cy);
      ctx.closePath();
      ctx.fillStyle = p.link?.color || "#c58af9";
      ctx.fill();
      ctx.strokeStyle = "rgba(0,0,0,0.8)";
      ctx.lineWidth = Math.max(1, cs * 0.06);
      ctx.stroke();
    }
  }

  async function fillThumb(el, asset, px) {
    const cv = document.createElement("canvas");
    cv.className = "fp-preview";
    el.appendChild(cv);
    const paint = p => drawPreview(cv, p, px);
    thumbPainters.push({assetId: asset.id, paint});
    let plan = thumbCache.get(asset.id);
    if (!plan) {
      try {
        plan = await api(`/api/assets/${asset.id}/floorplan`);
        thumbCache.set(asset.id, plan);
      } catch {
        cv.remove();
        return;
      }
    }
    paint(plan);
  }

  /* ------------------------------------------------------------- row zone */
  function buildRowZone(zone, a) {
    zone.innerHTML = `<div class="fp-row">
      <button class="ghost fp-open">Open floorplan editor</button>
      <span class="fp-summary dim"></span></div>`;
    $(".fp-open", zone).onclick = () => open(a);
    if (S.expanded.has(a.id)) {
      api(`/api/assets/${a.id}/floorplan`).then(p => {
        $(".fp-summary", zone).textContent =
          `${p.width}x${p.height} · ${p.cells.length} cells · ${p.edges.length} edges · ${p.placements.length} in-cell · ${(p.portals || []).length} portals`;
      }).catch(() => {});
    }
  }

  return {open, buildRowZone, fillThumb};
})();

"use strict";
/* GAMLinks: the Links screen (PLAN §42 addendum) - a permanent topbar
 * screen showing the whole cross-object obj_ref relationship map as an SVG
 * diagram, with filters across the top and a readable table view.
 *
 * Data comes from GET /api/links (the object_links DB view, one query).
 * Nothing is stored client-side beyond the current render's rows: leaving
 * and re-entering the screen refetches, so the diagram always matches the
 * database. Node clicks reuse navigateToObject() from app.js.
 */
window.SCREENS = window.SCREENS || {};
window.GAMLinks = (() => {
  const NS = "http://www.w3.org/2000/svg";
  const COL_W = 210, COL_GAP = 100;
  const NODE_W = 186, NODE_H = 34, NODE_GAP = 9;
  const GROUP_HEAD = 24, GROUP_TOP = 8, GROUP_BOT = 10, GROUP_GAP = 18;
  const LEFT = 34, TOP = 34, BOTTOM = 34;

  let raw = [];
  let focusAsset = null;
  let zoom = 1;
  let mode = "diagram";
  let labels = true;

  function svg(tag, cls, attrs = {}) {
    const e = document.createElementNS(NS, tag);
    if (cls) e.setAttribute("class", cls);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, String(v));
    return e;
  }

  const distinct = xs => [...new Set(xs.filter(x => x !== null && x !== undefined && x !== ""))].sort();
  const segOf = l => l.segment_kind || "field";
  const short = (s, n) => (s || "").length > n ? s.slice(0, n - 1) + "…" : (s || "");

  /** Build nodes + edges from the filtered link rows. A node is an asset,
   *  a subtab, a tab, or a dangling id; the column is its tab. */
  function buildGraph(links) {
    const nodes = new Map();
    const edges = [];
    const add = (key, n) => {
      if (!nodes.has(key)) nodes.set(key, { key, ...n });
      return nodes.get(key);
    };
    for (const l of links) {
      const src = add("a:" + l.source_asset_id, {
        kind: "asset", label: l.source_asset_name,
        tab: l.source_tab_name, sub: l.source_subtab_name,
        subKind: l.source_subtab_kind,
        tabId: l.source_tab_id, subId: l.source_subtab_id,
        assetId: l.source_asset_id,
      });
      let tgt = null;
      if (l.dangling) {
        tgt = add("x:" + l.target_id, {
          kind: "dangling", label: "deleted " + short(l.target_id, 9),
          tab: "dangling", sub: "",
        });
      } else if (l.target_kind === "asset") {
        tgt = add("a:" + l.target_asset_id, {
          kind: "asset", label: l.target_asset_name,
          tab: l.target_tab_name, sub: l.target_subtab_name,
          subKind: l.target_subtab_kind,
          tabId: l.target_tab_id, subId: l.target_subtab_id,
          assetId: l.target_asset_id,
        });
      } else if (l.target_kind === "subtab") {
        tgt = add("s:" + l.target_subtab_id, {
          kind: "subtab", label: l.target_subtab_name,
          tab: l.target_tab_name, sub: l.target_subtab_name,
          tabId: l.target_tab_id, subId: l.target_subtab_id,
        });
      } else if (l.target_kind === "tab") {
        tgt = add("t:" + l.target_tab_id, {
          kind: "tab", label: l.target_tab_name,
          tab: l.target_tab_name, sub: "",
          tabId: l.target_tab_id,
        });
      }
      if (tgt) edges.push({ src: src.key, tgt: tgt.key, l });
    }
    return { nodes, edges };
  }

  /** Deterministic column layout: one column per tab, groups per subtab.
   *  No force simulation (zero-build, no graph library). */
  function layout(nodes) {
    const tabOrder = (S.tabs || []).map(t => t.name);
    const tabs = distinct([...nodes.values()].map(n => n.tab));
    const cols = [...tabOrder.filter(t => tabs.includes(t)),
                  ...tabs.filter(t => !tabOrder.includes(t) && t !== "dangling"),
                  ...(tabs.includes("dangling") ? ["dangling"] : [])];
    const groups = [];
    let maxH = 0;
    cols.forEach((tab, ci) => {
      const colX = LEFT + ci * (COL_W + COL_GAP);
      const subs = distinct([...nodes.values()].filter(n => n.tab === tab).map(n => n.sub));
      let y = TOP;
      for (const sub of subs.length ? subs : [""]) {
        const ns = [...nodes.values()].filter(n => n.tab === tab && n.sub === sub)
          .sort((a, b) => (a.kind === "asset" ? 0 : 1) - (b.kind === "asset" ? 0 : 1)
                        || a.label.localeCompare(b.label));
        const h = GROUP_TOP + GROUP_HEAD + ns.length * (NODE_H + NODE_GAP)
                  - (ns.length ? NODE_GAP : 0) + GROUP_BOT;
        groups.push({ tab, sub, x: colX, y, w: COL_W, h, col: ci });
        let ny = y + GROUP_TOP + GROUP_HEAD;
        for (const n of ns) { n.x = colX + 12; n.y = ny; ny += NODE_H + NODE_GAP; }
        y += h + GROUP_GAP;
      }
      maxH = Math.max(maxH, y - GROUP_GAP);
    });
    return {
      cols, groups,
      w: Math.max(640, LEFT * 2 + cols.length * COL_W + Math.max(0, cols.length - 1) * COL_GAP),
      h: Math.max(300, maxH + BOTTOM),
    };
  }

  /** Cubic bezier from source to target with an explicit arrowhead polygon. */
  function edgeGeom(a, b) {
    const cy1 = a.y + NODE_H / 2, cy2 = b.y + NODE_H / 2;
    let x1, x2, c1x, c2x, ex, ey, angle;
    if (a === b) {
      x1 = a.x + NODE_W; x2 = a.x + NODE_W;
      c1x = c2x = x1 + 76; ex = x1; ey = cy2;
      return { d: `M ${x1} ${cy1} C ${c1x} ${cy1 - 40}, ${c2x} ${cy2 + 40}, ${ex} ${ey}`,
               ex, ey, angle: Math.PI, mx: x1 + 70, my: cy1 };
    }
    if (a.x < b.x) {
      x1 = a.x + NODE_W; x2 = b.x;
      const bow = Math.max(40, (x2 - x1) * 0.5);
      c1x = x1 + bow; c2x = x2 - bow; ex = x2 - 2; ey = cy2;
      angle = 0;
    } else if (a.x > b.x) {
      x1 = a.x; x2 = b.x + NODE_W;
      const bow = Math.max(40, (x1 - x2) * 0.5);
      c1x = x1 - bow; c2x = x2 + bow; ex = x2 + 2; ey = cy2;
      angle = Math.PI;
    } else {
      x1 = a.x + NODE_W; x2 = b.x + NODE_W;
      c1x = c2x = x1 + 78; ex = x2; ey = cy2;
      angle = Math.PI;
    }
    return { d: `M ${x1} ${cy1} C ${c1x} ${cy1}, ${c2x} ${cy2}, ${ex} ${ey}`,
             ex, ey, angle, mx: (x1 + x2 + c1x + c2x) / 4, my: (cy1 + cy2) / 2 };
  }

  function arrow(g) {
    const s = 7;
    const p = svg("polygon", "lk-arrow", {
      points: `0,0 ${-s * 1.7},${-s * 0.72} ${-s * 1.7},${s * 0.72}`,
      transform: `translate(${g.ex},${g.ey}) rotate(${g.angle * 180 / Math.PI})`,
    });
    return p;
  }

  function drawDiagram(host, links) {
    host.innerHTML = "";
    const { nodes, edges } = buildGraph(links);
    if (!nodes.size) {
      host.appendChild(el(`<div class="card lk-empty dim">No links match these filters. Create an obj_ref target on an event or custom field to see it here.</div>`));
      return;
    }
    const L = layout(nodes);
    const canvas = el(`<div class="lk-canvas"></div>`);
    const tip = el(`<div class="lk-tip hidden"></div>`);
    canvas.appendChild(tip);
    const s = svg("svg", "lk-svg", { viewBox: `0 0 ${L.w} ${L.h}`,
                                     width: L.w * zoom, height: L.h * zoom });

    // column titles
    L.cols.forEach((tab, ci) => {
      const t = svg("text", "lk-col-title", { x: LEFT + ci * (COL_W + COL_GAP) + 4, y: TOP - 12 });
      t.textContent = tab;
      s.appendChild(t);
    });
    // group boxes (subtab containers)
    for (const g of L.groups) {
      s.appendChild(svg("rect", "lk-group", { x: g.x, y: g.y, width: g.w, height: g.h, rx: 8 }));
      const t = svg("text", "lk-group-title", { x: g.x + 12, y: g.y + GROUP_TOP + 15 });
      t.textContent = g.sub || g.tab;
      s.appendChild(t);
    }

    const edgeEls = [];   // {src, tgt, els}
    for (const e of edges) {
      const a = nodes.get(e.src), b = nodes.get(e.tgt);
      if (!a || !b) continue;
      const g = edgeGeom(a, b);
      const cls = "lk-edge" + (e.l.dangling ? " lk-edge-dangling" : "")
                + (segOf(e.l) === "effect" ? " lk-edge-effect" : "");
      const path = svg("path", cls, { d: g.d });
      const arrowEl = arrow(g);
      arrowEl.setAttribute("class", "lk-arrow" + (e.l.dangling ? " lk-edge-dangling" : ""));
      s.appendChild(path);
      s.appendChild(arrowEl);
      if (labels && e.l.segment_kind) {
        const tx = svg("text", "lk-edge-label", { x: g.mx, y: g.my - 5, "text-anchor": "middle" });
        tx.textContent = e.l.segment_kind;
        s.appendChild(tx);
      }
      const detail = `${e.l.source_asset_name} -> ${e.l.target_ref || short(e.l.target_id, 10)}`
        + `\nvia ${e.l.source_type_name}${e.l.source_value_label ? " / " + e.l.source_value_label : ""}`
        + `\n${segOf(e.l)} · ${e.l.field_key || "field"} · ${e.l.field_path || ""}`
        + (e.l.dangling ? "\nDANGLING: target no longer exists" : "");
      const pair = [path, arrowEl];
      const rec = { src: e.src, tgt: e.tgt, els: pair };
      const hot = () => {
        s.classList.add("lk-focus");
        clearHot();
        for (const n of [...pair, ...nodeHot(a, b)]) n.classList.add("lk-hot");
        tip.textContent = detail;
        tip.classList.remove("hidden");
      };
      const cold = () => { clearHot(); s.classList.remove("lk-focus"); tip.classList.add("hidden"); };
      for (const n of pair) {
        n.style.cursor = "pointer";
        n.addEventListener("mouseenter", hot);
        n.addEventListener("mouseleave", cold);
        n.addEventListener("click", () => openNode(a));
      }
      edgeEls.push(rec);
    }

    const nodeEls = new Map();
    function clearHot() {
      $all(".lk-hot", s).forEach(n => n.classList.remove("lk-hot"));
    }
    for (const n of nodes.values()) {
      const cls = "lk-node lk-node-" + n.kind;
      const g = svg("g", cls);
      g.appendChild(svg("rect", "lk-node-rect", { x: n.x, y: n.y, width: NODE_W, height: NODE_H, rx: 6 }));
      const t = svg("text", "lk-node-text", { x: n.x + 10, y: n.y + NODE_H / 2 + 4 });
      t.textContent = short(n.label, 24);
      g.appendChild(t);
      const badge = svg("text", "lk-node-badge", { x: n.x + NODE_W - 8, y: n.y + NODE_H / 2 + 4, "text-anchor": "end" });
      badge.textContent = n.kind === "asset" ? (n.subKind || "") : n.kind;
      g.appendChild(badge);
      const title = svg("title");
      title.textContent = `${n.tab}${n.sub ? " / " + n.sub : ""} / ${n.label}`;
      g.appendChild(title);
      if (n.kind !== "dangling") g.style.cursor = "pointer";
      g.addEventListener("mouseenter", () => {
        s.classList.add("lk-focus");
        clearHot();
        g.classList.add("lk-hot");
        for (const rec of edgeEls) if (rec.src === n.key || rec.tgt === n.key) {
          rec.els.forEach(x => x.classList.add("lk-hot"));
          const other = nodes.get(rec.src === n.key ? rec.tgt : rec.src);
          if (other && nodeEls.has(other.key)) nodeEls.get(other.key).classList.add("lk-hot");
        }
      });
      g.addEventListener("mouseleave", () => { clearHot(); s.classList.remove("lk-focus"); });
      g.addEventListener("click", () => openNode(n));
      s.appendChild(g);
      nodeEls.set(n.key, g);
    }
    function nodeHot(a, b) {
      return [nodeEls.get(a.key), nodeEls.get(b.key)].filter(Boolean);
    }
    canvas.appendChild(s);
    host.appendChild(canvas);
    return s;
  }

  function openNode(n) {
    if (!n || n.kind === "dangling") return;
    navigateToObject(n.kind, n.tabId || null, n.subId || null, n.assetId || null);
  }

  function navButton(text, node, title) {
    const b = el(`<button class="ghost lk-nav" type="button"></button>`);
    b.textContent = text;
    b.title = title || "open in the library";
    b.onclick = () => openNode(node);
    return b;
  }

  function drawTable(host, links) {
    host.innerHTML = "";
    if (!links.length) {
      host.appendChild(el(`<div class="card lk-empty dim">No links match these filters.</div>`));
      return;
    }
    const box = el(`<div class="card lk-table"></div>`);
    for (const l of links) {
      const src = { kind: "asset", tabId: l.source_tab_id, subId: l.source_subtab_id,
                    assetId: l.source_asset_id };
      const tgt = l.dangling ? { kind: "dangling" }
        : { kind: l.target_kind || "asset", tabId: l.target_tab_id,
            subId: l.target_subtab_id, assetId: l.target_asset_id };
      const row = el(`<div class="lk-row"><span class="lk-src"></span>
        <span class="dim lk-arrow-txt">→</span><span class="lk-tgt"></span>
        <span class="dim lk-meta"></span></div>`);
      $(".lk-src", row).appendChild(navButton(l.source_asset_name, src, "open source asset"));
      const tbtn = navButton(l.target_ref || short(l.target_id, 10), tgt, "open target");
      if (l.dangling) { tbtn.disabled = true; tbtn.classList.add("lk-dangling"); }
      $(".lk-tgt", row).appendChild(tbtn);
      $(".lk-meta", row).textContent =
        `${l.source_type_name}${l.source_value_label ? " / " + l.source_value_label : ""}`
        + ` · ${segOf(l)} · ${l.target_kind || "dangling"}`
        + (l.dangling ? " · DANGLING" : "");
      box.appendChild(row);
    }
    host.appendChild(box);
  }

  function matches(l, f) {
    if (focusAsset && l.source_asset_id !== focusAsset && l.target_id !== focusAsset) return false;
    if (f.tab && l.source_tab_name !== f.tab && l.target_tab_name !== f.tab) return false;
    if (f.type && l.source_type_name !== f.type) return false;
    if (f.seg && segOf(l) !== f.seg) return false;
    if (f.targetKind && (l.target_kind || "dangling") !== f.targetKind) return false;
    if (f.status === "live" && l.dangling) return false;
    if (f.status === "dangling" && !l.dangling) return false;
    if (f.q) {
      const hay = [l.source_asset_name, l.source_tab_name, l.source_subtab_name,
                   l.source_type_name, l.source_value_label, l.target_ref,
                   l.target_tab_name, l.target_subtab_name, l.target_asset_name,
                   l.segment_kind].join(" ").toLowerCase();
      if (!hay.includes(f.q)) return false;
    }
    return true;
  }

  async function renderScreen(container) {
    container.innerHTML = "";
    const opts = vals => `<option value="">${vals}</option>`;
    const bar = el(`<div class="card lk-bar">
      <div class="screen-head"><h2>Links</h2><span class="dim">every cross-object relationship</span></div>
      <div class="lk-filters">
        <label>Tab <select id="lk-tab">${opts("All tabs")}</select></label>
        <label>Source type <select id="lk-type">${opts("Any type")}</select></label>
        <label>Link kind <select id="lk-seg">${opts("Any kind")}</select></label>
        <label>Target <select id="lk-target">
          <option value="">Any target</option><option value="asset">asset</option>
          <option value="subtab">subtab</option><option value="tab">tab</option>
          <option value="dangling">dangling</option></select></label>
        <label>Status <select id="lk-status">
          <option value="">All</option><option value="live">live only</option>
          <option value="dangling">dangling only</option></select></label>
        <label>Search <input id="lk-q" placeholder="name or path" type="search"></label>
      </div>
      <div class="row lk-actions">
        <button class="ghost" id="lk-diagram" type="button">Diagram</button>
        <button class="ghost" id="lk-table" type="button">Table</button>
        <label class="lk-check"><input type="checkbox" id="lk-labels" checked> edge labels</label>
        <span class="spacer"></span>
        <span class="dim" id="lk-summary"></span>
        <button class="ghost" id="lk-minus" type="button" title="zoom out">−</button>
        <button class="ghost" id="lk-fit" type="button" title="reset zoom">fit</button>
        <button class="ghost" id="lk-plus" type="button" title="zoom in">+</button>
        <button class="ghost" id="lk-refresh" type="button">Refresh</button>
      </div>
      <div id="lk-focus" class="lk-focus-row hidden"></div>
      <div id="lk-error" class="error"></div>
    </div>`);
    container.appendChild(bar);
    const body = el(`<div id="lk-body"></div>`);
    container.appendChild(body);

    const f = {
      tab: $("#lk-tab", bar), type: $("#lk-type", bar), seg: $("#lk-seg", bar),
      targetKind: $("#lk-target", bar), status: $("#lk-status", bar), q: $("#lk-q", bar),
    };
    const fill = (sel, values, first) => {
      sel.innerHTML = `<option value="">${first}</option>`;
      for (const v of values) {
        const o = document.createElement("option");
        o.value = v; o.textContent = v;
        sel.appendChild(o);
      }
    };
    fill(f.tab, (S.tabs || []).map(t => t.name), "All tabs");
    fill(f.type, distinct(raw.map(l => l.source_type_name)), "Any type");
    fill(f.seg, distinct(raw.map(segOf)), "Any kind");

    const read = () => ({
      tab: f.tab.value, type: f.type.value, seg: f.seg.value,
      targetKind: f.targetKind.value, status: f.status.value,
      q: f.q.value.trim().toLowerCase(),
    });

    function redraw() {
      const rows = raw.filter(l => matches(l, read()));
      const { nodes } = buildGraph(rows);
      $("#lk-summary", bar).textContent =
        `${rows.length} link(s) · ${nodes.size} node(s) · ${rows.filter(l => l.dangling).length} dangling`;
      $("#lk-diagram", bar).classList.toggle("active", mode === "diagram");
      $("#lk-table", bar).classList.toggle("active", mode === "table");
      $("#lk-minus", bar).hidden = mode !== "diagram";
      $("#lk-plus", bar).hidden = mode !== "diagram";
      $("#lk-fit", bar).hidden = mode !== "diagram";
      $("#lk-labels", bar).parentElement.hidden = mode !== "diagram";
      if (mode === "diagram") drawDiagram(body, rows);
      else drawTable(body, rows);
    }

    for (const c of Object.values(f)) {
      c.addEventListener(c.tagName === "INPUT" ? "input" : "change", redraw);
    }
    $("#lk-diagram", bar).onclick = () => { mode = "diagram"; redraw(); };
    $("#lk-table", bar).onclick = () => { mode = "table"; redraw(); };
    $("#lk-labels", bar).onchange = e => { labels = e.target.checked; redraw(); };
    $("#lk-minus", bar).onclick = () => { zoom = Math.max(0.4, zoom - 0.2); redraw(); };
    $("#lk-plus", bar).onclick = () => { zoom = Math.min(2.4, zoom + 0.2); redraw(); };
    $("#lk-fit", bar).onclick = () => { zoom = 1; redraw(); };
    $("#lk-refresh", bar).onclick = () => renderScreen(container);

    const fc = $("#lk-focus", bar);
    if (focusAsset) {
      const l = raw.find(x => x.source_asset_id === focusAsset);
      fc.classList.remove("hidden");
      fc.appendChild(el(`<span class="dim">Focused on ${esc(l ? l.source_asset_name : short(focusAsset, 10))}</span>`));
      const clr = el(`<button class="ghost" type="button">clear focus</button>`);
      clr.onclick = () => { focusAsset = null; renderScreen(container); };
      fc.appendChild(clr);
    }

    body.innerHTML = `<div class="card lk-empty dim">Loading relationships…</div>`;
    try {
      const r = await api("/api/links?limit=2000");
      raw = r.links || [];
      fill(f.type, distinct(raw.map(l => l.source_type_name)), "Any type");
      fill(f.seg, distinct(raw.map(segOf)), "Any kind");
      redraw();
    } catch (e) {
      $("#lk-error", bar).textContent = e.message;
      body.innerHTML = "";
    }
  }

  /** Called from an asset row's Links panel: open the map focused on it. */
  function openFor(assetId) {
    focusAsset = assetId;
    showScreen("links");
  }

  return { render: renderScreen, openFor };
})();

window.SCREENS.links = { el: "#screen-links", render: (c) => window.GAMLinks.render(c) };

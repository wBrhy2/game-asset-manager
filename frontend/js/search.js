"use strict";

/* Global search (PLAN §60): topbar box + results panel.
   q matches names/labels/paths/descriptions/notes; '*' is a wildcard.
   '+' rows are AND-ed filters on any catalog field (the server publishes
   the catalog at /api/search/fields - this file hardcodes nothing about
   which fields exist). '/' focuses, Esc closes, arrows + Enter navigate. */
(() => {
  const KIND_LABEL = {
    tab: "Tabs", subtab: "Subtabs", asset: "Assets",
    capability_type: "Capability types", template: "Templates",
    vocab: "Values", floorplan_object_type: "Floorplan objects",
    floorplan_palette: "Floorplan palettes", portal: "Portals",
  };
  const TARGETS = [
    ["everything", "Everything"], ["tab", "Tabs"], ["subtab", "Subtabs"],
    ["asset", "Assets"], ["file", "Files"], ["capability", "Capabilities"],
    ["capability_type", "Capability types"], ["template", "Templates"],
    ["vocab", "Values"], ["floorplan_object_type", "Floorplan objects"],
    ["floorplan_palette", "Floorplan palettes"], ["portal", "Portals"],
  ];
  // mirrors the server's TARGET_KINDS: the kinds a target can return
  const TARGET_KINDS = {
    everything: null, tab: ["tab"], subtab: ["subtab"], asset: ["asset"],
    file: ["asset"], capability: ["asset"],
    capability_type: ["capability_type"], template: ["template"],
    vocab: ["vocab"], floorplan_object_type: ["floorplan_object_type"],
    floorplan_palette: ["floorplan_palette"], portal: ["portal"],
  };

  const st = { fields: null, target: "everything", filters: [],
               rows: [], sel: -1, seq: 0, timer: null };

  const input = () => $("#search-input");
  const panel = () => $("#search-panel");

  /* ------------------------------------------------------------ query */
  function schedule() {
    clearTimeout(st.timer);
    st.timer = setTimeout(run, 250);
  }

  async function loadFields() {
    if (st.fields) return st.fields;
    try { st.fields = await api("/api/search/fields"); } catch { st.fields = []; }
    return st.fields;
  }

  const activeFilters = () =>
    st.filters.filter(f => f.field && (f.value || "").trim());

  async function run() {
    const q = input().value.trim();
    const filters = activeFilters();
    const host = $("#search-results");
    if (!q && !filters.length) {
      st.rows = [];
      host.innerHTML = `<span class="dim">type to search - names, descriptions, notes, any field with + filter</span>`;
      return;
    }
    const params = new URLSearchParams({ q, target: st.target, limit: "40" });
    for (const f of filters) params.append("f", `${f.field}:${f.value}`);
    const seq = ++st.seq;
    try {
      const rows = await api("/api/search?" + params.toString());
      if (seq !== st.seq) return;   // a newer keystroke owns the panel
      st.rows = rows;
      st.sel = -1;
      renderResults();
    } catch (err) {
      if (seq !== st.seq) return;
      st.rows = [];
      host.innerHTML = `<p class="error">${esc(err.message)}</p>`;
    }
  }

  /* ---------------------------------------------------------- filters */
  function applicableFields() {
    const kinds = TARGET_KINDS[st.target];
    return (st.fields || []).filter(f =>
      !kinds || f.applies_to.some(k => kinds.includes(k)));
  }

  function fieldOptions(selected) {
    const groups = new Map();
    for (const f of applicableFields()) {
      if (!groups.has(f.group)) groups.set(f.group, []);
      groups.get(f.group).push(f);
    }
    return [...groups.entries()].map(([g, fs]) =>
      `<optgroup label="${escAttr(g)}">${fs.map(f =>
        `<option value="${escAttr(f.key)}"${f.key === selected ? " selected" : ""}>${esc(f.label)}</option>`).join("")}</optgroup>`).join("");
  }

  function renderFilters() {
    const host = $("#search-filters");
    host.innerHTML = "";
    if (!st.filters.length) return;
    const usable = applicableFields();
    const usableKeys = new Set(usable.map(f => f.key));
    st.filters.forEach((f, i) => {
      if (!usableKeys.has(f.field)) f.field = usable[0]?.key || "";
      const row = el(`<div class="sf-row">
        <select class="sf-field" title="search target">${fieldOptions(f.field)}</select>
        <input class="sf-value" placeholder="value  (* wildcard)" value="${escAttr(f.value || "")}">
        <button class="ghost sf-del" title="remove filter">✕</button></div>`);
      $(".sf-field", row).onchange = e => {
        f.field = e.target.value;
        run();
      };
      $(".sf-value", row).oninput = e => { f.value = e.target.value; schedule(); };
      $(".sf-del", row).onclick = () => { st.filters.splice(i, 1); renderFilters(); run(); };
      host.appendChild(row);
    });
  }

  async function addFilter() {
    await loadFields();
    const usable = applicableFields();
    // default to a description field when the level has one (notes live
    // there), else the first field the catalog offers for this target
    const pick = usable.find(f => f.key.endsWith(".description")) || usable[0];
    st.filters.push({ field: pick ? pick.key : "", value: "" });
    renderFilters();
    const rows = $all(".sf-row .sf-value", $("#search-filters"));
    rows[rows.length - 1]?.focus();
  }

  /* ----------------------------------------------------------- results */
  function renderResults() {
    const host = $("#search-results");
    if (!st.rows.length) {
      host.innerHTML = `<span class="dim">no matches</span>`;
      return;
    }
    let html = "", cur = null;
    st.rows.forEach((r, i) => {
      if (r.kind !== cur) {
        cur = r.kind;
        html += `<div class="sr-group">${esc(KIND_LABEL[cur] || cur)}</div>`;
      }
      html += `<button class="sr-row${i === st.sel ? " on" : ""}" data-i="${i}">
        <span class="sr-label">${esc(r.label)}</span>
        <span class="sr-path dim">${esc(r.path || "")}</span></button>`;
    });
    host.innerHTML = html;
    $all(".sr-row", host).forEach(b => b.onclick = () =>
      st.rows[+b.dataset.i] && goTo(st.rows[+b.dataset.i]));
  }

  function markSelection() {
    $all(".sr-row", $("#search-results")).forEach((b, i) =>
      b.classList.toggle("on", i === st.sel));
    $(".sr-row.on", $("#search-results"))?.scrollIntoView({ block: "nearest" });
  }

  /* -------------------------------------------------------- navigation */
  function goTo(r) {
    close();
    if (["tab", "subtab", "asset"].includes(r.kind)) {
      navigateToObject(r.kind, r.tab_id, r.subtab_id, r.asset_id);
    } else if (r.kind === "capability_type" || r.kind === "template") {
      showScreen("capabilities");
    } else if (r.kind === "vocab") {
      showScreen("values");
    } else if (r.asset_id) {
      // floorplan registries have no screen of their own: open the plan
      navigateToObject("asset", r.tab_id, r.subtab_id, r.asset_id);
    }
  }

  /* ----------------------------------------------------------- open/close */
  function open() {
    panel().classList.remove("hidden");
    input().focus();
    loadFields().then(renderFilters);
    // reopening with a live query (or filters) refreshes the results
    if (input().value.trim() || activeFilters().length) run();
  }

  function close() {
    panel().classList.add("hidden");
    st.sel = -1;
  }

  const isOpen = () => !panel().classList.contains("hidden");

  /* --------------------------------------------------------------- wiring */
  function init() {
    const sel = $("#search-target");
    sel.innerHTML = TARGETS.map(([v, l]) =>
      `<option value="${v}">${esc(l)}</option>`).join("");
    sel.onchange = () => {
      st.target = sel.value;
      renderFilters();
      run();
    };
    $("#search-add-filter").onclick = addFilter;
    $("#search-close").onclick = close;

    const inp = input();
    inp.onfocus = open;
    inp.oninput = schedule;
    inp.onkeydown = e => {
      if (e.key === "Escape") { close(); inp.blur(); }
      else if (e.key === "ArrowDown" && st.rows.length) {
        e.preventDefault();
        st.sel = (st.sel + 1) % st.rows.length;
        markSelection();
      } else if (e.key === "ArrowUp" && st.rows.length) {
        e.preventDefault();
        st.sel = (st.sel - 1 + st.rows.length) % st.rows.length;
        markSelection();
      } else if (e.key === "Enter" && st.rows.length) {
        e.preventDefault();
        goTo(st.rows[st.sel >= 0 ? st.sel : 0]);
      }
    };

    // '/' anywhere outside a text field focuses the search box
    document.addEventListener("keydown", e => {
      if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey) return;
      const t = e.target;
      if (t instanceof Element && (t.tagName === "INPUT" || t.tagName === "TEXTAREA"
          || t.tagName === "SELECT" || t.isContentEditable)) return;
      e.preventDefault();
      open();
    });
    // a click outside the search widget folds the panel
    document.addEventListener("click", e => {
      if (e.target instanceof Element && !e.target.closest(".search-wrap")) close();
    });
  }

  init();
})();

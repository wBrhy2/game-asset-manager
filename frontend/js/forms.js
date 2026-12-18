"use strict";
/* GAMForms: dynamic field engine shared by capability instances, blank
 * entries, the type editor and the subtab creation dialog (PLAN §4.7).
 * Field spec: {key,label,type,required,default,min,max,vocab,options} */
window.GAMForms = (() => {
  const vocabCache = {};     // vocab name -> array of values
  const vocabKindCache = {}; // vocab name -> {value: "int"|"string"|"bool"|null}
                             // (null = the namespace carries no types)
  const vocabNoteCache = {}; // vocab name -> {value: note} (PLAN §29)
  const frefCache = {};   // file_id -> labelled row (picker display)

  async function getVocab(name) {
    if (!vocabCache[name]) {
      const rows = await api(`/api/vocab/${encodeURIComponent(name)}`).catch(() => []);
      vocabCache[name] = rows.map(r => r.value);
      const kinds = {};
      const notes = {};
      for (const r of rows) {
        kinds[r.value] = r.kind || null;
        notes[r.value] = r.note || "";
      }
      vocabKindCache[name] = kinds;
      vocabNoteCache[name] = notes;
    }
    return vocabCache[name];
  }
  /** noteOf(name, value): cache-only read of a value's registered note
   *  (PLAN §29), used as the dropdown option tooltip. Empty string when
   *  unset or the list has not been fetched (tooltips are cosmetic, so a
   *  miss is never retried). */
  function noteOf(name, value) {
    return (vocabNoteCache[name] || {})[value] || "";
  }
  /** kindOf(name, value): cache-only sync read used by the typed amount
   *  widget; unregistered or untyped (null kind) values read "int", the
   *  legacy numeric behavior (PLAN §25). */
  function kindOf(name, value) {
    return (vocabKindCache[name] || {})[value] || "int";
  }
  /** getVarKind(name, value) -> "int"|"string"|"bool" (default "int"). */
  async function getVarKind(name, value) {
    await getVocab(name);
    return kindOf(name, value);
  }
  /** Kind display names (PLAN §25): same wording as the mint dialog and
   *  the Values screen .vc-kind selects. kindLabel reads the raw cached
   *  kind, so untyped namespaces (kind null) get no label. */
  const KIND_LABEL = { int: "numeric", string: "string", bool: "boolean" };
  function kindLabel(name, value) {
    const k = (vocabKindCache[name] || {})[value];
    return k ? KIND_LABEL[k] || k : null;
  }
  function invalidateVocab(name) {
    delete vocabCache[name];
    delete vocabKindCache[name];
    delete vocabNoteCache[name];
    nsListDirty = true;
  }

  /** PLAN §29: designer vocab picker. The field designer's namespace
   *  input is a datalist combo: existing namespaces are suggested, and
   *  typing a new name still creates one (namespaces need no
   *  registration). The list is (re)filled on every designer open; a
   *  failed fetch leaves the plain text input working as before. */
  const NS_DATALIST = "gam-vocab-ns";
  let nsListDirty = true;
  function refreshNamespaceList() {
    let dl = document.getElementById(NS_DATALIST);
    if (!dl) {
      dl = document.createElement("datalist");
      dl.id = NS_DATALIST;
      document.body.append(dl);
      nsListDirty = true;
    }
    if (!nsListDirty) return;
    nsListDirty = false;
    api("/api/vocab")
      .then(rows => dl.replaceChildren(...rows.map(r => new Option(r.vocab))))
      .catch(() => { nsListDirty = true; });
  }

  /** mintVarDialog(vocabName, onCreate, onCancel): the PLAN §25 typed
   *  game-variable mint modal (app.js modal() shell, same pattern as the
   *  caps.js conflict dialog): name + value type. onCreate(value, kind)
   *  runs after the dialog closes; onCancel restores the caller's select. */
  function mintVarDialog(vocabName, onCreate, onCancel) {
    modal(`<h3>New variable</h3>
      <form id="gv-form">
        <div class="row"><input id="gv-name" placeholder="variable name"
          maxlength="64" required autofocus>
        <label class="dim">value type
          <select id="gv-kind" class="vc-kind">
            <option value="int">numeric</option>
            <option value="string">string</option>
            <option value="bool">boolean</option>
          </select></label></div>
        <p class="dim">Registers in ${esc(vocabName)} as a typed game
        variable (PLAN §25); amount fields follow its type.</p>
        <button type="submit">Create</button>
        <button type="button" class="ghost" id="gv-cancel">Cancel</button>
      </form>`, m => {
      $("#gv-cancel", m).onclick = () => { closeModal(); onCancel(); };
      $("#gv-form", m).onsubmit = e => {
        e.preventDefault();
        const value = $("#gv-name", m).value.trim();
        const kind = $("#gv-kind", m).value;
        closeModal();
        if (value) onCreate(value, kind); else onCancel();
      };
    });
  }

  function hex2rgba(hex, a = 1) {
    const m = /^#?([0-9a-f]{6})$/i.exec(hex || "");
    if (!m) return [0, 0, 0, a];
    const n = parseInt(m[1], 16);
    return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255, a];
  }
  const rgba2hex = ([r, g, b]) =>
    "#" + [r, g, b].map(x => Math.round(Math.max(0, Math.min(1, x)) * 255)
      .toString(16).padStart(2, "0")).join("");

  function parseRange(txt) {
    const t = (txt || "").trim();
    if (t.includes("..")) {
      const [a, b] = t.split("..").map(s => parseFloat(s));
      return Number.isFinite(a) && Number.isFinite(b) ? [a, b] : null;
    }
    const n = parseFloat(t);
    return Number.isFinite(n) ? n : null;
  }
  const fmtRange = v => Array.isArray(v) ? `${v[0]}..${v[1]}` : (v ?? "");

  /** dispDefault(f): a typed schema default rendered back into the one
   *  designer text input (PLAN §24 F1 fix: objects must not read "[object]").
   *  Every branch round-trips through coerceDefault unchanged: ranges as
   *  "3..10", colors as "r, g, b, a" floats (alpha preserved; a legacy
   *  3-value color still renders as hex). */
  function dispDefault(f) {
    const d = f.default;
    if (d === undefined || d === null) return "";
    if (f.type === "scalar") return String(d);   // any scalar (PLAN §25)
    if (typeof d === "string") return d;
    if (typeof d === "number") return String(d);
    if (typeof d === "boolean") return d ? "true" : "false";
    if (f.type === "size" && typeof d === "object" && !Array.isArray(d))
      return `${d.w ?? ""}x${d.h ?? ""}`;
    if (f.type === "range" && Array.isArray(d)) return fmtRange(d);
    if (f.type === "color" && Array.isArray(d))
      return d.length === 3 ? rgba2hex(d) : d.join(", ");
    if (Array.isArray(d) && d.every(x => typeof x === "string")) return d.join(", ");
    if (typeof d === "object") return JSON.stringify(d);
    return String(d);
  }

  /** coerceDefault(type, raw): the designer input back into the schema's
   *  typed value; unparseable input stays a string (the server validates). */
  function coerceDefault(type, raw) {
    switch (type) {
      case "int": return /^-?\d+$/.test(raw) ? parseInt(raw, 10) : raw;
      case "num": {
        const n = +raw;
        return raw.trim() !== "" && Number.isFinite(n) ? n : raw;
      }
      case "bool": return raw === "true" ? true : raw === "false" ? false : raw;
      case "size": {
        const m = /^(\d+)\s*[x×]\s*(\d+)$/i.exec(raw.trim());
        return m ? { w: parseInt(m[1], 10), h: parseInt(m[2], 10) } : raw;
      }
      case "color": {
        const t = raw.trim();
        if (/^#?[0-9a-f]{6}$/i.test(t)) return hex2rgba(t, 1);
        const parts = t.split(",").map(s => parseFloat(s));
        return parts.length === 4 && parts.every(Number.isFinite) ? parts : raw;
      }
      case "range": { const r = parseRange(raw); return r === null ? raw : r; }
      case "scalar":   // any scalar (PLAN §25): looks typed -> becomes typed
        if (/^-?\d+(\.\d+)?$/.test(raw)) return Number(raw);
        if (raw === "true") return true;
        if (raw === "false") return false;
        return raw;
      case "tags": return raw.split(",").map(s => s.trim()).filter(Boolean);
      case "file_ref": case "group":
        try { return JSON.parse(raw); } catch { return raw; }
      default: return raw;   // text / long / vocab: plain strings
    }
  }

  /** fileLabel(id) -> 'tab / subtab / asset · role · file', cached. */
  async function fileLabel(id) {
    if (!id) return "";
    if (frefCache[id]) return frefCache[id].label;
    try {
      const r = await api(`/api/files/${id}`);
      frefCache[r.id] = r;
      return r.label;
    } catch { return "(library file)"; }
  }

  /** frefControl(value, onChange, ctx, extraCls) -> element.
   *  Library-wide searchable file picker (PLAN §22): stores only the
   *  immutable {file_id}, shows 'tab / subtab / asset · role · file'.
   *  Typing searches every tab; an empty box lists this asset's own files
   *  first (ctx.files). */
  function frefControl(value, onChange, ctx, extraCls) {
    const wrap = document.createElement("span");
    wrap.className = "gf-fref" + (extraCls ? " " + extraCls : "");
    let ref = value && value.file_id ? value : null;
    const txt = document.createElement("input");
    txt.type = "text"; txt.className = "gf-fref-q";
    txt.placeholder = "image from library…";
    txt.autocomplete = "off";
    const clr = document.createElement("button");
    clr.type = "button"; clr.className = "ghost"; clr.textContent = "✕";
    clr.title = "clear reference";
    const drop = document.createElement("div");
    drop.className = "gf-fref-drop";
    wrap.append(txt, clr, drop);

    const ownRows = () => (ctx?.files || []).filter(x => x.role !== "preview")
      .map(x => ({ id: x.id, role: x.role,
                   label: `${x.role} · ${x.path.split("/").pop()}` }));
    const close = () => drop.classList.remove("open");
    const show = (text) => { txt.value = text || ""; };
    function renderOpts(rows) {
      drop.replaceChildren();
      for (const r of rows) {
        frefCache[r.id] = r;
        const b = document.createElement("button");
        b.type = "button"; b.className = "gf-fref-opt"; b.textContent = r.label;
        b.onclick = () => { ref = { file_id: r.id }; onChange(ref); show(r.label); close(); };
        drop.appendChild(b);
      }
      if (!drop.children.length) {
        const s = document.createElement("span");
        s.className = "dim"; s.textContent = "no matches";
        drop.appendChild(s);
      }
      drop.classList.add("open");
    }
    async function search() {
      const q = txt.value.trim();
      if (!q) return renderOpts(ownRows());
      let rows = [];
      try { rows = await api(`/api/files?q=${encodeURIComponent(q)}`); }
      catch { rows = []; }
      renderOpts(rows);
    }
    async function fillCurrent() {
      if (!ref?.file_id) return show("");
      show(await fileLabel(ref.file_id));
    }
    let timer = null;
    txt.oninput = () => { clearTimeout(timer); timer = setTimeout(search, 250); };
    txt.onfocus = () => { if (!txt.value.trim() || ref) renderOpts(ownRows()); else search(); };
    txt.onblur = () => setTimeout(close, 200);
    clr.onclick = () => { ref = null; onChange(null); show(""); close(); };
    fillCurrent();
    return wrap;
  }

  /** objControl(value, onChange, extraCls) -> Promise<element>.
   *  Cascading object-target selector for obj_ref fields (PLAN §30):
   *  Tab ▾, then Subtab ▾ once a tab is picked, then Asset ▾ once a
   *  subtab is picked - the deepest selection is the stored
   *  {"obj_id": uuid}, so "stop at the tab" targets the whole tab.
   *  Upper-level names come from the already-loaded tab tree (S.tabs),
   *  assets are fetched lazily per subtab, and a stored id re-expands
   *  through GET /api/objects/{id}; ids are immutable, so renames show
   *  the fresh names on the next render. A target whose row vanished
   *  renders as "(gone)" until re-picked. */
  async function objControl(value, onChange, extraCls) {
    const wrap = document.createElement("span");
    wrap.className = "gf-obj" + (extraCls ? " " + extraCls : "");
    let tabId = "", subId = "", assetId = "";
    const stored = value && value.obj_id ? String(value.obj_id) : "";
    if (stored) {
      try {
        const loc = await api(`/api/objects/${encodeURIComponent(stored)}`);
        tabId = loc.tab_id || (loc.kind === "tab" ? loc.id : "");
        subId = loc.subtab_id || (loc.kind === "subtab" ? loc.id : "");
        assetId = loc.kind === "asset" ? loc.id : "";
      } catch { /* target gone: the cascade starts fresh */ }
    }
    function mkSel(title, opts, val, onpick, stopLabel) {
      const s = document.createElement("select");
      s.className = "gf-obj-sel"; s.title = title;
      s.append(new Option(stopLabel, ""));
      for (const [v, label] of opts) s.append(new Option(label, v));
      if (val && !opts.some(o => o[0] === val)) s.append(new Option("(gone)", val));
      s.value = val || "";
      s.onchange = () => onpick(s.value);
      wrap.append(s);
      return s;
    }
    function draw() {
      wrap.replaceChildren();
      const tabs = (typeof S !== "undefined" ? S.tabs : []) || [];
      mkSel("target tab", tabs.map(t => [String(t.id), t.name]), tabId,
        (v) => { tabId = v; subId = ""; assetId = ""; store(); },
        "— target —");
      const tab = tabs.find(t => String(t.id) === tabId);
      if (tab) {
        mkSel("target subtab",
          (tab.subtabs || []).map(x => [String(x.id), x.name]), subId,
          (v) => { subId = v; assetId = ""; store(); }, "(whole tab)");
      }
      if (subId) {
        const aset = mkSel("target asset", [], assetId,
          (v) => { assetId = v; store(); }, "(whole subtab)");
        aset.disabled = true;
        api(`/api/subtabs/${subId}/assets`)
          .then(rows => {               // lazy: costs nothing until drilled
            aset.replaceChildren(new Option("(whole subtab)", ""));
            for (const r of rows) aset.append(new Option(r.name, String(r.id)));
            if (assetId && rows.some(r => String(r.id) === assetId))
              aset.value = assetId;
            else { aset.value = ""; assetId = ""; }
            aset.disabled = false;
          })
          .catch(() => { aset.disabled = false; });
      }
      if (tabId || subId || assetId) {
        const clr = document.createElement("button");
        clr.type = "button"; clr.className = "ghost gf-obj-clear";
        clr.textContent = "✕"; clr.title = "clear target";
        clr.onclick = () => { tabId = subId = assetId = ""; onChange(null); draw(); };
        wrap.append(clr);
      }
    }
    function store() {
      const id = assetId || subId || tabId || null;
      onChange(id ? { obj_id: id } : null);
      draw();
    }
    draw();
    return wrap;
  }

  /** fieldRow(field, value, set, ctx) -> element. ctx: {files, payload} */
  async function fieldRow(f, value, set, ctx) {
    const label = document.createElement("label");
    label.className = "gf-field gf-" + f.type;
    label.dataset.fkey = f.key;
    const name = document.createElement("span");
    name.className = "gf-label";
    name.textContent = f.label || f.key;
    if (f.required) name.textContent += " *";
    label.appendChild(name);
    const val = value === undefined ? (f.default ?? null) : value;

    const textish = (long) => {
      const el = document.createElement(long ? "textarea" : "input");
      el.value = val ?? "";
      if (f.format_hint) el.placeholder = f.format_hint;
      el.oninput = () => set(el.value);
      return el;
    };

    if (f.type === "text") label.appendChild(textish(false));
    else if (f.type === "long") {
      const ta = textish(true);
      ta.rows = Math.min(18, Math.max(4, String(val || "").split("\n").length + 1));
      ta.spellcheck = false;
      label.appendChild(ta);
    }
    else if (f.type === "int" || f.type === "num") {
      const el = document.createElement("input");
      el.type = "number"; el.step = f.type === "int" ? "1" : "any";
      if (f.min != null) el.min = f.min; if (f.max != null) el.max = f.max;
      el.value = val ?? "";
      el.oninput = () => set(el.value === "" ? null
        : (f.type === "int" ? parseInt(el.value, 10) : parseFloat(el.value)));
      label.__apply = (v) => {
        const n = (v === "" || v == null) ? null : +v;
        el.value = n ?? "";
        set(n);
      };
      label.appendChild(el);
    }
    else if (f.type === "bool") {
      const el = document.createElement("input");
      el.type = "checkbox"; el.checked = !!val;
      el.onchange = () => set(el.checked);
      label.__apply = (v) => { el.checked = !!v; set(!!v); };
      label.appendChild(el);
    }
    else if (f.type === "color") {
      const row = document.createElement("span"); row.className = "gf-inline";
      const c = document.createElement("input"); c.type = "color";
      c.value = rgba2hex(val || [0, 0, 0, 1]);
      const a = document.createElement("input"); a.type = "range";
      a.min = 0; a.max = 1; a.step = 0.05; a.value = (val || [0, 0, 0, 1])[3] ?? 1;
      const emit = () => set([...hex2rgba(c.value, 1).slice(0, 3), parseFloat(a.value)]);
      c.oninput = emit; a.oninput = emit;
      row.append(c, a); label.appendChild(row);
    }
    else if (f.type === "size") {
      const row = document.createElement("span"); row.className = "gf-inline";
      const w = document.createElement("input"); w.type = "number"; w.min = 1; w.placeholder = "w";
      const h = document.createElement("input"); h.type = "number"; h.min = 1; h.placeholder = "h";
      w.value = val?.w ?? ""; h.value = val?.h ?? "";
      const emit = () => set(w.value === "" || h.value === "" ? null
        : { w: parseInt(w.value, 10), h: parseInt(h.value, 10) });
      w.oninput = emit; h.oninput = emit;
      label.__apply = (v) => {
        w.value = v?.w ?? ""; h.value = v?.h ?? "";
        set(v?.w && v?.h ? { w: +v.w, h: +v.h } : null);
      };
      row.append(w, document.createTextNode("×"), h); label.appendChild(row);
    }
    else if (f.type === "range") {
      const el = document.createElement("input");
      el.value = fmtRange(val); el.placeholder = "7 or 3..10";
      el.oninput = () => set(parseRange(el.value));
      label.appendChild(el);
    }
    else if (f.type === "vocab") {
      const sel = document.createElement("select");
      const vname = f.vocab || f.key;
      const values = await getVocab(vname);
      sel.append(new Option("—", ""));
      for (const v of values) {
        const o = new Option(v, v);
        const nt = noteOf(vname, v);
        if (nt) o.title = nt;   // PLAN §29: registered note on the option
        sel.append(o);
      }
      if (val && !values.includes(val)) { sel.append(new Option(val, val)); }
      sel.value = val || "";
      sel.append(new Option("── custom ──", "__custom"));
      label.__apply = (v) => { sel.value = v || ""; set(v || null); };
      sel.onchange = async () => {
        if (sel.value !== "__custom") return set(sel.value);
        const name = vname;
        const nv = prompt(`New value for ${name}:`);
        if (!nv || !nv.trim()) { sel.value = val || ""; return; }
        const value = nv.trim();
        const err = await api("/api/vocab", { method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ vocab: name, value }) })
          .then(() => null).catch(e => e);
        if (err && err.status !== 409) {   // refused (e.g. 1-64 chars):
          alert(err.message);               // keep the old selection
          sel.value = val || "";
          return;
        }
        // adopted only when the mint succeeded or the value was
        // already registered (409)
        invalidateVocab(name);
        const fresh = await getVocab(name);
        sel.replaceChildren(new Option("—", ""));
        for (const v of fresh) {
          const o = new Option(v, v);
          const nt = noteOf(name, v);
          if (nt) o.title = nt;
          sel.append(o);
        }
        if (!fresh.includes(value)) sel.append(new Option(value, value));
        sel.append(new Option("── custom ──", "__custom"));
        sel.value = value; set(value);
      };
      label.appendChild(sel);
    }
    else if (f.type === "tags") {
      // picker model: dropdown of existing tags, chips for the selection,
      // "+ new tag" registers a new key in the vocab and selects it
      const namespace = f.vocab || "tags";
      const state = Array.isArray(val) ? [...val] : [];
      const wrap = document.createElement("span");
      wrap.className = "gf-inline wrap";
      const sel = document.createElement("select");
      const addNew = document.createElement("button");
      addNew.className = "ghost"; addNew.textContent = "+ new tag";
      const emit = () => set([...new Set(state)]);
      function renderChips() {
        wrap.querySelectorAll(".tag-chip").forEach(c => c.remove());
        for (const tag of state) {
          const chip = document.createElement("span");
          chip.className = "chip tag-chip";
          chip.textContent = tag;
          const x = document.createElement("button");
          x.className = "ghost tag-x"; x.textContent = "×"; x.title = "remove tag";
          x.onclick = () => { state.splice(state.indexOf(tag), 1); renderChips(); emit(); fillSel(); };
          chip.appendChild(x); wrap.insertBefore(chip, sel);
        }
      }
      async function fillSel() {
        const names = await getVocab(namespace);
        sel.replaceChildren(new Option("+ pick tag", ""));
        for (const n of names) {
          if (state.includes(n)) continue;
          const o = new Option(n, n);
          const nt = noteOf(namespace, n);
          if (nt) o.title = nt;   // PLAN §29
          sel.append(o);
        }
        sel.value = "";
      }
      sel.onchange = () => {
        if (!sel.value) return;
        state.push(sel.value); renderChips(); emit(); fillSel();
      };
      addNew.onclick = async () => {
        const nv = prompt("New tag (registers in " + namespace + "):");
        if (!nv || !nv.trim()) return;
        const tag = nv.trim();
        await api("/api/vocab", { method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ vocab: namespace, value: tag }) }).catch(() => {});
        invalidateVocab(namespace);
        if (!state.includes(tag)) { state.push(tag); renderChips(); emit(); }
        await fillSel();
      };
      wrap.append(sel, addNew);
      renderChips(); fillSel();
      label.appendChild(wrap);
    }
    else if (f.type === "file_ref") {
      label.appendChild(frefControl(val, (v) => set(v), ctx));
    }
    else if (f.type === "obj_ref") {
      label.appendChild(await objControl(val, (v) => set(v)));
    }
    else if (f.type === "group") {
      // group rendering: compact segment rows (predecessor-tool mobile
      // editor pattern: full-width one-line segments).
      // "Flow" groups (kind vocab + nested children group) get per-kind add
      // buttons, inline leaf chips with arrows, and full-width text blocks.
      const fields = f.fields || [];
      const kindF = fields.find(x => x.key === "kind" && x.type === "vocab");
      const childF = fields.find(x => x.type === "group");
      const isFlow = !!kindF && !!childF;
      const vocabName = (kindF && kindF.vocab) || "event_segment_kind";
      // migration 015 renamed the kind "consequence" to "effect" (PLAN §19)
      const chipKinds = ["effect", "requirement"];
      label.classList.add("gf-wide");
      const box = document.createElement("div");
      box.className = isFlow ? "gf-flow" : "gf-group";
      const items = Array.isArray(val) ? val.map(o => ({ ...o })) : [];
      const emit = () => set(items.map(o => (o === null ? o : JSON.parse(JSON.stringify(o)))));
      label.appendChild(box);

      function numberInput(ph, w) {
        const inp = document.createElement("input");
        inp.type = "number"; inp.placeholder = ph;
        inp.className = "gf-seg-num"; if (w) inp.style.width = w + "px";
        return inp;
      }
      function textInput(ph) {
        const inp = document.createElement("input");
        inp.type = "text"; inp.placeholder = ph;
        return inp;
      }

      function kindControl(it, onChange) {
        return (async () => {
          const sel = document.createElement("select");
          sel.className = "gf-seg-kind";
          const vals = await getVocab(vocabName);
          for (const v of vals) sel.append(new Option(v, v));
          if (it.kind && !vals.includes(it.kind)) sel.append(new Option(it.kind, it.kind));
          if (!it.kind) it.kind = vals[0] || "text";
          sel.value = it.kind;
          sel.append(new Option("── custom ──", "__custom"));
          sel.onchange = async () => {
            if (sel.value !== "__custom") { it.kind = sel.value; onChange(); return; }
            const nv = prompt("New segment kind (registers in " + vocabName + "):");
            if (!nv || !nv.trim()) { sel.value = it.kind; return; }
            const value = nv.trim();
            const err = await api("/api/vocab", { method: "POST",
              headers: { "content-type": "application/json" },
              body: JSON.stringify({ vocab: vocabName, value }) })
              .then(() => null).catch(e => e);
            if (err && err.status !== 409) {   // refused (e.g. 1-64 chars):
              alert(err.message);               // keep the old selection
              sel.value = it.kind;
              return;
            }
            // adopted only when the mint succeeded or the value was
            // already registered (409); onChange() emits + refreshes, so
            // every row's kind list and the add bars show the new kind
            invalidateVocab(vocabName);
            it.kind = value;
            onChange();
          };
          return sel;
        })();
      }

      /** varControl(it, vocabName, emit, refresh) -> Promise<select>: the
       *  param slot as a game-var registry dropdown (PLAN §24). Values are
       *  server-owned: renaming or adding one mints through /api/vocab and
       *  the caller refresh()es so sibling rows' lists update. Minting a
       *  variable opens the typed dialog (PLAN §25), and switching to a
       *  variable of a different type refreshes the row too so the amount
       *  widget re-renders; same-type switches stay cheap. Option labels
       *  carry the registry type in parentheses - "gold (numeric)" - to
       *  guide selection; untyped namespaces and unregistered fallback
       *  values stay plain. */
      function varControl(it, vocabName, emit, refresh, ctx) {
        return (async () => {
          const sel = document.createElement("select");
          const vals = [...new Set([...await getVocab(vocabName),
                                   ...(ctx?.vocabExtras?.[vocabName] || [])])];
          sel.append(new Option("—", ""));
          for (const v of vals) {
            const kl = kindLabel(vocabName, v);
            const o = new Option(kl ? v + " (" + kl + ")" : v, v);
            const nt = noteOf(vocabName, v);
            if (nt) o.title = nt;   // PLAN §29: registered note on the option
            sel.append(o);
          }
          if (it.param && !vals.includes(it.param)) sel.append(new Option(it.param, it.param));
          sel.value = it.param || "";
          sel.append(new Option("── custom ──", "__custom"));
          sel.onchange = async () => {
            if (sel.value !== "__custom") {
              const wasKind = kindOf(vocabName, it.param);
              it.param = sel.value;
              emit();
              if (kindOf(vocabName, sel.value) !== wasKind) refresh();
              return;
            }
            mintVarDialog(vocabName, async (value, kind) => {
              const err = await api("/api/vocab", { method: "POST",
                headers: { "content-type": "application/json" },
                body: JSON.stringify({ vocab: vocabName, value, kind }) })
                .then(() => null).catch(e => e);
              if (err && err.status !== 409) {   // refused (e.g. 1-64 chars):
                alert(err.message);               // keep the old selection
                sel.value = it.param || "";
                return;
              }
              // adopted only when the mint succeeded or the value was
              // already registered (409); refresh() re-renders every row's
              // lists and re-types the amount widgets (PLAN §25)
              invalidateVocab(vocabName);
              it.param = value;
              emit();
              refresh();
            }, () => { sel.value = it.param || ""; });
          };
          return sel;
        })();
      }

      /** amtControl(it, getKind, emit, refresh, w) -> element: the amount
       *  widget for the CURRENT param's registry type (PLAN §25): int keeps
       *  the legacy number input (placeholder "amt", class gf-seg-num),
       *  string is a text input ("value"), bool a —/true/false select
       *  storing real booleans. All three carry class gf-seg-amt. A legacy
       *  payload value that mismatches the type still shows as
       *  String(value) untouched - the server's 422 var_type surfaces on
       *  save; nothing is silently converted or dropped. refresh is passed
       *  for signature symmetry: kind changes arrive through varControl. */
      function amtControl(it, getKind, emit, refresh, w) {
        const kind = getKind() || "int";
        const has = it.amount !== null && it.amount !== undefined && it.amount !== "";
        const shown = has ? String(it.amount) : "";
        const sized = (e) => { if (w) e.style.width = w + "px"; return e; };
        if (kind === "string") {
          const inp = sized(document.createElement("input"));
          inp.type = "text"; inp.placeholder = "value";
          inp.className = "gf-seg-amt";
          inp.value = shown;
          inp.oninput = () => { it.amount = inp.value === "" ? null : inp.value; emit(); };
          return inp;
        }
        if (kind === "bool") {
          const sel = sized(document.createElement("select"));
          sel.className = "gf-seg-amt";
          sel.append(new Option("—", ""));
          sel.append(new Option("true", "true"));
          sel.append(new Option("false", "false"));
          if (it.amount === true || it.amount === false) sel.value = String(it.amount);
          else if (has) {          // legacy non-boolean: shown, kept as-is
            sel.append(new Option(shown, "__legacy"));
            sel.value = "__legacy";
            sel.title = `stored value: ${shown} (not a boolean)`;
          }
          sel.onchange = () => {
            it.amount = sel.value === "" ? null
              : sel.value === "__legacy" ? it.amount : sel.value === "true";
            emit();
          };
          return sel;
        }
        const inp = sized(document.createElement("input"));   // int (default)
        inp.type = "number"; inp.placeholder = "amt";
        inp.className = "gf-seg-num gf-seg-amt";
        inp.value = shown;
        if (has && inp.value !== shown)   // number input rejected it: legacy
          inp.title = `stored value: ${shown} (not a number)`;
        inp.oninput = () => { it.amount = inp.value === "" ? null : parseInt(inp.value, 10); emit(); };
        return inp;
      }

      async function addBar(list, depth, fieldsNow) {
        const bar = document.createElement("div");
        bar.className = "gf-seg-adds";
        const hasKids = fieldsNow.some(x => x.type === "group");
        const vals = await getVocab(vocabName);
        for (const v of vals) {
          const b = document.createElement("button");
          b.className = "ghost qa seg-add";
          b.textContent = "+ " + v;
          b.dataset.kind = v;
          b.onclick = () => {
            const fresh = { kind: v };
            if (v === "outcome") fresh.weight = 100;
            if (v !== "text" && hasKids && !chipKinds.includes(v)) fresh.children = [];
            list.push(fresh);
            emit();          // structural edits persist immediately
            refresh();
          };
          bar.appendChild(b);
        }
        return bar;
      }

      async function chipRow(it, list, idx, fieldsNow, ctx) {
        const row = document.createElement("div");
        row.className = "gf-segchip";
        const pre = document.createElement("span");
        pre.className = "gf-segchip-pre dim";
        pre.textContent = it.kind === "requirement" ? "if" : "→";
        // the box edits a game variable; the if/→ prefix carries the reading
        const pVocab = fieldsNow?.find(x => x.key === "param")?.vocab || "game_var";
        const p = await varControl(it, pVocab, emit, refresh, ctx);
        p.className = "gf-seg-var";
        const a = amtControl(it, () => kindOf(pVocab, it.param), emit, refresh, 54);
        const x = document.createElement("button");
        x.className = "ghost danger tag-x"; x.textContent = "✕";
        x.onclick = () => { list.splice(idx, 1); emit(); refresh(); };
        row.append(pre, p, a, x);
        if (it.image && it.image.file_id) {   // image chip marker (PLAN §22)
          const im = document.createElement("span");
          im.className = "gf-segchip-img dim"; im.textContent = "· img";
          im.title = "has a targeted image";
          fileLabel(it.image.file_id)
            .then(l => { im.textContent = "· " + (l.split("· ").pop() || "img"); });
          row.insertBefore(im, x);
        }
        if (fieldsNow && fieldsNow.some(y => y.key === "target" && y.type === "obj_ref"))
          row.insertBefore(await objControl(it.target || null,
            (v) => { it.target = v; emit(); }, "gf-seg-obj"), x);
        return row;
      }

      async function blockRow(it, list, idx, depth, siblings, fieldsNow, ctx) {
        const childFNow = fieldsNow.find(x => x.type === "group");
        const row = document.createElement("div");
        row.className = "gf-segrow" + (depth > 0 ? " gf-sub" : "");
        const line = document.createElement("div");
        line.className = "gf-seg-line";
        line.appendChild(await kindControl(it, () => { emit(); refresh(); }));
        let txt;
        if (it.kind === "text") {
          txt = document.createElement("textarea");
          txt.rows = 2; txt.placeholder = "event text…";
          txt.oninput = () => { it.text = txt.value; emit(); };
        } else {
          txt = textInput("text");
          txt.oninput = () => { it.text = txt.value; emit(); };
        }
        txt.value = it.text || "";
        txt.className = (txt.className + " gf-seg-text").trim();
        line.appendChild(txt);
        // per-segment image targeting (PLAN §22): only for schemas that
        // declare an image file_ref subfield (the Event builtin does)
        if (fieldsNow.some(x => x.key === "image" && x.type === "file_ref"))
          line.appendChild(frefControl(it.image || null,
            (v) => { it.image = v; emit(); }, ctx, "gf-seg-img"));
        // object targeting (PLAN §30): rows of schemas that declare a
        // target obj_ref subfield (the Event builtin does since 022) get
        // the cascading tab/subtab/asset picker, on EVERY kind
        if (fieldsNow.some(x => x.key === "target" && x.type === "obj_ref"))
          line.appendChild(await objControl(it.target || null,
            (v) => { it.target = v; emit(); }, "gf-seg-obj"));
        if (!["text", "choice", "outcome"].includes(it.kind)) {
          // param/amt edit a game variable: gate/effect rows (and custom
          // kinds) only. choice/outcome are text+structure (PLAN §19).
          const pVocab = fieldsNow.find(x => x.key === "param")?.vocab || "game_var";
          const p = await varControl(it, pVocab, emit, refresh, ctx);
          p.className = "gf-seg-param";
          line.appendChild(p);
          line.appendChild(amtControl(it, () => kindOf(pVocab, it.param), emit, refresh, 56));
        }
        const total = siblings.reduce((s, o) => s + (parseInt(o.weight, 10) || 0), 0);
        if (it.kind === "outcome") {
          const w = numberInput("wt", 48);
          w.value = it.weight ?? "";
          w.oninput = () => { it.weight = w.value === "" ? null : parseInt(w.value, 10); emit(); };
          line.appendChild(w);
        }
        if (it.kind === "outcome" && total > 0) {
          const pct = document.createElement("span");
          pct.className = "gf-seg-pct dim";
          pct.title = "share of the roll among sibling outcomes";
          pct.textContent = Math.round((parseInt(it.weight, 10) || 0) / total * 100) + "% chance";
          line.appendChild(pct);
        }
        const x = document.createElement("button");
        x.className = "ghost danger seg-del"; x.textContent = "✕"; x.title = "remove segment";
        x.onclick = () => { list.splice(idx, 1); emit(); refresh(); };
        line.appendChild(x);
        row.appendChild(line);
        if (it.kind !== "text" && childFNow) {
          it.children = Array.isArray(it.children) ? it.children : [];
          const kids = document.createElement("div");
          kids.className = "gf-seg-kids";
          await renderList(it.children, kids, depth + 1, childFNow.fields || [], ctx);
          const chips = kids.querySelectorAll(":scope > .gf-segchip").length;
          if (chips && chips === kids.children.length - 1) kids.classList.add("gf-seg-chain");
          row.appendChild(kids);
        }
        return row;
      }
      function refreshPcts() { /* pcts recompute on structural refresh; typing stays cheap */ }

      async function renderList(list, container, depth, fieldsNow, ctx) {
        for (let i = 0; i < list.length; i++) {
          const it = list[i];
          if (depth > 0 && chipKinds.includes(it.kind)
              && !(it.children && it.children.length)) {
            container.appendChild(await chipRow(it, list, i, fieldsNow, ctx));
          } else {
            container.appendChild(await blockRow(it, list, i, depth, list, fieldsNow, ctx));
          }
        }
        container.appendChild(await addBar(list, depth, fieldsNow));
      }

      /* refresh() awaits vocab fetches; overlapping triggers (a mint
       * refresh racing a quick-add refresh) must not interleave two
       * renders into the box: the newest call wins, stale ones bail. */
      let refreshSeq = 0;
      async function refresh() {
        const seq = ++refreshSeq;
        box.replaceChildren();
        if (isFlow) {
          const root = document.createElement("div");
          root.className = "gf-seg-kids gf-root";
          await renderList(items, root, 0, fields, ctx);
          if (seq !== refreshSeq) return;   // a newer refresh owns the box
          box.appendChild(root);
        } else {
          await refreshGeneric(seq);
        }
      }

      // ---- generic (non-flow) groups: one compact line per item ----
      async function refreshGeneric(seq) {
        box.replaceChildren();
        for (let i = 0; i < items.length; i++) {
          const it = items[i];
          const row = document.createElement("div");
          row.className = "gf-group-item gf-compact";
          for (const sf of fields) {
            const sub = (v) => { it[sf.key] = v; emit(); };
            row.appendChild(await fieldRow(sf, it[sf.key], sub, ctx));
            if (seq !== refreshSeq) return;
          }
          const x = document.createElement("button");
          x.className = "ghost danger tag-x"; x.textContent = "✕"; x.title = "remove entry";
          x.onclick = () => { items.splice(i, 1); refresh(); };
          row.appendChild(x);
          box.appendChild(row);
        }
        if (seq !== refreshSeq) return;
        const addBtn = document.createElement("button");
        addBtn.className = "ghost"; addBtn.textContent = "+ " + (f.item_label || "entry");
        addBtn.onclick = () => {
          const fresh = {};
          for (const sf of fields) if (sf.default !== undefined) fresh[sf.key] = sf.default;
          items.push(fresh); refresh();
        };
        box.appendChild(addBtn);
      }

      await refresh();
    }
    else label.appendChild(textish(false));
    return label;
  }

  /** buildForm(schema, payload, onPatch(payloadDelta), ctx) -> container */
  async function buildForm(schema, payload, onPatch, ctx) {
    const grid = document.createElement("div");
    grid.className = "gf-grid";
    const local = { ...payload };
    for (const f of schema || []) {
      const set = (v) => {
        if (f.type === "tags" && v === null) return; // tags set via slices
        local[f.key] = v;
        onPatch({ ...local });
      };
      const row = await fieldRow(f, payload?.[f.key], set, ctx);
      grid.appendChild(row);
    }
    return grid;
  }

  /** fieldDesigner for the type editor / template dialog; recurses for groups */
  function fieldDesigner(initial = [], depth = 0) {
    const MAX_DEPTH = 4;
    const wrap = document.createElement("div");
    wrap.className = "fd-wrap" + (depth ? " fd-nested" : "");
    const TYPES = ["text", "long", "int", "num", "scalar", "bool", "color",
                   "size", "range", "file_ref", "obj_ref", "vocab", "tags"];
    if (depth < MAX_DEPTH) TYPES.push("group");
    const rowsEl = document.createElement("div");
    wrap.appendChild(rowsEl);
    if (depth === 0) {
      refreshNamespaceList();   // §29: combo suggestions for the vocab inputs
      const headCols = ["key (export field)", "label (shown)", "type", "required",
                        "min", "max", "default", "vocab", ""];
      const head = document.createElement("div");
      head.className = "fd-row fd-head";
      for (const c of headCols) {
        const s = document.createElement("span");
        s.textContent = c; head.appendChild(s);
      }
      wrap.insertBefore(head, rowsEl);
    }

    function addRow(f = {}) {
      const r = document.createElement("div"); r.className = "fd-row";
      const main = document.createElement("div");
      main.className = "fd-main";
      r.appendChild(main);
      const mk = (tag, ph, v, opts) => {
        const e = document.createElement(tag);
        if (ph) { e.placeholder = ph; e.title = ph; }
        if (v !== undefined) e.value = v;
        (opts || []).forEach(o => e.append(new Option(o, o)));
        main.appendChild(e); return e;
      };
      const key = mk("input", "key", f.key || "");
      const label = mk("input", "Label", f.label || "");
      const type = mk("select", "", f.type || "text", ["", ...TYPES]);
      type.value = f.type || "text";
      const req = mk("select", "", f.required ? "required" : "", ["", "required"]);
      const mmn = mk("input", "min", f.min ?? ""); mmn.type = "number";
      const mmx = mk("input", "max", f.max ?? ""); mmx.type = "number";
      const dflt = mk("input", "default", dispDefault(f));
      const vocab = mk("input", "vocab", f.vocab || "");
      // §29: combo over the registered namespaces (typing a new name is
      // still valid - the namespace materialises with its first value)
      vocab.setAttribute("list", NS_DATALIST);
      vocab.title = "namespace: pick an existing one, or type a new name";
      const del = document.createElement("button");
      del.className = "ghost"; del.textContent = "✕";
      del.onclick = () => r.remove();
      main.appendChild(del);
      // nested field list for groups
      const subWrap = document.createElement("div");
      subWrap.className = "fd-sub";
      r.appendChild(subWrap);
      let sub = null;
      function syncGroup() {
        const isGroup = type.value === "group";
        subWrap.style.display = isGroup ? "block" : "none";
        r.classList.toggle("is-group", isGroup);
        if (isGroup && !sub) {
          sub = fieldDesigner(f.fields || [], depth + 1);
          subWrap.appendChild(el_head());
          subWrap.appendChild(sub.el);
        }
      }
      function el_head() {
        const s = document.createElement("div");
        s.className = "dim fd-sub-label";
        s.textContent = "group fields:";
        return s;
      }
      type.onchange = syncGroup;
      syncGroup();
      r._sub = () => sub;
      rowsEl.appendChild(r);
    }
    (initial || []).forEach(addRow);
    const add = document.createElement("button");
    add.className = "ghost"; add.textContent = depth ? "+ subfield" : "+ field";
    add.onclick = () => addRow();
    wrap.appendChild(add);

    return { el: wrap,
      /** replace the whole field list (deep copy: presets stay reusable) */
      set(fields) {
        [...rowsEl.children].forEach(c => c.remove());
        for (const f of fields || []) addRow(JSON.parse(JSON.stringify(f)));
      },
      getSchema() {
      const out = [];
      for (const r of [...rowsEl.children]) {
        const [key, label, type, req, min, max, dflt, vocab] =
          [...r.querySelectorAll(".fd-main input,.fd-main select")];
        if (!key.value.trim()) continue;
        const f = { key: key.value.trim(), type: type.value || "text" };
        if (label.value.trim()) f.label = label.value.trim();
        if (req.value === "required") f.required = true;
        if (min.value !== "") f.min = parseFloat(min.value);
        if (max.value !== "") f.max = parseFloat(max.value);
        if (dflt.value !== "") f.default = coerceDefault(f.type, dflt.value);
        if (vocab.value.trim()) f.vocab = vocab.value.trim();
        if (f.type === "group") f.fields = r._sub ? r._sub().getSchema() : [];
        out.push(f);
      }
      return out;
    } };
  }

  /** defaultsOf(schema) -> {key: default} for live-preview payload merges */
  function defaultsOf(schema) {
    const out = {};
    for (const f of schema || []) if ("default" in f) out[f.key] = f.default;
    return out;
  }

  /** setField(formEl, key, value): write a value into a built form through
   *  its normal set() path (draft updates + debounced save fire). false
   *  when the field is absent or its widget type has no programmatic set. */
  function setField(formEl, key, value) {
    const row = formEl.querySelector(`[data-fkey="${CSS.escape(key)}"]`);
    if (row?.__apply) { row.__apply(value); return true; }
    return false;
  }

  return { getVocab, getVarKind, invalidateVocab, fieldRow, buildForm, fieldDesigner,
           hex2rgba, rgba2hex, parseRange, fmtRange, defaultsOf, setField,
           frefControl, fileLabel };
})();

"use strict";
/* Retention editor shared by Settings (the global policy) and the asset
 * drawer (a per-asset override), PLAN §68. The policy shape and its
 * semantics live in app/gam/retention.py; this file only edits the JSON. */
window.GAMRetention = (() => {
  const TYPES = [["final", "game art"], ["source", "source"]];

  function ruleRow(r = {}) {
    const kind = r.kind === "age" ? "age" : "count";
    const n = kind === "age" ? (r.days ?? "") : (r.keep ?? "");
    const types = new Set(r.types || []);
    const row = el(`<div class="ret-row">
      <select class="rr-kind">
        <option value="count">keep newest</option>
        <option value="age">keep younger than</option>
      </select>
      <input class="rr-num" type="number" min="1" step="1" value="${n}">
      <span class="rr-unit dim">versions</span>
      <span class="spacer"></span>
      ${TYPES.map(([v, l]) => `<label class="dim"><input type="checkbox" class="rr-type" value="${v}"> ${l}</label>`).join("")}
      <button class="ghost rr-del" type="button" title="remove this rule">✕</button>
    </div>`);
    $(".rr-kind", row).value = kind;
    $all(".rr-type", row).forEach(c => { c.checked = types.has(c.value); });
    const sync = () => {
      $(".rr-unit", row).textContent =
        $(".rr-kind", row).value === "age" ? "days" : "versions";
    };
    $(".rr-kind", row).onchange = sync;
    sync();
    $(".rr-del", row).onclick = () => row.remove();
    return row;
  }

  function fill(host, cfg) {
    const c = cfg || {};
    const box = $(".ret-enabled", host);
    if (box) box.checked = c.enabled !== false;
    const logic = $(".ret-logic", host);
    if (logic) logic.value = c.logic === "all" ? "all" : "any";
    const cap = $(".ret-cap", host);
    if (cap) cap.value = c.max_mb || 0;
    const rules = $(".ret-rules", host);
    rules.innerHTML = "";
    (c.rules || []).forEach(r => rules.appendChild(ruleRow(r)));
  }

  function read(host) {
    const rules = [];
    $all(".ret-row", host).forEach(row => {
      const kind = $(".rr-kind", row).value;
      const n = parseInt($(".rr-num", row).value, 10);
      if (!Number.isFinite(n) || n < 1) return;
      const types = $all(".rr-type", row).filter(c => c.checked).map(c => c.value);
      rules.push({ kind, [kind === "age" ? "days" : "keep"]: n,
                   types: types.length === TYPES.length ? [] : types });
    });
    return {
      enabled: $(".ret-enabled", host) ? $(".ret-enabled", host).checked : true,
      logic: $(".ret-logic", host) ? $(".ret-logic", host).value : "any",
      rules,
      max_mb: Math.max(0, parseInt($(".ret-cap", host)?.value || "0", 10) || 0),
    };
  }

  function editor(cfg) {
    const host = el(`<div class="ret-editor">
      <label class="ret-on"><input type="checkbox" class="ret-enabled"> apply retention</label>
      <div class="ret-rules"></div>
      <div class="row">
        <button class="ghost ret-add" type="button">+ keep rule</button>
        <span class="spacer"></span>
        <label class="dim">combine
          <select class="ret-logic">
            <option value="any">keep if ANY rule keeps it</option>
            <option value="all">keep only if ALL rules keep it</option>
          </select></label>
      </div>
      <p class="dim ret-help">A rule protects what it governs: "keep newest 5"
        always protects the 5 latest versions; "keep younger than 30 days"
        protects everything saved in the last 30 days. ANY gives the classic
        "at least 5, and everything younger than 30 days". A version no rule
        governs is kept.</p>
      <div class="row"><label class="dim">storage cap per asset
        <input class="ret-cap" type="number" min="0" step="1"> MB</label>
        <span class="dim">(0 = off) counts game art, original, source and
        versions - reference art excluded. Oldest versions are purged first,
        never the newest.</span></div>
    </div>`);
    $(".ret-add", host).onclick = () =>
      $(".ret-rules", host).appendChild(ruleRow());
    fill(host, cfg);
    return host;
  }

  /* Per-asset override dialog, opened from the game art section header. */
  async function openAssetDialog(a) {
    let cur;
    try {
      cur = await jget(`/api/assets/${a.id}/retention`);
    } catch (e) { return alert(e.message); }
    const editorNode = editor(cur.override || cur.effective);
    modal(`<div>
      <h3>Version retention - ${esc(a.name)}</h3>
      <label class="dim"><input type="checkbox" id="ret-inherit"> use the global policy</label>
      <div id="ret-body"></div>
      <div class="row"><button id="ret-save" data-perm="files.write">Save</button>
        <button class="ghost" id="ret-cancel">Cancel</button>
        <span id="ret-status" class="dim"></span></div>
      <p class="error" id="ret-err"></p></div>`, m => {
      $("#ret-body", m).appendChild(editorNode);
      const inh = $("#ret-inherit", m);
      inh.checked = !cur.override;
      const sync = () => editorNode.classList.toggle("hidden", inh.checked);
      inh.onchange = sync;
      sync();
      $("#ret-cancel", m).onclick = closeModal;
      $("#ret-save", m).onclick = async () => {
        const err = $("#ret-err", m), st = $("#ret-status", m);
        err.textContent = "";
        st.textContent = "saving...";
        try {
          const payload = inh.checked ? null : GAMRetention.read(editorNode);
          const r = await jget(`/api/assets/${a.id}/retention`, "PUT",
                               { retention: payload });
          st.textContent = (r.purged && r.purged.length)
            ? `saved - purged ${r.purged.join(", ")}` : "saved";
          refresh(a);
          setTimeout(closeModal, 700);
        } catch (e) {
          const fe = e.fieldErrors?.();
          err.textContent = fe ? fe.map(x => x.message).join("; ") : e.message;
          st.textContent = "";
        }
      };
    });
  }

  return { editor, fill, read, openAssetDialog };
})();

"use strict";
/* GAMVocab: the Values screen (PLAN §24). One card per vocab namespace
 * from GET /api/vocab, which carries usage counts, what declares the
 * namespace, the namespace description and per-value notes (PLAN §29).
 * Rename cascades server-side (payloads + manifests), so after any edit
 * we invalidate the forms.js vocab cache, re-render, and refresh the
 * asset rows so server-decided rule flags reappear immediately. */
window.SCREENS = window.SCREENS || {};
window.GAMVocab = (() => {
  let lastMsg = null;   // survives the post-edit re-render, shown once

  function reload() {
    const host = $("#screen-values");
    if (host) renderScreen(host);
  }

  /** After a vocab mutation: drop cached dropdown values + refresh rows.
   *  loadTabs already cascades to loadAssets; awaited so a failing refresh
   *  cannot surface as an unhandled rejection in the page console. */
  async function afterEdit(vocab) {
    window.GAMForms.invalidateVocab(vocab);
    try { await loadTabs(); } catch (e) { /* best-effort row refresh */ }
  }

  const statusOf = row => $(".vc-status", row.closest(".vocab-card"));

  /** An "edit a piece of text" slot shared by the card description and the
   *  value note (PLAN §29): visible dim text + hidden input + one button
   *  that toggles edit/save. save() returns the trimmed value to persist;
   *  the caller decides between in-place update and reload(). Text stays
   *  a real span (not only an input value) so row pickers and the e2e can
   *  read it - same lesson as the value rename slot. */
  function textSlot(host, cls, initial, maxlen, save) {
    const txt = document.createElement("span");
    txt.className = "dim vc-" + cls;
    const inp = document.createElement("input");
    inp.className = "vc-" + cls + "-input";
    inp.maxLength = maxlen;
    inp.hidden = true;
    const btn = document.createElement("button");
    btn.className = "ghost vc-" + cls + "-btn";
    btn.textContent = "✎";
    btn.title = cls === "desc" ? "edit what this table is for"
                               : "edit what this value means";
    txt.textContent = initial || "";
    if (!initial) txt.hidden = true;
    let editing = false;
    btn.onclick = async () => {
      if (!editing) {
        inp.value = txt.textContent;
        txt.hidden = true; inp.hidden = false; inp.focus();
        btn.textContent = "save";
        editing = true;
        return;
      }
      const val = inp.value.trim();
      try {
        await save(val);
        txt.textContent = val;
        txt.hidden = !val;
        btn.textContent = "✎";
        editing = false;
        inp.hidden = true;
      } catch (err) {
        flash(statusOf(host), err.message, true);   // stay in edit mode
      }
    };
    inp.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); btn.onclick(); }
                           if (e.key === "Escape") { inp.hidden = true; txt.hidden = !txt.textContent; btn.textContent = "✎"; editing = false; } };
    host.append(txt, inp, btn);
    if (!can("vocab.write")) {   // §33: annotations are vocab writes
      btn.hidden = true;
      inp.hidden = true;
      txt.hidden = !txt.textContent;
    }
  }

  /** valueRow: one registered value. The game_var namespace is typed
   *  (PLAN §25): its rows carry a .vc-kind select; while the value is in
   *  use the type is locked (the server's PUT guard is the count here).
   *  Every row can carry a note - "what this value means" (PLAN §29) -
   *  saved in place without re-rendering the screen. */
  function valueRow(v, vocab) {
    const isVar = vocab === "game_var";
    // The value shows as real text; the editable input stays hidden until
    // rename is clicked. (Text is what row pickers read - a type=text
    // input's value is invisible to text matching, which broke the e2e.)
    const row = el(`<div class="vc-row">
      <span class="vc-text">${esc(v.value)}</span>
      <input class="vc-value" value="${escAttr(v.value)}" maxlength="64" hidden>
      ${isVar ? `<select class="vc-kind" title="value type">
        <option value="int">numeric</option>
        <option value="string">string</option>
        <option value="bool">boolean</option></select>` : ""}
      <span class="vc-uses dim">${v.occurrences > 0
        ? v.occurrences + " occurrence(s)" : "unused"}</span>
      ${v.is_builtin ? `<span class="vc-builtin dim">built-in</span>` : ""}
      <span class="vc-slot"></span>
      <button class="ghost vc-rename" data-perm="vocab.write">rename</button>
      <button class="ghost danger vc-del" data-perm="vocab.delete">✕</button></div>`);
    const inp = $(".vc-value", row), txt = $(".vc-text", row),
      btn = $(".vc-rename", row), del = $(".vc-del", row);
    const asText = () => { txt.hidden = false; inp.hidden = true; };
    const asInput = () => { txt.hidden = true; inp.hidden = false; };
    if (v.is_builtin) { del.disabled = true; del.title = "built-in"; }
    else if (v.occurrences > 0) { del.disabled = true; del.title = `in use by ${v.occurrences} occurrence(s)`; }
    const ks = isVar ? $(".vc-kind", row) : null;
    if (ks) {
      ks.value = v.kind || "int";
      if (v.occurrences > 0) {
        ks.disabled = true;
        ks.title = "in use - clear usages to change type";
      } else {
        ks.onchange = async () => {
          try {
            await jget(`/api/vocab/${v.id}/type`, "PUT", { kind: ks.value });
            lastMsg = [`'${v.value}' is now ${ks.value}`, false];
            await afterEdit(vocab); reload();
          } catch (err) {   // 409: usage appeared under us - revert + show count
            ks.value = v.kind || "int";
            flash(statusOf(row), err.message, true);
          }
        };
      }
    }
    btn.onclick = async () => {
      if (btn.textContent === "rename") {   // enter edit mode
        btn.textContent = "save"; asInput(); inp.focus();
        return;
      }
      const nv = inp.value.trim();
      if (!nv || nv === v.value) { btn.textContent = "rename"; inp.value = v.value; asText(); return; }
      try {
        const r = await jget(`/api/vocab/${v.id}`, "PUT", { value: nv });
        lastMsg = [`renamed in ${r.instances} instance(s)`, false];
        await afterEdit(vocab); reload();
      } catch (err) {
        inp.value = v.value; btn.textContent = "rename"; asText();
        flash(statusOf(row), err.message, true);
      }
    };
    del.onclick = () => confirmDialog(
      `Delete '<b>${esc(v.value)}</b>' from ${esc(vocab)}?`,
      async () => {
        try {
          await jget(`/api/vocab/${v.id}`, "DELETE");
          lastMsg = [`deleted '${v.value}' from ${vocab}`, false];
          await afterEdit(vocab); reload();
        } catch (err) {
          flash(statusOf(row), err.message, true);   // no reload: message stays visible
        }
      });
    // §29 value note: saved in place (nothing else on screen depends on
    // it), then the dropdown caches drop so tooltips refresh on reopen.
    textSlot($(".vc-slot", row), "note", v.note, 200, async (val) => {
      await jget(`/api/vocab/${v.id}`, "PUT", { note: val });
      window.GAMForms.invalidateVocab(vocab);
    });
    return row;
  }

  function addRow(vocab) {
    const isVar = vocab === "game_var";   // typed mint (PLAN §25)
    const row = el(`<div class="row vc-addrow" data-perm="vocab.write">
      <input class="vc-add" placeholder="new value" maxlength="64">
      ${isVar ? `<select class="vc-kind" title="value type">
        <option value="int">numeric</option>
        <option value="string">string</option>
        <option value="bool">boolean</option></select>` : ""}
      <button class="ghost vc-add-btn">add</button>
      <span class="vc-err error"></span></div>`);
    const inp = $(".vc-add", row), errEl = $(".vc-err", row),
      ks = isVar ? $(".vc-kind", row) : null;
    async function submit() {
      const nv = inp.value.trim();
      if (!nv) return;
      try {
        const body = { vocab, value: nv };
        if (ks) body.kind = ks.value;
        await jget("/api/vocab", "POST", body);
        lastMsg = [`added '${nv}' to ${vocab}`, false];
        await afterEdit(vocab); reload();
      } catch (err) {
        errEl.textContent = err.status === 409 ? "already exists" : err.message;
      }
    }
    $(".vc-add-btn", row).onclick = submit;
    inp.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); submit(); } };
    return row;
  }

  function nsCard(d) {
    const card = el(`<div class="card vocab-card" data-vocab="${escAttr(d.vocab)}">
      <div class="vc-head"><span class="vc-name">${esc(d.vocab)}</span>
        <span class="vc-slot"></span>
        <span class="vc-decl dim"></span>
        <span class="spacer"></span><span class="vc-status dim"></span></div>
      <div class="vc-values"></div></div>`);
    const decl = d.declared_by.map(x => x.name).join(", ");
    $(".vc-decl", card).textContent = decl ? "declared by: " + decl : "unused";
    // §29 namespace description: reload after save, because an empty
    // custom namespace loses its card (the description row is what keeps
    // it listed) and a filled one gains a card nobody declared yet.
    textSlot($(".vc-slot", card), "desc", d.description, 200, async (val) => {
      await jget(`/api/vocab/description/${encodeURIComponent(d.vocab)}`,
                 "PUT", { description: val });
      lastMsg = [val ? `described ${d.vocab}` : `cleared ${d.vocab}'s description`, false];
      await reload();
    });
    const vals = $(".vc-values", card);
    for (const v of d.values) vals.appendChild(valueRow(v, d.vocab));
    vals.appendChild(addRow(d.vocab));
    return card;
  }

  function newNsCard() {
    const card = el(`<div class="card vocab-card vc-newns">
      <div class="vc-head"><span class="vc-name">+ new namespace</span>
        <span class="spacer"></span><span class="vc-status dim"></span></div>
      <div class="row"><input class="vs-new-name" placeholder="namespace name" maxlength="64">
        <input class="vs-new-value" placeholder="first value" maxlength="64">
        <input class="vs-new-desc" placeholder="what is this table for? (optional)" maxlength="200">
        <button class="ghost plus vs-new-btn">create</button></div>
      <p class="dim vs-why">A namespace is the option list a capability's
        vocab/tags field points at: pick this name in the capability
        designer and its dropdowns read the values you register here.
        Forms can also mint values inline, so nothing must be pre-created.</p></div>`);
    const name = $(".vs-new-name", card), value = $(".vs-new-value", card),
      desc = $(".vs-new-desc", card);
    async function submit() {
      const vocab = name.value.trim(), v = value.value.trim();
      if (!vocab || !v) {
        flash($(".vc-status", card), "namespace name and a first value are required", true);
        return;
      }
      try {
        await jget("/api/vocab", "POST",
          { vocab, value: v, description: desc.value.trim() });
        lastMsg = [`created ${vocab}`, false];
        await afterEdit(vocab); reload();
      } catch (err) {
        flash($(".vc-status", card), err.message, true);
      }
    }
    $(".vs-new-btn", card).onclick = submit;
    for (const i of [name, value, desc])
      i.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); submit(); } };
    return card;
  }

  async function renderScreen(container) {
    container.innerHTML = "";
    if (lastMsg) {
      container.appendChild(el(`<p class="${lastMsg[1] ? "error" : "dim"} vc-flash">${esc(lastMsg[0])}</p>`));
      lastMsg = null;
    }
    let data;
    // manageable view: the structural namespaces' built-in rows
    // (segment kinds, play directions, text formats) are app options, not
    // game data - the server omits them and their empty cards (PLAN §24)
    try { data = await api("/api/vocab?manageable=1"); }
    catch (err) { container.appendChild(el(`<div class="card"><p class="error">${esc(err.message)}</p></div>`)); return; }
    if (!data.length) {
      container.appendChild(el(`<div class="card"><h3>Values</h3>
        <p class="dim">No vocabulary namespaces registered yet. They appear
        when a capability type or template declares a vocab field, when you
        describe one below, or when you create one with its first value.
        A namespace is the option list that vocab/tags fields point at.</p></div>`));
    }
    for (const d of data) container.appendChild(nsCard(d));
    container.appendChild(newNsCard());
    permFilter(container);   // §33
  }

  window.SCREENS.values = { el: "#screen-values", render: renderScreen };
  return { renderScreen };
})();

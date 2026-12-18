"use strict";
/* GAMCodes: the Codes screen (PLAN §61). Key types own gifts, secret
 * secrets and the issuance ledger. The generator is server-side; the export
 * ships codes/<name>.json + godot/gam_codes.gd to the game.
 * Access is gated by codes.view (a read gate), actions by codes.write /
 * codes.generate / codes.delete, and raw key material by codes.secrets. */
window.SCREENS = window.SCREENS || {};
window.GAMCodes = (() => {
  let selectedId = null;
  let flashMsg = null;       // [text, isError], survives a re-render
  let lastGen = null;        // {keyTypeId, info, codes}: survives reloads

  /* chars mirrors gam/codes.py code_chars(): 10 (HMAC), 36 (toy ECC),
     0 = a free-form license file. */
  const SCHEMES = {
    symmetric: { label: "symmetric", chars: 10,
                 help: "The shared secret ships in the game, so this is a speed bump, not a wall." },
    toy_ecc: { label: "toy ECC", chars: 36,
               help: "Only the public point ships. Forging needs a discrete-log break. Obscurity grade by design." },
    rsa_file: { label: "RSA", chars: 0,
                help: "The private key never leaves GAM. Codes are JSON license files the game loads." },
  };
  function schemeText(id) {
    const s = SCHEMES[id];
    if (!s) return id;
    return s.chars ? `${s.label} - ${s.chars} characters` : `${s.label} - license file`;
  }

  function setFlash(text, isError = false) { flashMsg = [text, isError]; }
  function flashLine() {
    if (!flashMsg) return "";
    const [text, isError] = flashMsg;
    flashMsg = null;
    return `<p class="${isError ? "error" : "dim"} codes-flash">${esc(text)}</p>`;
  }
  function errText(err) {
    const fe = err.fieldErrors?.();
    return fe ? fe.map(e => e.message).join("; ") : err.message;
  }

  async function download(url, filename) {
    const res = await fetch(url, { credentials: "same-origin" });
    if (!res.ok) throw new Error(`download failed (${res.status})`);
    const blob = await res.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  }

  function copyBlock(text) {
    if (navigator.clipboard) navigator.clipboard.writeText(text).catch(() => {});
  }

  /* ------------------------------------------------------------ screen */
  async function renderScreen(container) {
    container.innerHTML = "";
    if (!can("codes.view")) {
      container.appendChild(el(`<div class="card"><h3>Codes</h3>
        <p class="dim">This account cannot open the Codes screen
        (permission: codes.view).</p></div>`));
      return;
    }
    container.appendChild(el(`<div class="codes-wrap">
      <div class="screen-head"><h2>Keys &amp; codes</h2>
      <span class="dim">key types, gifts, secrets and the issuance ledger</span>
      <span class="spacer"></span><span class="codes-status dim"></span></div>
      ${flashLine()}
      <div class="card codes-keys">
        <div class="codes-keys-head">
          <h3>Keys</h3>
          <span class="dim">pick a family, then edit its gifts, secrets and codes below</span>
          <span class="spacer"></span>
          <button class="plus" id="kt-new" data-perm="codes.write">+ new key</button>
        </div>
        <div class="codes-tabbar">
          <button class="tab-arrow codes-arrow" id="kt-prev"
                  aria-label="Scroll keys left" title="Scroll keys left">◀</button>
          <div id="kt-list" class="codes-tabs"></div>
          <button class="tab-arrow codes-arrow" id="kt-next"
                  aria-label="Scroll keys right" title="Scroll keys right">▶</button>
        </div>
      </div>
      <section id="kt-detail" class="codes-main"></section></div>`));
    $("#kt-new").onclick = newTypeDialog;
    await refreshTypes();
    permFilter(container);
  }

  async function refreshTypes() {
    const list = $("#kt-list");
    if (!list) return;
    const prevSelected = selectedId;
    const prevScroll = list.scrollLeft;
    list.innerHTML = "";
    let types = [];
    try { types = await api("/api/codes/key-types"); }
    catch (err) { list.appendChild(el(`<p class="error">${esc(err.message)}</p>`)); return; }
    if (!types.length) {
      list.appendChild(el(`<p class="dim">No keys yet. Create one to start
        a code family (a gift catalog + its secrets).</p>`));
      $("#kt-detail").innerHTML = "";
      selectedId = null;
      wireTabScroll(list, $("#kt-prev"), $("#kt-next"), ".kt-item");
      return;
    }
    if (!types.some(t => t.id === selectedId)) selectedId = types[0].id;
    for (const t of types) {
      const row = el(`<button class="kt-item ${t.id === selectedId ? "active" : ""}">
        <span class="kt-name">${esc(t.name)}</span>
        <span class="chip kt-scheme">${esc(SCHEMES[t.scheme]?.label || t.scheme)}</span>
        <span class="dim kt-counts">${t.gifts}g · ${t.secrets}s · ${t.issues}c</span></button>`);
      row.onclick = () => { selectedId = t.id; refreshTypes(); };
      list.appendChild(row);
    }
    wireTabScroll(list, $("#kt-prev"), $("#kt-next"), ".kt-item");
    list.scrollLeft = prevScroll;
    const active = $(".kt-item.active", list);
    if (active && selectedId !== prevSelected) {
      list.scrollLeft = Math.max(0, active.getBoundingClientRect().left
        - list.getBoundingClientRect().left + list.scrollLeft - 8);
    }
    await loadDetail();
  }

  /* ------------------------------------------------------------ detail */
  async function loadDetail() {
    const host = $("#kt-detail");
    if (!host || !selectedId) return;
    let d;
    try { d = await api(`/api/codes/key-types/${selectedId}`); }
    catch (err) { host.innerHTML = `<div class="card"><p class="error">${esc(err.message)}</p></div>`; return; }
    const kt = d.key_type;
    host.innerHTML = "";
    const flashHtml = flashLine();
    if (flashHtml) host.appendChild(el(flashHtml));
    host.appendChild(el(`<div class="card codes-head">
      <div class="row"><h3 class="kt-title">${esc(kt.name)}</h3>
        <span class="chip">${esc(kt.scheme)}</span>
        <span class="spacer"></span>
        <span class="codes-status dim"></span>
        <button class="ghost danger" id="kt-del" data-perm="codes.delete">delete</button></div>
      <p class="dim">${esc(SCHEMES[kt.scheme]?.help || "")}</p>
      <div class="row kt-meta">
        <span class="dim">${d.stats.n} code(s) · ${d.stats.burned} burned · ${d.stats.imported} imported · ${d.stats.expired} expired</span>
      </div></div>`));
    $("#kt-del").onclick = () => deleteType(kt);
    host.appendChild(giftsCard(d));
    host.appendChild(secretsCard(d));
    host.appendChild(generateCard(d));
    host.appendChild(ledgerCard(d));
    permFilter(host);
  }

  function deleteType(kt) {
    typedConfirmDialog({
      title: "Delete key type",
      message: `This removes '${kt.name}' with its gifts, secrets and every code. The game files already exported keep working until you export again.`,
      confirmValue: kt.name,
      actionLabel: "Delete for good",
    }, async (value) => {
      await jget(`/api/codes/key-types/${kt.id}`, "DELETE", { confirm: value });
      selectedId = null;
      setFlash(`deleted key type '${kt.name}'`);
      await refreshTypes();
    });
  }

  function newTypeDialog() {
    modal(`<h3>New key</h3>
      <div class="field-grid codes-form">
        <label>name <input id="kt-name" placeholder="gifts" maxlength="64"></label>
        <label>scheme <select id="kt-scheme">
          ${Object.entries(SCHEMES).map(([id, s]) =>
            `<option value="${id}">${esc(schemeText(id))}</option>`).join("")}
        </select></label>
      </div>
      <p class="dim" id="kt-help"></p>
      <p class="error" id="kt-err"></p>
      <div class="row"><button id="kt-create">Create</button>
        <button class="ghost" id="kt-cancel">Cancel</button></div>`, m => {
      const scheme = $("#kt-scheme", m);
      const help = () => { $("#kt-help", m).textContent = SCHEMES[scheme.value]?.help || ""; };
      scheme.onchange = help; help();
      $("#kt-cancel", m).onclick = closeModal;
      $("#kt-create", m).onclick = async () => {
        try {
          const body = { name: $("#kt-name", m).value.trim(), scheme: scheme.value };
          const r = await jget("/api/codes/key-types", "POST", body);
          selectedId = r.id;
          closeModal();
          await refreshTypes();
        } catch (err) { $("#kt-err", m).textContent = errText(err); }
      };
    }, { wide: true });
  }

  /* ------------------------------------------------------------- gifts */
  function giftsCard(d) {
    const kt = d.key_type;
    const card = el(`<div class="card"><h3>Gifts <span class="dim">- the frozen-index catalog the code payload points at</span></h3>
      <table class="grid"><thead><tr>
        <th>index</th><th>label</th><th>type</th><th>value</th>
        <th>codes issued</th><th>status</th><th>actions</th>
      </tr></thead><tbody class="codes-rows"></tbody></table>
      <div class="row codes-add" data-perm="codes.write">
        <input class="g-label" placeholder="label" maxlength="120">
        <input class="g-kind" placeholder="Type (currency, achievement, item...)" maxlength="40">
        <input class="g-value" placeholder='value JSON (1000, "victory", {...})'>
        <button class="ghost plus" id="g-add">+ gift</button>
        <span class="error g-err"></span>
      </div></div>`);
    const rows = $(".codes-rows", card);
    for (const g of d.gifts) {
      const row = el(`<tr>
        <td>#${g.index}</td>
        <td>${esc(g.label)}</td>
        <td class="dim">${esc(g.kind || "")}</td>
        <td><code class="dim">${esc(JSON.stringify(g.value ?? null))}</code></td>
        <td class="dim">${g.issues}</td>
        <td>${g.retired ? `<span class="chip dim">retired</span>` : ""}</td>
        <td class="row">
          <button class="ghost g-retire" data-perm="codes.write">${g.retired ? "unretire" : "retire"}</button>
          <button class="ghost danger g-del" data-perm="codes.delete">✕</button>
          <span class="error g-row-err"></span>
        </td></tr>`);
      $(".g-retire", row).onclick = async () => {
        try {
          await jget(`/api/codes/gifts/${g.id}`, "PATCH", { retired: !g.retired });
          setFlash(`${g.retired ? "unretired" : "retired"} gift #${g.index}`);
          await refreshTypes();
        } catch (err) { flash($(".g-row-err", row), errText(err), true); }
      };
      $(".g-del", row).onclick = () => confirmDialog(
        `Delete gift <b>#${g.index} ${esc(g.label)}</b>? Codes that point at it block this; retire it instead.`,
        async () => {
          try {
            await jget(`/api/codes/gifts/${g.id}`, "DELETE");
            setFlash(`deleted gift #${g.index}`);
            await refreshTypes();
          } catch (err) { flash($(".g-row-err", row), errText(err), true); }
        });
      rows.appendChild(row);
    }
    if (!d.gifts.length) rows.appendChild(el(`<tr><td colspan="7" class="dim">No gifts yet. A code without a gift redeems to nothing.</td></tr>`));
    $("#g-add", card).onclick = async () => {
      const errEl = $(".g-err", card);
      let value = null;
      const raw = $(".g-value", card).value.trim();
      if (raw) { try { value = JSON.parse(raw); } catch { value = raw; } }
      try {
        await jget(`/api/codes/key-types/${kt.id}/gifts`, "POST", {
          label: $(".g-label", card).value.trim(),
          kind: $(".g-kind", card).value.trim(), value });
        setFlash("gift added");
        await refreshTypes();
      } catch (err) { errEl.textContent = errText(err); }
    };
    return card;
  }

  /* ----------------------------------------------------------- secrets */
  function secretsCard(d) {
    const kt = d.key_type;
    const card = el(`<div class="card"><h3>Secrets <span class="dim">- every active secret is exported and tried on redeem</span></h3>
      <table class="grid"><thead><tr>
        <th>fingerprint</th><th>note</th><th>default expiry (days)</th>
        <th>status</th><th>public key</th><th>codes signed</th><th>actions</th>
      </tr></thead><tbody class="codes-rows"></tbody></table>
      <div class="codes-add" data-perm="codes.write">
        <textarea class="s-blocks" rows="3" placeholder="paste secrets: hex lines (optionally 'note: hex'), PEM private keys, or a JSON backup"></textarea>
        <div class="row codes-add-row">
          <input class="s-note" placeholder="note for the new secret (old key, holiday, leaked...)" maxlength="120">
          <button class="ghost plus" id="s-add">add existing secret</button>
          <button class="ghost" id="s-gen" data-perm="codes.generate">generate new secret</button>
          <button class="ghost" id="s-backup" data-perm="codes.secrets">export secrets</button>
          <span class="error s-err"></span>
        </div>
      </div></div>`);
    const rows = $(".codes-rows", card);
    for (const s of d.secrets) {
      const row = el(`<tr>
        <td><span class="chip mono">${esc(s.fingerprint)}</span></td>
        <td><input class="s-note-input" value="${escAttr(s.note || "")}" placeholder="unlabeled"
               maxlength="120" title="why this key exists (old key, holiday special, leaked...)"
               ${can("codes.write") ? "" : "readonly"}></td>
        <td><input class="s-days" type="number" min="1" max="36500" value="${s.default_valid_days ?? 2}"
               title="default expiry (days) for codes signed by this secret"
               ${can("codes.write") ? "" : "readonly"}></td>
        <td>${s.is_default ? `<span class="chip s-default">default</span>`
          : `<button class="ghost s-default-btn" data-perm="codes.write">make default</button>`}
          ${s.active ? "" : `<span class="chip dim">inactive</span>`}</td>
        <td>${s.public_key ? `<code class="dim s-pub" title="${escAttr(s.public_key)}">${esc(s.public_key.split("\n")[0].slice(0, 34))}${s.public_key.length > 34 ? "…" : ""}</code>` : ""}</td>
        <td class="dim">${s.issues}</td>
        <td class="row">
          <button class="ghost s-toggle" data-perm="codes.write">${s.active ? "deactivate" : "activate"}</button>
          <button class="ghost s-show" data-perm="codes.secrets">show</button>
          <button class="ghost danger s-del" data-perm="codes.delete">✕</button>
          <span class="error s-row-err"></span>
          <textarea class="s-material" rows="2" readonly hidden></textarea>
        </td></tr>`);
      const noteInput = $(".s-note-input", row);
      noteInput.onchange = async () => {
        const note = noteInput.value.trim();
        if (note === (s.note || "")) return;
        try {
          await jget(`/api/codes/secrets/${s.id}`, "PATCH", { note });
          s.note = note;
        } catch (err) {
          noteInput.value = s.note || "";
          flash($(".s-row-err", row), errText(err), true);
        }
      };
      const daysInput = $(".s-days", row);
      daysInput.onchange = async () => {
        const days = Number(daysInput.value);
        try {
          await jget(`/api/codes/secrets/${s.id}`, "PATCH", { default_valid_days: days });
          setFlash("default expiry updated");
          await refreshTypes();
        } catch (err) {
          daysInput.value = s.default_valid_days ?? 2;
          flash($(".s-row-err", row), errText(err), true);
        }
      };
      $(".s-default-btn", row)?.addEventListener("click", async () => {
        try {
          await jget(`/api/codes/secrets/${s.id}`, "PATCH", { is_default: true });
          setFlash("default key changed");
          await refreshTypes();
        } catch (err) { flash($(".s-row-err", row), errText(err), true); }
      });
      $(".s-toggle", row).onclick = async () => {
        try {
          await jget(`/api/codes/secrets/${s.id}`, "PATCH", { active: !s.active });
          setFlash(`secret ${s.active ? "deactivated" : "activated"}`);
          await refreshTypes();
        } catch (err) { flash($(".s-row-err", row), errText(err), true); }
      };
      $(".s-show", row).onclick = async () => {
        const ta = $(".s-material", row);
        if (!ta.hidden) { ta.hidden = true; return; }
        try {
          const m = await api(`/api/codes/secrets/${s.id}/material`);
          ta.value = m.material; ta.hidden = false;
        } catch (err) { flash($(".s-row-err", row), errText(err), true); }
      };
      $(".s-del", row).onclick = () => confirmDialog(
        `Delete secret <b>${esc(s.fingerprint)}</b>? Codes it signed block this; deactivate it instead.`,
        async () => {
          try {
            await jget(`/api/codes/secrets/${s.id}`, "DELETE");
            setFlash("secret deleted");
            await refreshTypes();
          } catch (err) { flash($(".s-row-err", row), errText(err), true); }
        });
      rows.appendChild(row);
    }
    if (!d.secrets.length) rows.appendChild(el(`<tr><td colspan="7" class="dim">No secrets yet. Generate one or paste existing material.</td></tr>`));
    $("#s-add", card).onclick = async () => {
      const errEl = $(".s-err", card);
      try {
        const r = await jget(`/api/codes/key-types/${kt.id}/secrets`, "POST",
          { secrets: $(".s-blocks", card).value, note: $(".s-note", card).value.trim() });
        setFlash(`${r.created.length} secret(s) added${r.skipped.length ? `, ${r.skipped.length} already present` : ""}`);
        await refreshTypes();
      } catch (err) { errEl.textContent = errText(err); }
    };
    $("#s-gen", card).onclick = async () => {
      try {
        const r = await jget(`/api/codes/key-types/${kt.id}/secrets/generate`,
          "POST", { count: 1, note: $(".s-note", card).value.trim() });
        setFlash(`generated secret ${r.created[0].fingerprint}`);
        await refreshTypes();
      } catch (err) { $(".s-err", card).textContent = errText(err); }
    };
    $("#s-backup", card).onclick = async () => {
      try {
        const data = await api(`/api/codes/key-types/${kt.id}/secrets/export`);
        const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = `${kt.name}-secrets.json`;
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 5000);
      } catch (err) { $(".s-err", card).textContent = errText(err); }
    };
    return card;
  }

  /* ---------------------------------------------------------- generate */
  function generateCard(d) {
    const kt = d.key_type;
    const active = d.secrets.filter(s => s.active);
    const def = active.find(s => s.is_default) || active[0];
    const card = el(`<div class="card"><h3>Generate keys</h3>
      <div class="row codes-genrow">
        <label>gift <select class="gen-gift">${d.gifts.filter(g => !g.retired).map(g =>
          `<option value="${g.id}">#${g.index} ${esc(g.label)}</option>`).join("")}</select></label>
        <label>signing key <select class="gen-secret">
          ${active.length ? active.map(s =>
            `<option value="${s.id}" ${s.id === def?.id ? "selected" : ""}>${esc(s.note || "unlabeled")} · ${esc(s.fingerprint)}${s.is_default ? " (default)" : ""}</option>`).join("")
          : `<option value="">no active secret</option>`}
        </select></label>
        <label>count <input class="gen-count" type="number" min="1" max="500" value="1"></label>
        <label>expiry <select class="gen-exp">
          <option value="">default</option>
          <option value="1">1 day</option><option value="2">2 days</option>
          <option value="7">7 days</option><option value="30">30 days</option>
          <option value="custom">custom date…</option></select></label>
        <input class="gen-date" type="date" hidden>
        <label>note <input class="gen-note" maxlength="500"></label>
        <button id="gen-btn" data-perm="codes.generate">generate</button>
      </div>
      <p class="dim">Codes are generated here and never in the game. The export ships only what the game needs to verify them.</p>
      <p class="error gen-err"></p>
      <div class="gen-out hidden">
        <div class="row"><b class="gen-info"></b><span class="spacer"></span>
          <button class="ghost gen-copy">copy all</button></div>
        <textarea class="code-block gen-codes" rows="6" readonly></textarea>
      </div></div>`);
    const showGen = () => {
      if (!lastGen || lastGen.keyTypeId !== kt.id) return;
      $(".gen-out", card).classList.remove("hidden");
      $(".gen-codes", card).value = lastGen.codes.join("\n");
      $(".gen-info", card).textContent = lastGen.info;
      $(".gen-copy", card).onclick = () => copyBlock(lastGen.codes.join("\n"));
    };
    showGen();
    const exp = $(".gen-exp", card), date = $(".gen-date", card);
    const defaultLabel = () => {
      const sec = d.secrets.find(s => s.id === $(".gen-secret", card).value);
      $(".gen-exp option[value='']", card).textContent =
        `default (${sec?.default_valid_days ?? 2}d)`;
    };
    $(".gen-secret", card).onchange = defaultLabel;
    defaultLabel();
    exp.onchange = () => { date.hidden = exp.value !== "custom"; };
    $("#gen-btn", card).onclick = async () => {
      const errEl = $(".gen-err", card);
      errEl.textContent = "";
      if (!$(".gen-gift", card).value) {
        errEl.textContent = "add a gift first";
        return;
      }
      const body = { gift_id: $(".gen-gift", card).value,
                     count: Number($(".gen-count", card).value) || 1,
                     note: $(".gen-note", card).value.trim() };
      const secretId = $(".gen-secret", card).value;
      if (secretId) body.secret_id = secretId;
      if (exp.value === "custom") body.expires_on = date.value;
      else if (exp.value) body.valid_days = Number(exp.value);
      try {
        const r = await jget(`/api/codes/key-types/${kt.id}/issue`, "POST", body);
        lastGen = {keyTypeId: kt.id, codes: r.codes.map(c => c.code),
                   info: `${r.codes.length} code(s) · expires ${r.codes[0].expires_on} · gift #${r.codes[0].gift_index}`};
        await refreshTypes();
      } catch (err) { errEl.textContent = errText(err); }
    };
    return card;
  }

  /* ------------------------------------------------------------ ledger */
  function ledgerCard(d) {
    const kt = d.key_type;
    const card = el(`<div class="card"><h3>Ledger</h3>
      <div class="row">
        <select class="led-filter"><option value="">all codes</option>
          <option value="burned=1">burned</option>
          <option value="imported=1">imported</option></select>
        <input class="led-q" placeholder="filter text">
        <button class="ghost led-refresh">refresh</button>
        <span class="spacer"></span>
        <button class="ghost led-csv">export CSV</button>
      </div>
      <div class="row codes-verify">
        <input class="ver-code" placeholder="verify a code (support)">
        <button class="ghost ver-btn">verify</button>
        <span class="dim ver-out"></span>
      </div>
      <table class="grid"><thead><tr>
        <th>code</th><th>gift</th><th>expires</th><th>flags</th><th>actions</th>
      </tr></thead><tbody class="codes-rows led-rows"></tbody></table>
      <div class="row codes-import" data-perm="codes.write">
        <textarea class="imp-text" rows="3" placeholder="import existing keys: plain code lines, or a CSV (lightspeed ledger.csv works)"></textarea>
        <div class="row"><select class="imp-gift">${d.gifts.filter(g => !g.retired).map(g =>
          `<option value="${g.id}">#${g.index} ${esc(g.label)}</option>`).join("")}</select>
          <button class="ghost plus" id="imp-btn">import</button>
          <span class="dim">rows without gift info take this gift and the default expiry</span>
          <span class="error imp-err"></span></div>
      </div></div>`);
    async function loadRows() {
      const rowsEl = $(".led-rows", card);
      rowsEl.innerHTML = "";
      let url = `/api/codes/issues?key_type_id=${kt.id}&limit=100`;
      const f = $(".led-filter", card).value;
      if (f) url += `&${f}`;
      const q = $(".led-q", card).value.trim();
      if (q) url += `&q=${encodeURIComponent(q)}`;
      let rows = [];
      try { rows = await api(url); } catch (err) {
        rowsEl.appendChild(el(`<p class="error">${esc(err.message)}</p>`)); return;
      }
      if (!rows.length) rowsEl.appendChild(el(`<tr><td colspan="5" class="dim">No codes yet.</td></tr>`));
      for (const r of rows) {
        const row = el(`<tr>
          <td><code class="led-code" title="${escAttr(r.code)}">${esc(r.grouped.length > 64 ? r.grouped.slice(0, 61) + "…" : r.grouped)}</code></td>
          <td class="dim">#${r.gift_index ?? "?"} ${esc(r.gift_label || "")}</td>
          <td class="dim">${esc((r.expires_on || "").slice(0, 10))}</td>
          <td>${r.imported ? `<span class="chip dim">imported</span>` : ""}
            ${r.burned ? `<span class="chip dim">burned</span>` : ""}</td>
          <td class="row">
            <button class="ghost led-copy">copy</button>
            <button class="ghost led-burn" data-perm="codes.write">${r.burned ? "unburn" : "burn"}</button>
            <button class="ghost danger led-del" data-perm="codes.delete">✕</button>
          </td></tr>`);
        $(".led-copy", row).onclick = () => copyBlock(r.code);
        $(".led-burn", row).onclick = async () => {
          try { await jget(`/api/codes/issues/${r.id}`, "PATCH", { burned: !r.burned }); await loadRows(); }
          catch (err) { setFlash(errText(err), true); await loadDetail(); }
        };
        $(".led-del", row).onclick = () => confirmDialog(
          `Delete code <b>${esc(r.grouped.slice(0, 40))}</b> from the ledger? The code keeps working in the game; only the record goes.`,
          async () => {
            try { await jget(`/api/codes/issues/${r.id}`, "DELETE"); await loadRows(); await refreshTypes(); }
            catch (err) { setFlash(errText(err), true); await loadDetail(); }
          });
        rowsEl.appendChild(row);
      }
    }
    $(".led-refresh", card).onclick = loadRows;
    $(".led-filter", card).onchange = loadRows;
    $(".ver-btn", card).onclick = async () => {
      const out = $(".ver-out", card);
      try {
        const r = await jget(`/api/codes/key-types/${kt.id}/verify`, "POST",
          { code: $(".ver-code", card).value });
        out.textContent = r.ok
          ? `ok - gift #${r.gift_index} ${r.gift_label}, expires ${r.expires_on}, serial ${r.serial}${r.expired ? " (EXPIRED)" : ""}`
          : `invalid: ${r.reason || "no match"}`;
        out.classList.toggle("error", !r.ok);
      } catch (err) { out.textContent = errText(err); out.classList.add("error"); }
    };
    $(".led-csv", card).onclick = () =>
      download(`/api/codes/key-types/${kt.id}/issues.csv`, `${kt.name}-codes.csv`).catch(e => setFlash(e.message, true));
    $("#imp-btn", card).onclick = async () => {
      const errEl = $(".imp-err", card);
      try {
        const body = { text: $(".imp-text", card).value };
        if ($(".imp-gift", card)?.value) body.gift_id = $(".imp-gift", card).value;
        const r = await jget(`/api/codes/key-types/${kt.id}/import`, "POST", body);
        setFlash(`imported ${r.imported}, skipped ${r.skipped}` +
          (r.errors.length ? ` - ${r.errors[0].message} (${r.errors[0].code})` : ""),
          r.errors.length > 0);
        await refreshTypes();
      } catch (err) { errEl.textContent = errText(err); }
    };
    loadRows();
    return card;
  }

  window.SCREENS.codes = { el: "#screen-codes", render: renderScreen };
  return { renderScreen };
})();

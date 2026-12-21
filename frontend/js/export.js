"use strict";
/* GAMExport: the Export screen — scope, options, preflight, diff, run. */
window.SCREENS = window.SCREENS || {};
window.GAMExport = (() => {
  let lastPreview = null;
  let poll = null;

  const OPT_KEY = "gam-export-opts";
  // [key, label, default]  (defaults mirror exporter.DEFAULT_OPTIONS)
  const OPT_DEFS = [
    ["resize", "resize game art to typed target size", true],
    ["include_refs", "copy reference art", false],
    ["include_previews", "copy generated previews", false],
    ["emit_text", "emit text/*.json (bodies + entries)", true],
    ["emit_animations", "emit animations.json (approved only)", true],
    ["emit_floorplans", "emit floorplans JSON (cell maps)", true],
    ["emit_godot_animations", "ship godot/gam_animations.gd (SpriteFrames loader)", true],
    ["emit_godot_text", "ship godot/gam_text.gd (text record loader)", true],
    ["emit_godot_events", "ship godot/gam_events.gd (event flow helpers)", true],
    ["emit_godot_floorplan", "ship godot/gam_floorplan.gd (plan importer)", true],
    ["emit_codes", "emit codes/*.json (key catalogs + verifier material)", true],
    ["emit_godot_codes", "ship godot/gam_codes.gd (code verifier + redeem UI)", true],
    ["emit_db_dump", "emit db-dump.json (full relational dump)", false],
    ["strict_finals", "block export when any image asset lacks game art", false],
    ["prune", "move stale output files (gone from the library) to archive", false],
    ["respect_hand_edits", "don't overwrite files hand-edited in output/ (report conflicts)", true],
  ];

  // Option checkboxes hold their value across renders (like the theme).
  let optState = {};
  try { optState = JSON.parse(localStorage.getItem(OPT_KEY) || "{}"); }
  catch (e) { optState = {}; }
  function saveOptState() {
    try { localStorage.setItem(OPT_KEY, JSON.stringify(optState)); }
    catch (e) { /* private mode: state just won't persist */ }
  }

  function renderScreen(container) {
    clearInterval(poll);
    container.innerHTML = "";
    const head = el(`<div class="screen-head"><h2>Export</h2>
      <span class="dim">output → <code>output/</code> (staged, diffed, swapped)</span></div>`);
    container.appendChild(head);

    const scopeBox = el(`<div class="card"><h3>Scope</h3>
      <div class="row"><button class="ghost" id="sel-all">all</button>
      <button class="ghost" id="sel-none">none</button></div>
      <div id="scope-tree"></div></div>`);
    const tree = $("#scope-tree", scopeBox);
    for (const t of S.tabs) {
      const tabEl = el(`<div class="scope-tab"><b>${esc(t.name)}</b></div>`);
      for (const sub of t.subtabs) {
        const l = el(`<label class="scope-sub"><input type="checkbox" value="${sub.id}">
          ${esc(sub.name)} <span class="dim">(${sub.asset_count} assets, ${sub.kind})</span></label>`);
        tabEl.appendChild(l);
      }
      tree.appendChild(tabEl);
    }
    $("#sel-all", scopeBox).onclick = () => $all("#scope-tree input").forEach(i => i.checked = true);
    $("#sel-none", scopeBox).onclick = () => $all("#scope-tree input").forEach(i => i.checked = false);
    container.appendChild(scopeBox);

    const optBox = el(`<div class="card"><h3>Options</h3><div id="opts"></div>
      <div class="row"><label>resample
        <select id="resample"><option>nearest</option><option>lanczos</option>
        <option>bilinear</option></select></label></div>
      <div class="row">
        <button id="pre-btn">Preflight</button>
        <button id="run-btn" class="disabled-when-empty" data-perm="export.run" disabled>Run export</button>
      </div></div>`);
    const opts = $("#opts", optBox);
    for (const [key, label, dflt] of OPT_DEFS) {
      const perm = key === "prune" ? "export.prune"
        : key === "emit_db_dump" ? "admin.backup" : null;   // §33
      const on = Object.prototype.hasOwnProperty.call(optState, key)
        ? optState[key] : dflt;
      opts.appendChild(el(`<label class="opt"${perm ? ` data-perm="${perm}"` : ""}
        ><input type="checkbox" value="${key}" ${on ? "checked" : ""}> ${label}</label>`));
      const cb = $("input", opts.lastChild);
      cb.onchange = () => { optState[key] = cb.checked; saveOptState(); };
    }
    const rs = $("#resample", optBox);
    if (optState.resample) rs.value = optState.resample;
    rs.onchange = () => { optState.resample = rs.value; saveOptState(); };
    container.appendChild(optBox);
    const result = el(`<div class="card hidden" id="exp-result"></div>`);
    container.appendChild(result);

    function collect() {
      const subtab_ids = $all("#scope-tree input:checked").map(i => i.value);
      const options = {};
      $all("#opts input").forEach(i => {
        // §33: an option hidden for lack of permission never travels true
        const gated = i.closest("label")?.classList.contains("hidden");
        options[i.value] = gated ? false : i.checked;
      });
      options.resample = $("#resample", optBox).value;
      return { scope: { subtab_ids }, options };
    }

    $("#pre-btn", optBox).onclick = async () => {
      const btn = $("#pre-btn", optBox);
      btn.textContent = "checking…";
      try {
        lastPreview = await jget("/api/export/preview", "POST", collect());
        $("#run-btn", optBox).disabled = lastPreview.counts.errors > 0;
        showPreview();
      } catch (e) { alert(e.message); }
      btn.textContent = "Preflight";
    };

    $("#run-btn", optBox).onclick = async () => {
      try {
        const r = await jget("/api/export/run", "POST", collect());
        const box = $("#exp-result", container);
        box.classList.remove("hidden");
        box.innerHTML = "<h3>Export running…</h3>";
        poll = setInterval(async () => {
          const j = await api(`/api/jobs/${r.job_id}`).catch(() => null);
          if (!j) return;
          if (["queued", "claimed", "running"].includes(j.status)) return;
          clearInterval(poll);
          box.innerHTML = `<h3>${j.status}</h3>` + (j.status === "succeeded"
            ? renderSummary(j.result) : `<pre class="job-log">${esc(j.log || "")}</pre>`);
        }, 2000);
      } catch (e) {
        const fe = e.fieldErrors?.();
        alert(fe ? fe.map(x => x.message).join("\n") : e.message);
      }
    };

    function renderSummary(s) {
      if (!s) return "";
      return `<ul class="sum">
        <li>written: <b>${s.written}</b> files</li>
        <li>added ${s.added} · changed ${s.changed}</li>
        <li>conflicts kept (hand-edited): ${s.conflicts?.length || 0}</li>
        <li>replaced files archived: ${s.archived?.length || 0}</li>
        <li>pruned: ${s.pruned?.length || 0}</li>
        <li>warnings: ${s.warnings?.length || 0}</li>
        <li class="dim">output: ${esc(s.output || "")}</li></ul>`;
    }

    function showPreview() {
      const box = $("#exp-result", container);
      box.classList.remove("hidden");
      const p = lastPreview;
      const err = p.errors.map(e => `<li class="error">${esc(e.at || "")}: ${esc(e.message)}</li>`).join("");
      const warn = p.warnings.slice(0, 50).map(w => `<li class="warn">${esc(w.at)}: ${esc(w.message)}</li>`).join("");
      const dd = p.diff;
      box.innerHTML = `<h3>Preflight ${p.counts.errors ? "<span class='error'>" + p.counts.errors + " error(s)</span>" : "<span class='ok'>clean</span>"}</h3>
        <p>${p.counts.files} planned files · added ${dd.added_n} · changed ${dd.changed_n} · removed ${dd.removed_n}</p>
        ${p.counts.errors ? `<ul>${err}</ul>` : ""}
        ${warn ? `<details open><summary class="warn">${p.counts.warnings} warning(s)</summary><ul>${warn}</ul></details>` : ""}
        <details><summary>plan (${p.counts.files})</summary>
          <ul class="plan-list">${p.plan.map(f => `<li>${esc(f.path)}${f.target ? ` [→${f.target.join("×")}]` : ""}</li>`).join("")}</ul>
        </details>`;
    }
  }

  window.SCREENS.export = { el: "#screen-export", render: renderScreen };
  return { renderScreen };
})();

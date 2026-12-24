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

  async function copyText(text, btn) {
    try { await navigator.clipboard.writeText(text); }
    catch (e) {
      // LAN HTTP is not a secure context, so the async clipboard can be
      // missing. The textarea fallback still works there.
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    const label = btn.textContent;
    btn.textContent = "copied";
    setTimeout(() => { btn.textContent = label; }, 1200);
  }

  function archiveName(res, fallback) {
    const cd = res.headers.get("content-disposition") || "";
    const m = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(cd);
    try { return m ? decodeURIComponent(m[1]) : fallback; }
    catch (e) { return fallback; }
  }

  async function downloadUrl(url, fallback) {
    const res = await fetch(url, { credentials: "same-origin" });
    if (!res.ok) {
      let detail = res.statusText;
      try {
        const j = await res.json();
        detail = typeof j.detail === "string" ? j.detail
          : (j.detail?.validation?.[0]?.message || j.detail?.permission || detail);
      } catch (e) { /* no json body */ }
      throw new Error(`${res.status}: ${detail}`);
    }
    const blob = await res.blob();
    const href = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = href;
    a.download = archiveName(res, fallback);
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(href), 4000);
  }

  function renderScreen(container) {
    clearInterval(poll);
    container.innerHTML = "";
    const outPath = (S.meta && S.meta.paths && S.meta.paths.output) || "output/";
    const head = el(`<div class="screen-head"><h2>Export</h2>
      <span class="dim">output → <code title="server path of the export folder">${esc(outPath)}</code></span>
      <button class="ghost" id="copy-out" title="copy the output folder path">copy path</button>
      <button class="ghost" id="dl-out" data-perm="export.run" title="download the current package as a .zip">⤓ package .zip</button>
    </div>`);
    container.appendChild(head);
    $("#copy-out", head).onclick = () => copyText(outPath, $("#copy-out", head));
    $("#dl-out", head).onclick = () =>
      downloadUrl("/api/export/archive", "gam-export.zip").catch(e => alert(e.message));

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
    const pkgBox = el(`<div class="card"><h3>Saved packages</h3>
      <label class="opt"><input type="checkbox" id="keep-pkg">
        keep a downloadable .zip snapshot of this run (output/.packages)</label>
      <p class="dim">Runs made with this checked leave a .zip snapshot in
      <code>${esc(outPath)}/.packages/</code>. Download or delete them here.</p>
      <div id="pkg-rows"></div></div>`);
    container.appendChild(pkgBox);
    const keepPkg = $("#keep-pkg", pkgBox);
    keepPkg.checked = !!optState.keep_package;
    keepPkg.onchange = () => {
      optState.keep_package = keepPkg.checked;
      saveOptState();
    };

    function collect() {
      const subtab_ids = $all("#scope-tree input:checked").map(i => i.value);
      const options = {};
      $all("#opts input").forEach(i => {
        // §33: an option hidden for lack of permission never travels true
        const gated = i.closest("label")?.classList.contains("hidden");
        options[i.value] = gated ? false : i.checked;
      });
      options.resample = $("#resample", optBox).value;
      options.keep_package = $("#keep-pkg", pkgBox).checked;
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
        clearInterval(poll);
        poll = setInterval(async () => {
          const j = await api(`/api/jobs/${r.job_id}`).catch(() => null);
          if (!j) return;
          if (["queued", "claimed", "running"].includes(j.status)) return;
          clearInterval(poll);
          if (j.status !== "succeeded") {
            box.innerHTML = `<h3>${j.status}</h3><pre class="job-log">${esc(j.log || "")}</pre>`;
            return;
          }
          box.innerHTML = `<h3>${j.status}</h3>` + renderSummary(j.result, r.run_id);
          const link = $(".pkg-get", box);
          if (link) link.onclick = ev => {
            ev.preventDefault();
            downloadUrl(`/api/export/packages/${r.run_id}`, `run-${r.run_id}.zip`)
              .catch(e => alert(e.message));
          };
          loadPackages();
        }, 2000);
      } catch (e) {
        const fe = e.fieldErrors?.();
        alert(fe ? fe.map(x => x.message).join("\n") : e.message);
      }
    };

    function renderSummary(s, runId) {
      if (!s) return "";
      const pkg = s.package && runId
        ? `<li>package: <a href="#" class="pkg-get"><code>${esc(s.package.path.split("/").pop())}</code></a>
           · ${fmtBytes(s.package.bytes)}</li>` : "";
      return `<ul class="sum">
        <li>written: <b>${s.written}</b> files</li>
        <li>added ${s.added} · changed ${s.changed}</li>
        <li>conflicts kept (hand-edited): ${s.conflicts?.length || 0}</li>
        <li>replaced files archived: ${s.archived?.length || 0}</li>
        <li>pruned: ${s.pruned?.length || 0}</li>
        <li>warnings: ${s.warnings?.length || 0}</li>${pkg}
        <li class="dim">output: ${esc(s.output || "")}</li></ul>`;
    }

    async function loadPackages() {
      const host = $("#pkg-rows", pkgBox);
      try {
        const list = await api("/api/export/packages");
        if (!list.length) {
          host.innerHTML = `<p class="dim">No saved packages yet.</p>`;
          return;
        }
        host.innerHTML = `<table class="grid"><thead><tr><th>created</th>
          <th>size</th><th>archive</th><th>actions</th></tr></thead>
          <tbody></tbody></table>`;
        const tb = $("tbody", host);
        for (const p of list) {
          const tr = el(`<tr><td>${esc(new Date(p.created_at).toLocaleString())}</td>
            <td>${fmtBytes(p.bytes)}</td><td><code>${esc(p.name)}</code></td>
            <td class="row"><button class="ghost pkg-dl" title="download this package">⤓</button>
            <button class="danger pkg-del" data-perm="export.prune" title="delete this saved package">✕</button></td></tr>`);
          $(".pkg-dl", tr).onclick = () =>
            downloadUrl(`/api/export/packages/${p.run_id}`, p.name).catch(e => alert(e.message));
          $(".pkg-del", tr).onclick = async () => {
            if (!confirm(`Delete saved package ${p.name}?`)) return;
            try { await api(`/api/export/packages/${p.run_id}`, { method: "DELETE" }); }
            catch (e) { alert(e.message); }
            loadPackages();
          };
          tb.appendChild(tr);
        }
        permFilter(host);
      } catch (e) {
        host.innerHTML = `<p class="error">${esc(e.message)}</p>`;
      }
    }
    if (can("export.run")) loadPackages();
    else $("#pkg-rows", pkgBox).innerHTML = `<p class="dim">Needs the export permission.</p>`;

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

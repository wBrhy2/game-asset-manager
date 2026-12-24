"use strict";
/* GAMSettings: greying-rule builder + bulk (un-verify) operations. */
window.SCREENS = window.SCREENS || {};
window.GAMSettings = (() => {
  const PRED_TYPES = {
    "file_role_present": "file role missing/present",
    "capability_unapproved": "capability not approved",
    "capability_present": "capability present",
    "field_null": "field has no value (e.g. target size)",
    "field_empty": "field is empty text (e.g. description)",
    "field_equals": "field equals value",
    "tag_in": "asset has tag",
  };

  async function renderScreen(container) {
    container.innerHTML = "";

    /* -------- instance display name (PLAN §44) -------------------------- */
    const inst = S.meta?.instance || {};
    const named = el(`<div class="card"><h3>Instance</h3>
      <p class="dim">The centred label in the banner at the very top (it is
      also on the sign-in page). It defaults to this instance's name
      (<code>${esc(inst.name || "GAM-gam")}</code>, from <code>GAM_NAME</code>).
      Enter a game or project name to show that instead. Clear the field
      and save to go back to the instance name.</p>
      <div class="row"><label>Banner name
        <input id="inst-name" class="inst-name-input" maxlength="80"
          placeholder="${escAttr(inst.name || "")}"></label>
        <button id="inst-save" data-perm="settings.write">Save</button>
        <span id="inst-status" class="dim"></span></div>
      <p class="error" id="inst-err"></p></div>`);
    container.appendChild(named);
    const nameInp = $("#inst-name", named);
    if (!can("settings.write")) nameInp.disabled = true;
    // the stored value fills in async; never let a late response overwrite
    // text the user (or a test) already typed into the field
    let nameDirty = false;
    nameInp.addEventListener("input", () => { nameDirty = true; });
    api("/api/settings/instance_display").then(v => {
      if (!nameDirty) nameInp.value = (v && v.display_name) || "";
    }, () => {});
    $("#inst-save", named).onclick = async () => {
      const btn = $("#inst-save", named), st = $("#inst-status", named),
        err = $("#inst-err", named);
      err.textContent = ""; st.textContent = "saving...";
      btn.disabled = true;
      try {
        await jget("/api/settings/instance_display", "PUT",
          { display_name: nameInp.value });
        // refresh before reporting saved: the status is the barrier the
        // banner update happens behind, never ahead of it
        if (window.GAMInstanceName) await window.GAMInstanceName();
        st.textContent = "saved";
      } catch (e) {
        const fe = e.fieldErrors?.();
        err.textContent = fe ? fe.map(x => x.message).join("; ") : e.message;
        st.textContent = "";
      } finally { btn.disabled = false; }
    };

    /* -------- floorplan dimension cap (PLAN §47) ----------------------- */
    const fpCap = S.meta?.floorplan?.max_dim ?? 250;
    const fpc = el(`<div class="card"><h3>Floorplans</h3>
      <p class="dim">The largest width or height a floorplan grid may have
      (applied to each dimension, in cells). Lowering it never truncates a
      saved plan: the library integrity audit reports oversized ones.</p>
      <div class="row"><label>max dimension
        <input id="fp-max" type="number" min="1" max="1000" value="${fpCap}"></label>
        <button id="fp-max-save" data-perm="settings.write">Save</button>
        <span id="fp-max-status" class="dim"></span></div>
      <p class="error" id="fp-max-err"></p></div>`);
    container.appendChild(fpc);
    api("/api/settings/floorplan_max_dim").then(v => {
      $("#fp-max", fpc).value = v;
    }, () => {});
    $("#fp-max-save", fpc).onclick = async () => {
      const err = $("#fp-max-err", fpc), st = $("#fp-max-status", fpc);
      err.textContent = ""; st.textContent = "saving...";
      try {
        await jget("/api/settings/floorplan_max_dim", "PUT",
                   parseInt($("#fp-max", fpc).value, 10));
        st.textContent = "saved";
        if (S.meta?.floorplan) S.meta.floorplan.max_dim = parseInt($("#fp-max", fpc).value, 10);
      } catch (e) {
        const fe = e.fieldErrors?.();
        err.textContent = fe ? fe.map(x => x.message).join("; ") : e.message;
        st.textContent = "";
      }
    };

    /* -------- version retention (PLAN §68) ------------------------------ */
    const retCard = el(`<div class="card"><h3>Version retention</h3>
      <p class="dim">Every save keeps the previous content as a version. This
      policy trims the trail automatically (default: keep everything).
      Tightening it can purge versions, so it needs the delete permission;
      widening only needs the write permission. Purges run in the background
      and move files to <code>.deleted/</code>. Assets can override the policy
      from their versions strip.</p>
      <div id="vr-host"></div>
      <div class="row"><button id="vr-save" data-perm="settings.write">Save</button>
        <span id="vr-status" class="dim"></span></div>
      <p class="error" id="vr-err"></p></div>`);
    container.appendChild(retCard);
    const vrHost = $("#vr-host", retCard);
    vrHost.appendChild(GAMRetention.editor({}));
    api("/api/settings/version_retention").then(
      v => GAMRetention.fill(vrHost, v), () => {});
    $("#vr-save", retCard).onclick = async () => {
      const err = $("#vr-err", retCard), st = $("#vr-status", retCard);
      err.textContent = ""; st.textContent = "saving...";
      try {
        await jget("/api/settings/version_retention", "PUT",
                   GAMRetention.read(vrHost));
        st.textContent = "saved - retention applies to every asset";
      } catch (e) {
        const fe = e.fieldErrors?.();
        err.textContent = fe ? fe.map(x => x.message).join("; ") : e.message;
        st.textContent = "";
      }
    };

    /* -------- LAN announcement (mDNS, PLAN §23) ------------------------- */
    const m = S.meta?.mdns || {};
    const net = el(`<div class="card"><h3>Network</h3>
      ${m.enabled ? `<p class="dim">This instance is announced on the LAN by
      the <code>mdns</code> service as
      <code>${esc(m.service_name)}._http._tcp</code>${
        m.url ? ` at <code>${esc(m.url)}</code>` : ""}.</p>
      <p class="dim">The name follows the compose stack this server was spun
      up as; the port follows the stack's published mapping.</p>`
        : `<p class="dim">mDNS advertisement is disabled
        (GAM_MDNS=off). Reach this instance by IP:port.</p>`}</div>`);
    container.appendChild(net);

    /* -------- remote access (tailscale sidecar, PLAN §34/§35/§39) ------ */
    if (can("users.manage")) {
      const rs = el(`<div class="card"><h3>Remote access</h3>
        <p class="dim">Let people outside your network reach this server
        through your own Tailscale account. Off by default. Nothing is
        published to the internet: only devices joined to your Tailscale
        network can open the GAM sign-in page.</p>
        <p><label><input type="checkbox" id="rs-toggle">
          Allow remote access</label>
          <span class="dim" id="rs-toggle-note"></span></p>
        <div id="rs-body" class="dim">Checking.</div></div>`);
      container.appendChild(rs);

      let startingSince = null;
      const toggle = $("#rs-toggle", rs);

      function askEnable() {
        return new Promise(resolve => {
          modal(`<h3>Enable remote access?</h3>
            <p>This server joins your Tailscale network. Members of that
            network can open GAM's sign-in page from anywhere.</p>
            <p class="dim">Nothing is published to the public internet, and
            the switch turns it off again within seconds. A one-time
            Tailscale login link appears below after you confirm.</p>
            <div class="row"><button id="rs-yes">Enable remote access</button>
            <button class="ghost" id="rs-no">Cancel</button></div>`, m => {
            $("#rs-yes", m).onclick = () => { closeModal(); resolve(true); };
            $("#rs-no", m).onclick = () => { closeModal(); resolve(false); };
          });
        });
      }

      toggle.onchange = async () => {
        const want = toggle.checked;
        if (want && !(await askEnable())) { toggle.checked = false; return; }
        toggle.disabled = true;
        try { await jget("/api/remote/enabled", "POST", {enabled: want}); }
        catch (e) { toggle.checked = !want; }
        toggle.disabled = false;
        if (window.GAMRemoteBanner) window.GAMRemoteBanner();
        refreshRemote();
      };

      function renderRemote(s) {
        const body = $("#rs-body", rs);
        const g = s.gate || {};
        toggle.checked = !!g.toggle;
        const next = !g.password ? "change the admin password"
          : !g.toggle ? "turn the switch on"
          : s.state === "enrolled" ? "active"
          : s.state === "needs-login" ? "waiting for approval"
          : "starting";
        $("#rs-toggle-note", rs).textContent = "status: " + next;
        const starting = !!g.password && !!g.toggle &&
          (s.state === "off" || s.state === "gated");
        if (!starting) startingSince = null;
        else if (!startingSince) startingSince = Date.now();
        const stalled = starting && Date.now() - startingSince > 60000;

        if (!g.password) {
          body.innerHTML = `
            <p>Locked. An account still uses its default password.</p>
            <p class="dim">Change it first (the banner at the top, or
            Settings -> Users). Remote access can only turn on after that,
            and no login link exists until it does.</p>`;
        } else if (!g.toggle) {
          body.innerHTML = `
            <p>Off. Turn the switch on and the tunnel starts on its own.</p>
            <p class="dim">No restart and no file to create: the one-time
            Tailscale login link appears here within a few seconds.</p>`;
        } else if (starting) {
          body.innerHTML = `
            <p>Starting the tunnel.</p>
            <p class="dim">The login link appears here within a few
            seconds.</p>${stalled ? `
            <p class="dim">No report after a minute. The tailscale container
            may not be running; check the stack's services.</p>` : ""}`;
        } else if (s.state === "needs-login") {
          body.innerHTML = `
            <p>The tunnel is up and waits for this device to join your
            tailnet.</p>
            <p><a href="${escAttr(s.login_url)}" target="_blank"
              rel="noopener">Open the Tailscale login link</a></p>
            <p class="dim">Approve the device in that window. The card refetches
            every 4 seconds. The link expires; switching remote access off and
            on again issues a fresh one.</p>`;
        } else if (s.state === "enrolled") {
          body.innerHTML = `
            <p>Enrolled as <code>${esc(s.hostname || "?")}</code>${
              s.version ? ` (tailscale ${esc(s.version)})` : ""}.</p>${
              s.url ? `
            <p>Collaborators on your tailnet can reach:
              <code id="rs-url">${esc(s.url)}</code>
              <button class="ghost" id="rs-copy-url">copy</button></p>` : ""}
            ${s.detail ? `<p class="dim">${esc(s.detail)}</p>` : ""}
            <p class="dim">Tailnet members reach the sign-in page. Their accounts
            and permission keys then apply like any other visitor. While the
            tunnel is live, a banner at the top of the app marks it for every
            signed-in account.</p>`;
        } else if (s.state === "error") {
          body.innerHTML = `
            <p class="error">${esc(s.detail || "the tunnel reported an error")}</p>
            <p class="dim">Fix the cause, then switch remote access off and
            on again. The sidecar restarts the tunnel within seconds.</p>`;
        } else {
          body.innerHTML = `<p class="dim">The tunnel is starting. This card
            updates on its own.</p>`;
        }
        const b = $("#rs-copy-url", body);
        if (b) b.onclick = ev => copyText(s.url, ev.target);
      }
      function refreshRemote() {
        api("/api/remote/status").then(renderRemote, () => {});
      }
      function copyText(txt, btn) {
        const done = () => {
          btn.textContent = "copied";
          setTimeout(() => btn.textContent = "copy", 1200);
        };
        if (navigator.clipboard) navigator.clipboard.writeText(txt).then(done, () => {});
      }
      refreshRemote();
      (async () => {
        while (document.body.contains(rs)) {
          await new Promise(r => setTimeout(r, 4000));
          if (document.body.contains(rs)) refreshRemote();
        }
      })();
    }

    /* -------- appearance / theme (per-browser, localStorage) -------- */
    const T = window.GAMTheme;
    const norm = v => /^#[0-9a-fA-F]{6}$/.test(v) ? v.toLowerCase() : "#000000";
    const app = el(`<div class="card"><h3>Appearance</h3>
      <p class="dim">The theme is a preference of this browser (localStorage);
      it is not stored in the database and does not affect other users.
      <b>Custom colours</b> starts from the dark palette and lets you re-pick
      every interface colour.</p>
      <div class="row kinds">${[["dark", "Dark"], ["light", "Light"], ["custom", "Custom colours"]].map(([k, l]) =>
        `<label class="kind-opt"><input type="radio" name="th-mode" value="${k}" ${T.mode() === k ? "checked" : ""}> ${l}</label>`).join(" ")}</div>
      <div id="th-pickers" class="${T.mode() === "custom" ? "" : "hidden"}"></div>
      <div class="row"><button class="ghost ${T.mode() === "custom" ? "" : "hidden"}" id="th-reset">Reset colours to dark defaults</button></div></div>`);
    container.appendChild(app);
    const pk = $("#th-pickers", app), reset = $("#th-reset", app);
    function buildPickers() {
      pk.innerHTML = "";
      const cur = T.colors();
      const grid = el(`<div class="th-grid"></div>`);
      for (const [name, label] of T.VARS) {
        const val = norm(cur[name] || T.DEFAULTS[name]);
        const hex = el(`<span class="th-hex">${val}</span>`);
        const inp = el(`<input type="color" value="${val}" title="${escAttr(name)}">`);
        inp.oninput = () => { T.setColor(name, inp.value); hex.textContent = inp.value; };
        grid.appendChild(el(`<label>${esc(label)} <span class="dim">${esc(name)}</span></label>`));
        grid.appendChild(inp);
        grid.appendChild(hex);
      }
      pk.appendChild(grid);
    }
    $all('input[name="th-mode"]', app).forEach(r => r.onchange = () => {
      T.setMode(r.value);
      const show = r.value === "custom";
      pk.classList.toggle("hidden", !show);
      reset.classList.toggle("hidden", !show);
      if (show) buildPickers();
    });
    reset.onclick = () => { T.resetColors(); buildPickers(); };
    if (T.mode() === "custom") buildPickers();

    /* -------- image editor preference (per account, PLAN §65) -------- */
    const curEd = (S.me && S.me.prefs && S.me.prefs.editor) || "prompt";
    const ed = el(`<div class="card"><h3>Image editor</h3>
      <p class="dim">What the pencil button on an asset opens. Saved on your
      account, so it follows you to other devices.</p>
      <div class="row kinds">${[["prompt", "Ask each time"], ["piskel", "Piskel"], ["pixelorama", "Pixelorama"], ["libresprite", "LibreSprite"]].map(([k, l]) =>
        `<label class="kind-opt"><input type="radio" name="ed-pref" value="${k}" ${curEd === k ? "checked" : ""}> ${l}</label>`).join(" ")}</div>
      <p class="dim" id="ed-pref-note"></p></div>`);
    container.appendChild(ed);
    $all('input[name="ed-pref"]', ed).forEach(r => r.onchange = async () => {
      const note = $("#ed-pref-note", ed);
      try {
        const res = await jget("/api/users/me/prefs", "PATCH", { editor: r.value });
        S.me.prefs = res.prefs;
        note.textContent = "saved";
      } catch (err) {
        note.textContent = `save failed: ${err.message}`;
      }
    });

    /* -------- greying rules -------- */
    const rules = await api("/api/settings/greying_rules").catch(() => []);
    const box = el(`<div class="card"><h3>Greying rules</h3>
      <p class="dim">Rows meeting a rule render dimmed (<i>grey</i>) or
      done-styled (<i>collapse</i>); missing-game-art warnings also appear in
      export preflight. The server evaluates the same JSON.</p>
      <div id="rule-rows"></div>
      <div class="row"><button class="ghost" id="rule-add" data-perm="settings.write">+ rule</button>
      <button id="rule-save" data-perm="settings.write">Save rules</button>
      <span id="rule-count" class="dim"></span></div>
      <p class="error" id="rule-err"></p></div>`);
    container.appendChild(box);
    const rowsEl = $("#rule-rows", box);

    function ruleRow(r = {}) {
      /* Multi-predicate editor (PLAN §24): a rule fires when ALL its
       * conditions match; the server is the single matcher. */
      const placeholderFor = t => t === "file_role_present" ? "final"
        : t === "field_null" || t === "field_empty" ? "target_w / description"
        : t === "field_equals" ? "done" : "sprite_strip / animation_clip / tag";
      const row = el(`<div class="rule-row r-multi">
        <div class="r-head">
          <select class="r-effect">
            <option value="grey">grey out</option>
            <option value="collapse">done-styled</option>
          </select>
          <span class="spacer"></span>
          <button class="ghost r-addp" data-perm="settings.write">+ condition</button>
          <button class="ghost r-del" data-perm="settings.write">✕</button></div>
        <div class="r-preds"></div></div>`);
      const preds = $(".r-preds", row);
      $(".r-effect", row).value = r.effect === "collapse" ? "collapse" : "grey";

      /* The when dict keys predicate types uniquely, so one rule cannot
       * hold two predicates of the same type: rather than let sync()
       * silently collapse a duplicate on serialize, each predicate's type
       * select hides what its siblings already use, and + condition takes
       * the first free type, disabling itself once the rule is exhaustive. */
      const usedTypes = except => new Set([...preds.children]
        .filter(p => p !== except).map(p => $(".p-type", p).value));
      function syncTypeMenus() {
        for (const p of preds.children) {
          const taken = usedTypes(p);
          const own = $(".p-type", p).value;
          // a malformed saved rule can give a sibling the same type: never
          // hide this row's OWN selected option (a hidden selection reads blank)
          for (const o of $(".p-type", p).options)
            o.hidden = taken.has(o.value) && o.value !== own;
        }
        const free = Object.keys(PRED_TYPES).some(k => !usedTypes(null).has(k));
        const add = $(".r-addp", row);
        add.disabled = !free;
        add.title = free ? "" : "every predicate type is already in this rule";
      }

      function sync() {
        syncTypeMenus();
        const when = {};
        let any = false, frEquals = null;
        for (const p of [...preds.children]) {
          const w = p._when();
          if (!w) continue;
          any = true;
          if (w.file_role_present !== undefined && frEquals === null) frEquals = w.equals;
          Object.assign(when, w);
        }
        if (any && frEquals !== null) when.equals = frEquals;   // one shared flag
        row._rule = any ? { when, effect: $(".r-effect", row).value } : null;
        preview();
      }

      function predRow(t = "file_role_present", param = "", flag = false) {
        const pr = el(`<div class="p-row">
          <select class="p-type">${Object.entries(PRED_TYPES).map(([k, v]) =>
            `<option value="${k}">${v}</option>`).join("")}</select>
          <input class="p-param" placeholder="${placeholderFor(t)}">
          <select class="p-equals hidden" title="when is the role file?">
            <option value="false">missing</option><option value="true">present</option></select>
          <select class="p-value hidden" title="field equals">
            <option value="true">true</option><option value="false">false</option></select>
          <button class="ghost p-del" data-perm="settings.write">✕</button></div>`);
        $(".p-type", pr).value = t;
        $(".p-param", pr).value = param ?? "";
        $(".p-equals", pr).value = flag ? "true" : "false";
        if (t === "field_equals") $(".p-value", pr).value = flag === false ? "false" : "true";
        pr._when = () => {
          const tt = $(".p-type", pr).value, v = $(".p-param", pr).value.trim();
          if (!v) return null;   // empty predicates are skipped on save
          if (tt === "file_role_present") return { file_role_present: v, equals: $(".p-equals", pr).value === "true" };
          if (tt === "field_equals") return { field_equals: { field: v, value: $(".p-value", pr).value === "true" } };
          return { [tt]: v };
        };
        const vis = () => {
          const tt = $(".p-type", pr).value;
          $(".p-equals", pr).classList.toggle("hidden", tt !== "file_role_present");
          $(".p-value", pr).classList.toggle("hidden", tt !== "field_equals");
        };
        $(".p-type", pr).onchange = e => {
          $(".p-param", pr).placeholder = placeholderFor(e.target.value);
          vis(); sync();
        };
        $(".p-param", pr).oninput = sync;
        $(".p-equals", pr).onchange = sync;
        $(".p-value", pr).onchange = sync;
        $(".p-del", pr).onclick = () => { pr.remove(); sync(); };
        vis();
        return pr;
      }

      // load saved rule: one predicate sub-row per when-key ("equals" folds
      // into the file_role_present select; unknown keys cannot be saved)
      let loaded = 0;
      for (const [k, v] of Object.entries(r.when || {})) {
        if (k === "equals") continue;
        if (!(k in PRED_TYPES)) { console.warn("dropping unknown greying predicate:", k); continue; }
        if (k === "field_equals") preds.appendChild(predRow(k, (v || {}).field, (v || {}).value));
        else if (k === "file_role_present")
          preds.appendChild(predRow(k, v, r.when.equals === undefined ? true : !!r.when.equals));
        else preds.appendChild(predRow(k, v));
        loaded++;
      }
      if (!loaded) preds.appendChild(predRow("file_role_present", "final", false));
      $(".r-addp", row).onclick = () => {
        const taken = usedTypes(null);
        const free = Object.keys(PRED_TYPES).find(k => !taken.has(k));
        if (!free) return;   // guarded by the disabled button; belt and braces
        preds.appendChild(predRow(free, "", false)); sync();
      };
      $(".r-del", row).onclick = () => { row.remove(); sync(); };
      $(".r-effect", row).onchange = sync;
      sync();
      return row;
    }

    rules.forEach(r => rowsEl.appendChild(ruleRow(r)));

    $("#rule-add", box).onclick = () => rowsEl.appendChild(ruleRow());
    async function preview() {
      const rs = [...rowsEl.children].map(elx => elx._rule).filter(Boolean);
      try {
        const p = await jget("/api/settings/greying-rules/preview", "POST", { rules: rs });
        $("#rule-count", box).textContent =
          p.total ? `would grey ${p.greyed} and style ${p.collapse} of ${p.total} assets` : "";
      } catch { /* editor mid-keystroke */ }
    }
    $("#rule-save", box).onclick = async () => {
      const rs = [...rowsEl.children].map(elx => elx._rule).filter(Boolean);
      try {
        await jget("/api/settings/greying_rules", "PUT", rs);
        $("#rule-err", box).textContent = "";
        showScreen("tabs"); loadAssets();
        flashToolbar("greying rules saved");
      } catch (err) {
        const fe = err.fieldErrors?.();
        $("#rule-err", box).textContent = fe ? fe.map(x => x.message).join("; ") : err.message;
      }
    };

    /* -------- bulk operations -------- */
    const bulk = el(`<div class="card"><h3>Bulk operations</h3>
      <p class="dim">Un-verify all: clears approval flags across a scope. Runs as a
      job; approval feeds exports and future progress gates, so this is the
      "review everything again" reset.</p>
      <div class="row"><label>scope
        <select id="b-scope"><option value="all">everything</option>
          <option value="tab">current tab only</option></select></label>
        <label><input type="checkbox" id="b-files" checked> files</label>
        <label><input type="checkbox" id="b-caps" checked> capabilities</label></div>
      <div class="row" data-perm="settings.write"><input id="b-confirm" placeholder='type UNVERIFY' style="width:160px">
        <button id="b-run">Run reset</button>
        <span id="b-status" class="dim"></span></div>
      <p class="error" id="b-err"></p></div>`);
    container.appendChild(bulk);
    $("#b-run", bulk).onclick = async () => {
      const scope = $("#b-scope", bulk).value === "tab" && S.tabId
        ? { tab_ids: [S.tabId] } : {};
      try {
        const r = await jget("/api/bulk/reset-approved", "POST", {
          scope, reset_files: $("#b-files", bulk).checked,
          reset_caps: $("#b-caps", bulk).checked,
          confirm: $("#b-confirm", bulk).value,
        });
        $("#b-status", bulk).textContent =
          `queued — ${r.preview.approved_files} files + ${r.preview.approved_capabilities} capability instances currently approved`;
        const t = setInterval(async () => {
          const j = await api(`/api/jobs/${r.job_id}`).catch(() => null);
          if (j && !["queued", "claimed", "running"].includes(j.status)) {
            clearInterval(t);
            $("#b-status", bulk).textContent = `${j.status}: ` +
              JSON.stringify(j.result || {});
            if (S.screen === "tabs") loadTabs();
          }
        }, 1500);
      } catch (err) {
        const fe = err.fieldErrors?.();
        $("#b-err", bulk).textContent = fe ? fe.map(x => x.message).join("; ") : err.message;
      }
    };

    /* -------- library integrity (read-only DB <-> disk audit, PLAN §3) -- */
    const integ = el(`<div class="card"><h3>Library integrity</h3>
      <p class="dim">Two-way audit of the files table and the manifest
      mirrors against <code>library/</code>: dead links (rows without bytes),
      stray files (bytes without rows), drift from the names-are-paths
      layout, size mismatch, dangling <code>file_ref</code> targets, and
      missing or stale <code>manifest.json</code>
      mirrors. <b>Deep</b> re-hashes every file, which reads the whole
      library. Superseded upload versions (<code>-vN</code> siblings, PLAN
      §31) are listed as <code>v-archive</code> history, never as issues.
      The check writes nothing; the repair is
      <b>Rebuild from library</b> below.</p>
      <div class="row"><label><input type="checkbox" id="i-deep"> deep (sha256 every file)</label>
        <button id="i-run">Run check</button>
        <button class="ghost" id="i-sync" data-perm="admin.rebuild">Re-sync all mirrors</button>
        <span id="i-status" class="dim"></span></div>
      <div id="i-out"></div></div>`);
    container.appendChild(integ);
    $("#i-sync", integ).onclick = async () => {
      $("#i-status", integ).textContent = "re-writing mirrors...";
      try {
        const r = await jget("/api/admin/manifests/sync-all", "POST", {});
        $("#i-status", integ).textContent =
          `mirrors rewritten for ${r.synced}/${r.subtabs} subtab(s)` +
          (r.failed.length ? ` · ${r.failed.length} failed` : "");
      } catch (err) {
        $("#i-status", integ).textContent = err.message;
      }
    };
    $("#i-run", integ).onclick = async () => {
      const run = $("#i-run", integ), out = $("#i-out", integ);
      run.disabled = true;
      $("#i-status", integ).textContent = "scanning...";
      out.innerHTML = "";
      try {
        const r = await jget("/api/admin/integrity" + ($("#i-deep", integ).checked ? "?deep=1" : ""));
        const n = Object.values(r.counts).reduce((a, b) => a + b, 0);
        $("#i-status", integ).textContent = `${r.files_rows} file row(s) · ${n} issue(s)`
          + ((r.archives || []).length ? ` · ${(r.archives || []).length} version archive(s)` : "");
        if (r.ok) out.appendChild(el(`<p class="dim">No issues: database and library agree.</p>`));
        for (const i of r.issues) {
          out.appendChild(el(`<div class="rule-row"><code>${esc(i.code)}</code>
            <span>${esc(i.at)}</span><span class="dim">${esc(i.detail || "")}</span></div>`));
        }
        for (const rel of r.archives || []) {
          out.appendChild(el(`<div class="rule-row"><code>v-archive</code>
            <span>${esc(rel)}</span><span class="dim">kept history of a replacement upload</span></div>`));
        }
      } catch (err) {
        $("#i-status", integ).textContent = "";
        out.appendChild(el(`<p class="error">${esc(err.message)}</p>`));
      } finally {
        run.disabled = false;
      }
    };

    /* -------- rebuild: DB ← library (M6 recovery, PLAN §3) ---------------- */
    const rb = el(`<div class="card" data-perm="admin.rebuild"><h3>Rebuild from library</h3>
      <p class="dim">Adopts <code>library/</code> as the truth and
      reconstructs the database from the per-subtab
      <code>manifest.json</code> mirrors (folders without a mirror are
      inferred from their files). Runs as a job. Rows are created or
      updated; DB subtabs whose folder is gone are only reported unless
      <b>purge orphans</b> is ticked. Offending files are quarantined to
      <code>library/_invalid/</code> — nothing is deleted outright.</p>
      <div class="row"><label><input type="checkbox" id="r-purge"> purge orphan
        subtabs (DB rows with no library folder)</label></div>
      <div class="row"><input id="r-confirm" placeholder="type REBUILD" style="width:160px">
        <button class="danger" id="r-run">Run rebuild</button>
        <span id="r-status" class="dim"></span></div>
      <div id="r-out"></div></div>`);
    container.appendChild(rb);
    $("#r-run", rb).onclick = async () => {
      const out = $("#r-out", rb);
      out.innerHTML = "";
      try {
        const r = await jget("/api/admin/rebuild", "POST", {
          confirm: $("#r-confirm", rb).value,
          purge_orphans: $("#r-purge", rb).checked,
        });
        $("#r-status", rb).textContent = "queued (job " + r.job_id.slice(0, 8) + ")";
        const t = setInterval(async () => {
          const j = await api(`/api/jobs/${r.job_id}`).catch(() => null);
          if (j && !["queued", "claimed", "running"].includes(j.status)) {
            clearInterval(t);
            $("#r-status", rb).textContent = j.status;
            const rep = j.result || {};
            const line = (m) => `<p class="dim">${esc(m)}</p>`;
            out.appendChild(el(line(`adopted ${ (rep.subtabs || []).length }` +
              ` · inferred ${ (rep.inferred_subtabs || []).length }` +
              ` · skipped ${ (rep.skipped || []).length }` +
              ` · quarantined ${ (rep.quarantined || []).length }` +
              ` · orphans ${ (rep.orphan_subtabs || []).length }`)));
            for (const bad of [...(rep.skipped || []), ...(rep.failures || []),
                               ...(rep.manifest_problems || [])]) {
              out.appendChild(el(`<div class="rule-row"><code>${esc(bad.at)}</code>
                <span class="dim">${esc(bad.reason || bad.error || "")}</span></div>`));
            }
            for (const q of rep.quarantined || []) {
              out.appendChild(el(`<div class="rule-row"><code>_invalid</code>
                <span>${esc(q.at)}</span><span class="dim">${esc(q.reason)}</span></div>`));
            }
            if (S.screen === "tabs") { loadTabs(); }
          }
        }, 1500);
      } catch (err) {
        const fe = err.fieldErrors?.();
        $("#r-status", rb).textContent = "";
        out.appendChild(el(`<p class="error">${esc(fe ? fe.map(x => x.message).join("; ") : err.message)}</p>`));
      }
    };

    /* -------- tab deletion (PLAN §36: empty tabs only, one click; purge
       subtab deletes need the subtab name typed) --------------------------- */
    const del = el(`<div class="card"><h3>Delete tabs</h3>
      <p class="dim">A tab can only be deleted once it holds no subtabs.
      Empty tabs delete with one click. Subtabs are deleted here or from
      the <b>⋮</b> menu on their chip (right-click still works); deleting
      one that holds assets needs its name typed, because its entries are
      purged.</p>
      <div id="del-rows"></div></div>`);
    container.appendChild(del);
    const rows = $("#del-rows", del);
    try {
      const tabs = await api("/api/tabs");
      if (!tabs.length) rows.appendChild(el(`<p class="dim">No tabs.</p>`));
      for (const t of tabs) {
        const nSub = t.subtabs.length;
        const nAssets = t.subtabs.reduce((a, s) => a + s.asset_count, 0);
        const r = el(`<div class="rule-row"><b>${esc(t.name)}</b>
          <span class="dim">${nSub
            ? `${nSub} subtab(s) (${t.subtabs.map(s => esc(s.name)).join(", ")}) · ${nAssets} asset(s) — delete those first`
            : "empty — deletable"}</span>
          <span class="spacer"></span>
          ${nSub ? "" : `<button class="danger d-del" data-perm="library.delete">Delete tab</button>`}</div>`);
        const b = $(".d-del", r);
        if (b) b.onclick = () => window.tabDeleteDialog(t, () => renderScreen(container));
        rows.appendChild(r);
        for (const s of t.subtabs) {   // PLAN §27: the card is actionable per subtab
          const sr = el(`<div class="sub-row"><span>${esc(s.name)}</span>
            <span class="dim">${s.asset_count} asset(s)</span>
            <button class="ghost danger sub-del" data-perm="library.delete">delete</button></div>`);
          $(".sub-del", sr).onclick = () =>
            window.subtabDeleteDialog(t, s, () => renderScreen(container));
          rows.appendChild(sr);
        }
      }
    } catch (err) {
      rows.appendChild(el(`<p class="error">${esc(err.message)}</p>`));
    }
    permFilter(container);   // §33: per-card / per-button permission gates
  }

  function flashToolbar(msg) {
    const t = $("#toolbar-info");
    if (t) { t.textContent = msg; setTimeout(() => loadTabs(), 1800); }
  }

  window.SCREENS.settings = { el: "#screen-settings", render: renderScreen };
  return { renderScreen };
})();

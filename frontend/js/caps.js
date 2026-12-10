"use strict";
/* GAMCaps: the "+" engine UI — capability zone on assets, type manager screen,
 * blank-subtab entries as instances of the subtab's owned type. */
window.SCREENS = window.SCREENS || {};
window.GAMCaps = (() => {
  let typesFull = null;                    // includes owned types
  async function types() {
    if (!typesFull) typesFull = await api("/api/capability-types?include_owned=true");
    return typesFull;
  }
  function invalidate() { typesFull = null; }

  function typeById(id) { return types().then(ts => ts.find(t => t.id === id)); }

  /* ---------------- capability zone inside an asset row / drawer ---------- */
  async function buildZone(zone, a, msg) {
    zone.innerHTML = "";
    zone.classList.add("caps-zone");
    const sub = currentSub();
    const ts = await types();
    const entryType = sub?.kind === "blank"
      ? ts.find(t => t.owner_subtab_id === S.subId) : null;

    for (const cap of (a.caps || [])) zone.appendChild(await capBlock(cap, a, msg));

    // quick-adds: capability blocks added empty and filled inline later.
    // Horizontal bar; each type's shows_on decides which subtab kinds get it.
    if (!can("caps.write")) return;   // §33: readers never see add affordances
    const bar = document.createElement("div");
    bar.className = "cap-quickbar";
    const QUICK = [["text_body", "+ text body"], ["event", "+ event"],
                   ["tags", "+ tags"], ["sprite_strip", "+ sprite strip"],
                   ["animation_clip", "+ animation"], ["palette", "+ palette"],
                   ["godot_script", "+ godot script"]];
    const countKey = {};
    for (const c of (a.caps || [])) countKey[c.builtin_key] = (countKey[c.builtin_key] || 0) + 1;
    for (const [key, label] of QUICK) {
      const t = ts.find(x => x.builtin_key === key);
      if (!t) continue;
      if (t.shows_on && sub?.kind && !t.shows_on.includes(sub.kind)) continue;
      if (t.cardinality === "one" && countKey[key]) continue; // singleton present
      const btn = document.createElement("button");
      btn.className = "ghost plus qa";
      btn.textContent = label;
      btn.onclick = async () => {
        const lbl = t.cardinality === "many" ? `clip ${(countKey[key] || 0) + 1}` : "";
        try {
          await jget(`/api/assets/${a.id}/capabilities/${t.id}`, "POST",
                     { label: lbl, payload: {} });
          await loadTabs();
        } catch (err) { flash(msg || $("#toolbar-info"), err.message, true); }
      };
      bar.appendChild(btn);
    }
    if (bar.children.length) zone.appendChild(bar);

    const plus = document.createElement("button");
    plus.className = "ghost plus big-plus";
    plus.textContent = entryType ? "+ entry" : "+ more…";
    plus.onclick = () => addDialog(a, entryType || null, msg, ts, sub);
    zone.appendChild(plus);
  }

  /* add flow: pick type, then initial values — all in one dialog */
  async function addDialog(a, preselect, msg, ts, sub) {
    const globalTypes = ts.filter(t => !t.owner_subtab_id);
    const owned = sub?.kind === "blank"
      ? ts.filter(t => t.owner_subtab_id === S.subId) : [];
    const choices = [...owned, ...globalTypes].filter(t =>
      (!t.shows_on || !sub?.kind || t.shows_on.includes(sub.kind)) &&
      (t.cardinality === "many" || !(a.caps || []).some(c => c.type_id === t.id)));
    const rows = choices.map(t =>
      `<button class="pick" data-id="${t.id}" data-many="${t.cardinality === "many"}">
         ${esc(t.name)} <span class="dim">${t.cardinality === "many" ? "×N" : ""}</span>
       </button>`).join("");
    modal(`<h3>Add capability</h3><div class="pick-grid">${rows || "<p class='dim'>nothing available</p>"}</div>
      <button class="ghost" id="p-cancel">Cancel</button>`, m => {
      $("#p-cancel", m).onclick = closeModal;
      $all(".pick", m).forEach(b => b.onclick = async () => {
        const t = await typeById(b.dataset.id);
        closeModal();
        instanceFormDialog(t, null, async ({ label, payload }) => {
          try {
            await jget(`/api/assets/${a.id}/capabilities/${t.id}`, "POST", { label, payload });
            await loadTabs();
          } catch (err) { flash(msg || $("#toolbar-info"), err.message, true); }
        }, a.files || []);
      });
    });
  }

  function instanceFormDialog(t, existing, onSubmit, files = []) {
    const isMany = t.cardinality === "many";
    modal(`<h3>${esc(t.name)}${existing ? "" : " — new"}</h3>
      ${isMany ? `<input id="cap-label" placeholder="label (clip / entry name)"
                 value="${escAttr(existing?.label || "")}" maxlength="64"><br>` : ""}
      <div id="cap-form"></div>
      <div class="row"><button id="cap-ok">${existing ? "Save" : "Create"}</button>
      <button class="ghost" id="cap-cancel">Cancel</button></div>`, m => {
      if (isMany && !existing) $("#cap-label", m).value = "";
      $("#cap-cancel", m).onclick = closeModal;
      const draft = { ...(existing?.payload || {}) };
      window.GAMForms.buildForm(t.field_schema, draft, (p) => Object.assign(draft, p),
        { files }).then(el => $("#cap-form", m).appendChild(el));
      $("#cap-ok", m).onclick = async () => {
        closeModal();
        await onSubmit({ label: isMany ? $("#cap-label", m).value.trim() : "", payload: draft });
      };
    });
  }

  function currentAssetFilesById(aid) {
    return (S.assets.find(x => x.id === aid)?.files) || [];
  }

  /* ---------------- one capability instance block ------------------------- */
  async function capBlock(cap, a, msg) {
    const t = await typeById(cap.type_id);
    if (!t) return document.createElement("div");
    const apprTitle = cap.approved_by ? `approved by ${escAttr(cap.approved_by)}` : "mark approved (review permission)";
    const apprLbl = cap.approved && cap.approved_by ? `approved (${esc(cap.approved_by)})` : "approved";
    const box = el(`<div class="caps-item">
      <div class="cap-head">
        <b>${esc(t.name)}</b>
        ${t.cardinality === "many" ? `<input class="cap-label" data-perm="caps.write" value="${escAttr(cap.label)}">` : ""}
        <label class="chip" title="${apprTitle}"><input type="checkbox" class="cap-appr" ${cap.approved ? "checked" : ""}> <span class="cap-appr-lbl">${apprLbl}</span></label>
        <span class="spacer"></span>
        <button class="danger cap-del" data-perm="caps.delete">✕</button>
      </div><div class="cap-body"></div></div>`);

    const labelInp = $(".cap-label", box);
    if (labelInp) labelInp.onchange = async () => {
      try { await jget(`/api/capability-values/${cap.id}`, "PATCH", { label: labelInp.value.trim() }); await loadAssets(); }
      catch (e) { flash(msg, e.message, true); }
    };
    const capAp = $(".cap-appr", box);
    if (!can("review.approve")) capAp.disabled = true;
    capAp.onchange = async e => {
      const want = e.target.checked;
      try {
        await jget(`/api/capability-values/${cap.id}`, "PATCH", { approved: want });
        cap.approved = want; cap.approved_by = want ? (S.me?.username || null) : null;
        const l = $(".cap-appr-lbl", box);
        if (l) l.textContent = cap.approved && cap.approved_by ? `approved (${cap.approved_by})` : "approved";
        capAp.parentElement.title = cap.approved_by ? `approved by ${cap.approved_by}` : "mark approved (review permission)";
      } catch (err) { e.target.checked = cap.approved; flash(msg, err.message, true); }
    };
    $(".cap-del", box).onclick = () => confirmDialog(
      `Remove ${esc(t.name)}${cap.label ? " “" + esc(cap.label) + "”" : ""} from this asset?`,
      async () => { await jget(`/api/capability-values/${cap.id}`, "DELETE"); await loadTabs(); });

    const body = $(".cap-body", box);
    // live draft: the form writes here on every keystroke (before the
    // debounced save lands in cap.payload), so the ▶ view canvases follow
    // the edits as they happen (PLAN §20).
    const live = { p: { ...(cap.payload || {}) } };
    (a._live = a._live || {})[cap.id] = live;
    const form = await window.GAMForms.buildForm(t.field_schema, cap.payload || {},
      (payload) => { live.p = payload; savePayload(cap, payload, msg, a, t); },
      { files: a.files || [] });
    body.appendChild(form);
    if (!can("caps.write"))
      form.querySelectorAll("input, select, textarea").forEach(i => { i.disabled = true; });

    if (cap.builtin_key === "sprite_strip" || cap.builtin_key === "animation_clip")
      attachCapView(box, form, cap, t, a, live, msg);

    if (t.runner === "godot" || t.runner === "python")
      body.appendChild(scriptRunWidget(cap, a, msg, t));
    permFilter(box);   // §33: label/approve/delete affordances
    return box;
  }

  /* ▶ view toggle: a canvas previewer living inside this cap block. The
   * strip block previews standby / full strip / any mapped clip; a clip
   * block previews that clip. Payloads are read live, so adjusting the
   * grid fields re-renders the canvas without saving (GAMAnim). */
  function attachCapView(box, form, cap, t, a, live, msg) {
    const fin = (a.files || []).find(f => f.role === "final");
    const btn = el(`<button class="ghost cap-view">▶ view</button>`);
    const panel = el(`<div class="anim-view hidden"></div>`);
    box.querySelector(".cap-head").insertBefore(btn, $(".spacer", box));
    box.appendChild(panel);
    btn.onclick = () => {
      const open = panel.classList.toggle("hidden");
      btn.textContent = open ? "▶ view" : "▾ hide";
      if (open || panel.dataset.built) return;
      panel.dataset.built = "1";
      const clipCaps = () => (a.caps || [])
        .filter(c => c.builtin_key === "animation_clip" && c.id !== cap.id);
      const liveOf = (c) => a._live?.[c.id]?.p ?? c.payload ?? {};
      if (cap.builtin_key === "sprite_strip") {
        const defs = window.GAMForms.defaultsOf(t.field_schema);
        window.GAMAnim.attach(panel, {
          finalFile: fin,
          getStrip: () => ({ ...defs, ...live.p }),
          getClips: () => clipCaps().map(c =>
            ({ id: c.id, label: c.label, payload: liveOf(c) })),
          detect: (v) => {
            const note = v.note; delete v.note;
            let ok = true;
            for (const [k, val] of Object.entries(v))
              ok = window.GAMForms.setField(form, k, val) && ok;
            if (msg) flash(msg, ok ? "detected " + note : "field not on form");
          },
        });
      } else {
        const sc = (a.caps || []).find(c => c.builtin_key === "sprite_strip");
        (sc ? typeById(sc.type_id) : null).then(st => {
          const defs = window.GAMForms.defaultsOf(st?.field_schema);
          window.GAMAnim.attach(panel, {
            finalFile: fin,
            clip: { id: cap.id, label: cap.label },
            getStrip: () => ({ ...defs, ...(sc ? liveOf(sc) : {}) }),
            getClips: () => [{ id: cap.id, label: cap.label, payload: live.p }],
          });
        });
      }
    };
  }

  let saveTimers = {};
  async function savePayload(cap, payload, msg, a, t) {
    clearTimeout(saveTimers[cap.id]);
    saveTimers[cap.id] = setTimeout(async () => {
      try {
        const updated = await jget(`/api/capability-values/${cap.id}`, "PATCH", { payload });
        Object.assign(cap, updated);
        flash(msg, "saved");
      } catch (err) {
        const fe = err.fieldErrors?.();
        flash(msg, fe ? fe.map(e => e.message).join("; ") : err.message, true);
      }
    }, 600);
  }

  /* ---------------- script runner widget: run / status / preview / adopt -- */
  function scriptRunWidget(cap, a, msg, t) {
    const w = el(`<div class="run-widget">
      <button class="run-btn">▶ run script</button>
      <span class="run-status dim"></span>
      <div class="run-out dim"></div>
      <span class="run-preview"></span></div>`);
    // §33: running code is the most dangerous key there is, per engine
    if (t && !can("run." + t.runner)) $(".run-btn", w).remove();
    const prevFile = (a.files || []).find(f => f.role === "preview" && f.source_value_id === cap.id);
    const outLine = $(".run-out", w);
    if (prevFile) {
      outLine.textContent = `writes ${prevFile.path} · adopt → finals/${a.name}.png`;
      const img = document.createElement("img");
      img.className = "fthumb"; img.src = rawUrl(prevFile);
      $(".run-preview", w).appendChild(img);
      const addImg = el(`<button class="ghost add-image-btn" data-perm="files.write">add as image</button>`);
      addImg.title = "copy this preview into the asset's image list; the final stays untouched";
      addImg.onclick = () => confirmDialog(
        "Add this preview to the asset's images as a new reference? The final art is not touched.",
        async () => {
          try {
            const r = await jget(`/api/files/${prevFile.id}/add_image`, "POST");
            flash(msg, `added as image (${r.path})`);
            await loadTabs();
          } catch (e) { flash(msg, e.message, true); }
        }, "Add");
      const adopt = el(`<button class="ghost adopt-btn" data-perm="files.write">adopt as final</button>`);
      adopt.onclick = () => confirmDialog(
        "Replace the final art with this generated preview? The current final is archived first.",
        async () => {
          try { await jget(`/api/files/${prevFile.id}/adopt`, "POST"); await loadTabs(); }
          catch (e) { flash(msg, e.message, true); }
        }, "Adopt");
      $(".run-preview", w).append(addImg, adopt);
    } else {
      outLine.textContent = "run → previews/ (disposable until adopted or added as an image)";
    }
    const runBtn = $(".run-btn", w);
    if (runBtn) runBtn.onclick = async () => {
      const st = $(".run-status", w);
      st.textContent = "queued…";
      try {
        const r = await jget(`/api/capability-values/${cap.id}/run`, "POST");
        const jid = r.job_id;
        while (true) {
          await new Promise(res => setTimeout(res, 2000));
          const j = await api(`/api/jobs/${jid}`);
          if (j.status === "queued" || j.status === "claimed") { st.textContent = "running…"; continue; }
          if (j.status === "running") { st.textContent = "running…"; continue; }
          if (j.status === "succeeded") {
            st.textContent = "done";
            await loadTabs();      // rebuilt rows render the new preview
          }
          else st.textContent = j.status + ": " + (j.log || "").slice(-120);
          break;
        }
      } catch (e) { st.textContent = e.message; }
    };
    return w;
  }

  /* ---------------- Capabilities screen (type manager) ------------------- */
  async function runImport(xmlText, onConflict, container) {
    /* 409 means the file would overwrite existing rows: pop the
     * replace-or-rename dialog, nothing has been written yet (PLAN §16). */
    let r;
    try {
      r = await jget("/api/capability-types/import", "POST",
                     { xml: xmlText, on_conflict: onConflict });
    } catch (err) {
      if (err.status === 409 && err.detail?.conflict_names) {
        conflictDialog(xmlText, err.detail, container);
        return;
      }
      const fe = err.fieldErrors?.();
      alert(fe ? fe.map(x => x.message).join("; ") : err.message);
      return;
    }
    invalidate();
    const bits = [`${r.created.length} created`, `${r.updated.length} updated`];
    if (r.renamed?.length) bits.push(`${r.renamed.length} renamed (copies)`);
    if (r.skipped.length) bits.push(`${r.skipped.length} skipped (owned)`);
    if (r.invalid_instances.length)
      bits.push(`${r.invalid_instances.length} instance(s) flagged`);
    let msg = (r.mode === "templates" ? "Import (templates): " : "Import: ")
      + bits.join(", ");
    if (r.errors.length)
      msg += "\n" + r.errors.map(er => `${er.name}: ${er.messages.join("; ")}`).join("\n");
    alert(msg);
    renderScreen(container);
  }

  function conflictDialog(xmlText, det, container) {
    const noun = det.import_mode === "templates" ? "template(s)" : "type(s)";
    modal(`<h3>Replace or rename?</h3>
      <p>This file redefines ${det.conflict_names.length} existing ${noun}:
      <b>${det.conflict_names.map(esc).join(", ")}</b>.<br>
      <span class="dim">Nothing has been changed yet. Replace overwrites the
      existing definitions; rename imports copies under new names.</span></p>
      <div class="row">
        <button id="imp-replace">Replace</button>
        <button class="ghost" id="imp-rename">Rename copies</button>
        <button class="ghost" id="imp-cancel">Cancel</button></div>`, m => {
      $("#imp-cancel", m).onclick = closeModal;
      $("#imp-replace", m).onclick = async () => {
        closeModal(); await runImport(xmlText, "replace", container);
      };
      $("#imp-rename", m).onclick = async () => {
        closeModal(); await runImport(xmlText, "rename", container);
      };
    });
  }

  async function renderScreen(container) {
    invalidate();
    const ts = await types();
    container.innerHTML = "";
    const head = el(`<div class="screen-head"><h2>Capability types</h2>
      <button id="new-cap-type" class="ghost plus" data-perm="caps.write">+ new type</button>
      <span class="spacer"></span>
      <button id="cap-export-xml" class="ghost"
        title="download every global capability type as one XML file (each row also exports alone)">export all xml</button>
      <button id="cap-import-xml" class="ghost" data-perm="caps.write"
        title="create or update capability types or subtab templates from an XML file">import xml</button>
      <input id="cap-xml-file" type="file" accept=".xml,text/xml" class="hidden"></div>`);
    container.appendChild(head);
    $("#cap-export-xml", container).onclick = () => { location.href = "/api/capability-types.xml"; };
    const impBtn = $("#cap-import-xml", container);
    if (impBtn) impBtn.onclick = () => $("#cap-xml-file", container).click();
    $("#cap-xml-file", container).onchange = async (e) => {
      const file = e.target.files[0];
      e.target.value = "";
      if (!file) return;
      try { await runImport(await file.text(), null, container); }
      catch (err) { alert(err.message); }
    };
    const table = el(`<table class="grid"><thead><tr>
      <th>name</th><th>kind</th><th>appears on</th><th>fields</th><th>runner</th><th>instances</th><th></th>
      </tr></thead><tbody></tbody></table>`);
    container.appendChild(table);
    const tb = $("tbody", table);
    for (const t of ts) {
      const tr = document.createElement("tr");
      tr.innerHTML = `<td>${esc(t.name)}${t.is_builtin ? ` <span class="chip">built-in</span>` : ""}
          ${t.owner_subtab_id ? `<span class="chip">owned</span>` : ""}</td>
        <td>${t.cardinality === "many" ? "×N (labelled)" : "single"}</td>
        <td class="dim">${(t.shows_on || ["image", "text", "blank", "floorplan"]).join(", ")}</td>
        <td class="dim">${(t.field_schema || []).map(f => f.key + ":" + f.type).join(", ") || "—"}</td>
        <td class="dim">${t.runner || t.output_kind || "—"}</td>
        <td>${t.instance_count}</td>
        <td class="row"><button class="ghost xml" title="download this type as an XML file">xml</button>
          <button class="ghost edit" data-perm="caps.write">edit</button>
          ${t.is_builtin || t.owner_subtab_id ? "" : `<button class="danger del" data-perm="caps.delete">delete</button>`}</td>`;
      $(".edit", tr).onclick = () => typeDialog(t);
      $(".xml", tr).onclick = () => { location.href = `/api/capability-types/${t.id}/xml`; };
      const d = $(".del", tr);
      if (d) d.onclick = () => confirmDialog(`Delete capability type <b>${esc(t.name)}</b>?`,
        async () => {
          try { await jget(`/api/capability-types/${t.id}`, "DELETE"); renderScreen(container); }
          catch (e) { alert(e.message); }
        });
      tb.appendChild(tr);
    }
    $("#new-cap-type", container).onclick = () => typeDialog(null, container);
    await renderTemplates(container);
    permFilter(container);   // §33
  }

  /* ---------------- subtab templates (fields/templates plan) ------------- */
  async function renderTemplates(container) {
    let tpls = [];
    try { tpls = await api("/api/templates"); } catch { return; }
    container.appendChild(el(`<div class="screen-head"><h2>Subtab templates</h2>
      <button id="new-template" class="ghost plus" data-perm="caps.write">+ new template</button></div>`));
    const table = el(`<table class="grid"><thead><tr>
      <th>name</th><th>kind</th><th>fields</th><th></th>
      </tr></thead><tbody></tbody></table>`);
    container.appendChild(table);
    const tb = $("tbody", table);
    if (!tpls.length)
      tb.appendChild(el(`<tr><td colspan="4" class="dim">None yet — save one
        from the + subtab dialog or a subtab's right-click menu.</td></tr>`));
    for (const tp of tpls) {
      const tr = document.createElement("tr");
      tr.innerHTML = `<td>${esc(tp.name)}</td><td>${tp.kind}</td>
        <td class="dim">${(tp.field_schema || []).map(f => f.key + ":" + f.type).join(", ") || "—"}</td>
        <td class="row"><button class="ghost xml" title="download this template as an XML file">xml</button>
        <button class="ghost edit" data-perm="caps.write">edit</button>
        <button class="danger del" data-perm="caps.delete">delete</button></td>`;
      $(".edit", tr).onclick = () => templateDialog(tp, container);
      $(".xml", tr).onclick = () => { location.href = `/api/templates/${tp.id}/xml`; };
      $(".del", tr).onclick = () => confirmDialog(`Delete template <b>${esc(tp.name)}</b>?`,
        async () => {
          try { await jget(`/api/templates/${tp.id}`, "DELETE"); renderScreen(container); }
          catch (e) { alert(e.message); }
        });
      tb.appendChild(tr);
    }
    $("#new-template", container).onclick = () => templateDialog(null, container);
  }

  function templateDialog(tp, container) {
    const designer = window.GAMForms.fieldDesigner(tp?.field_schema || []);
    modal(`<h3>${tp ? "Edit" : "New"} subtab template</h3>
      <input id="tp-name" placeholder="template name" maxlength="64"
        value="${escAttr(tp?.name || "")}"><br>
      <div class="row kinds">${["image", "text", "blank", "floorplan"].map(k =>
        `<label class="kind-opt"><input type="radio" name="tk" value="${k}"
          ${((tp?.kind) || "image") === k ? "checked" : ""}> ${k}</label>`).join(" ")}</div>
      <div id="tp-fields"></div>
      <p class="error" id="tp-err"></p>
      <div class="row"><button id="tp-ok">${tp ? "Save" : "Create"}</button>
      <button class="ghost" id="tp-cancel">Cancel</button></div>`, m => {
      $("#tp-fields", m).appendChild(designer.el);
      $("#tp-cancel", m).onclick = closeModal;
      $("#tp-ok", m).onclick = async () => {
        const body = {
          name: $("#tp-name", m).value.trim(),
          kind: $('input[name=tk]:checked', m).value,
          field_schema: designer.getSchema(),
        };
        try {
          if (tp) await jget(`/api/templates/${tp.id}`, "PATCH", body);
          else await jget("/api/templates", "POST", body);
          closeModal();
          renderScreen(container);
        } catch (err) {
          const fe = err.fieldErrors?.();
          $("#tp-err", m).textContent = fe ? fe.map(e => e.message).join("; ") : err.message;
        }
      };
    });
  }

  function typeDialog(t, container) {
    const isNew = !t;
    const designer = window.GAMForms.fieldDesigner(t?.field_schema || []);
    const so = t?.shows_on || ["image", "text", "blank", "floorplan"];
    modal(`<h3>${t ? "Edit" : "New"} capability type</h3>
      <input id="ct-name" placeholder="name (appears in the “+” menu)" maxlength="64"
        value="${escAttr(t?.name || "")}"><br>
      <div class="row"><label><input type="radio" name="cd" value="one"
        ${!t || t.cardinality === "one" ? "checked" : ""}> single</label>
      <label><input type="radio" name="cd" value="many"
        ${t?.cardinality === "many" ? "checked" : ""}> many (labelled instances)</label>
      <label>runner
        <select id="ct-runner">
          <option value="">none (data only)</option>
          <option value="godot">godot (GDScript → preview)</option>
          <option value="python">python (script → preview)</option>
        </select></label></div>
      <div class="row"><span class="dim">appears on tab kinds:</span>
        ${["image", "text", "blank", "floorplan"].map(k => `<label class="chip">
          <input type="checkbox" class="ct-so" value="${k}" ${so.includes(k) ? "checked" : ""}>
          ${k}</label>`).join(" ")}</div>
      ${isNew
        ? `<p class="dim">Create the entry first — name, kind, runner. Fields
             come later from <b>edit</b>. A runner type uses a required
             <code>script</code> (long) field.</p>`
        : `<p class="dim">Fields define both the instance forms and the export
             payload (type <i>group</i> = repeatable sub-records, e.g.
             choices/outcomes). Runner scripts receive
             <code>--out &lt;png&gt; --lib &lt;root&gt; [--base &lt;file&gt;]</code>:</p>
           <div id="ct-fields"></div>`}
      <p class="error" id="ct-err"></p>
      <div class="card hidden" id="ct-split">
        <p>This type is in use by <b id="ct-split-n"></b> instance(s).
          Propagate the change to all of them, or save these edits as a
          new type copy (existing instances stay on the original)?</p>
        <div class="row"><button id="ct-split-all">Propagate to all</button>
          <button id="ct-split-copy">Save as new copy</button>
          <button class="ghost" id="ct-split-cancel">Keep editing</button></div>
      </div>
      <div class="row"><button id="ct-ok">${t ? "Save" : "Create"}</button>
      <button class="ghost" id="ct-cancel">Cancel</button></div>`, m => {
      $("#ct-runner", m).value = t?.runner || "";
      if (!isNew) $("#ct-fields", m).appendChild(designer.el);
      $("#ct-cancel", m).onclick = closeModal;
      /* §48: propagate-vs-copy choice, inline (one modal at a time) */
      let pendingMode = null;
      const splitBox = $("#ct-split", m);
      $("#ct-split-all", m).onclick = () => { pendingMode = "propagate"; $("#ct-ok", m).click(); };
      $("#ct-split-copy", m).onclick = () => { pendingMode = "copy"; $("#ct-ok", m).click(); };
      $("#ct-split-cancel", m).onclick = () => { splitBox.classList.add("hidden"); };
      $("#ct-ok", m).onclick = async () => {
        const body = {
          name: $("#ct-name", m).value.trim(),
          cardinality: $('input[name=cd]:checked', m).value,
          runner: $("#ct-runner", m).value,
          shows_on: $all(".ct-so:checked", m).map(x => x.value),
          field_schema: isNew ? [] : designer.getSchema(),
        };
        if (t) {
          const changed =
            body.name !== t.name ||
            body.cardinality !== t.cardinality ||
            (body.runner || null) !== (t.runner || null) ||
            JSON.stringify(body.shows_on) !== JSON.stringify(t.shows_on || []) ||
            JSON.stringify(body.field_schema) !== JSON.stringify(t.field_schema || []);
          const n = t.instance_count || 0;
          if (changed && n > 1 && !pendingMode) {
            $("#ct-split-n", m).textContent = n;
            splitBox.classList.remove("hidden");
            return;
          }
          body.mode = pendingMode || "propagate";
        }
        try {
          let r;
          if (t) r = await jget(`/api/capability-types/${t.id}`, "PATCH", body);
          else r = await jget("/api/capability-types", "POST", body);
          closeModal();
          if (r?.invalid_instances?.length) {
            alert(`${r.invalid_instances.length} existing instance(s) no longer fit the schema; their data is kept but flagged: `
              + r.invalid_instances.map(i => i.label || "(unnamed)").join(", "));
          }
          invalidate();
          await loadTabs();
          if (S.screen === "capabilities")
            window.GAMCaps.renderScreen($("#screen-capabilities"));
        } catch (err) {
          const fe = err.fieldErrors?.();
          $("#ct-err", m).textContent = fe ? fe.map(e => e.message).join("; ") : err.message;
          splitBox.classList.add("hidden");
          pendingMode = null;
        }
      };
    });
  }

  window.SCREENS.capabilities = { el: "#screen-capabilities", render: renderScreen };
  return { buildZone, renderScreen, invalidate, typeDialog };
})();

"use strict";
/* GAMUsers (PLAN §33/§41): the Users screen under Utilities. Account list,
   create, permission grid with presets, password set, delete, and per-tab
   view/edit access. Rendered only for accounts holding users.manage. */
window.SCREENS = window.SCREENS || {};
window.GAMUsers = (() => {
  let REG = null;   // [{key,label,group,hint}] from GET /api/perms
  const WRITER_PRESET = [
    "library.write", "files.write", "caps.write", "vocab.write",
    "export.run", "settings.write",
  ];

  async function registry() {
    if (!REG) REG = await api("/api/perms");
    return REG;
  }

  function summary(perms) {
    if (!perms) return "";
    if (perms.includes("*")) return "all permissions";
    if (!perms.length) return "read-only";
    return perms.length + " permission(s)";
  }

  function tabSummary(u) {
    if (u.all_tabs) return "all tabs (incl. future)";
    const n = Object.keys(u.tab_access || {}).length;
    return n ? n + " tab(s)" : "no tabs";
  }

  function permGrid(selected) {
    const reg = REG || [];
    const groups = [...new Set(reg.map(p => p.group))];
    return groups.map(g => `
      <div class="up-group"><div class="up-grouph">${esc(g)}</div>
        ${reg.filter(p => p.group === g).map(p => `
          <label class="up-perm" title="${escAttr(p.hint || "")}">
            <input type="checkbox" data-perm-key="${p.key}"
              ${selected.includes(p.key) || selected.includes("*") ? "checked" : ""}>
            ${esc(p.label)}</label>`).join("")}
      </div>`).join("");
  }

  function gridKeys(box, preset) {
    $all('input[data-perm-key]', box).forEach(i => { i.checked = preset.includes(i.dataset.permKey); });
    const star = $("input[data-perm-star]", box);
    if (star) star.checked = preset.includes("*");
  }

  function readKeys(box) {
    const star = $("input[data-perm-star]", box);
    if (star && star.checked) return ["*"];
    return $all('input[data-perm-key]', box).filter(i => i.checked)
      .map(i => i.dataset.permKey);
  }

  function tabGrid(tabs, access, allTabs) {
    const rows = tabs.map(t => {
      const a = (access || {})[t.id] || "";
      return `<label class="up-perm up-tab-row">
        <span class="up-tab-name">${esc(t.name)}</span>
        <select data-tab-id="${t.id}" class="up-tab-sel">
          <option value="" ${a === "" ? "selected" : ""}>no access</option>
          <option value="view" ${a === "view" ? "selected" : ""}>view</option>
          <option value="edit" ${a === "edit" ? "selected" : ""}>edit</option>
        </select></label>`;
    }).join("") || `<p class="dim">No tabs yet.</p>`;
    return `<div class="up-group"><div class="up-grouph">Tab access</div>
      <label class="up-perm"><input type="checkbox" id="u-alltabs" ${allTabs ? "checked" : ""}>
        <b>All tabs</b> <span class="dim">including tabs created later</span></label>
      <div id="u-tab-list" class="${allTabs ? "hidden" : ""}">${rows}</div></div>`;
  }

  function readTabAccess(box) {
    const all = $("#u-alltabs", box)?.checked;
    if (all) return { all_tabs: true, tab_access: {} };
    const ta = {};
    $all("select[data-tab-id]", box).forEach(s => {
      if (s.value) ta[s.dataset.tabId] = s.value;
    });
    return { all_tabs: false, tab_access: ta };
  }

  function editDialog(u) {
    (async () => {
      const [, tabs] = await Promise.all([registry(), api("/api/tabs")]);
      const isNew = !u;
      const allTabs = isNew ? false : !!u.all_tabs;
      const access = isNew ? {} : (u.tab_access || {});
      modal(`<h3>${isNew ? "New user" : "User " + esc(u.username)}</h3>
        ${isNew ? `<input id="u-name" placeholder="username" maxlength="64" autocomplete="off"><br>
                   <input id="u-pass" type="password" placeholder="password" autocomplete="new-password"><br>`
                : `<input id="u-name" value="${escAttr(u.username)}" maxlength="64"><br>
                   <input id="u-pass" type="password" placeholder="new password (blank keeps it)" autocomplete="new-password"><br>`}
        <div class="row up-presets">
          <button type="button" class="ghost p-read">read-only</button>
          <button type="button" class="ghost p-writer">writer (no delete)</button>
          <button type="button" class="ghost p-full">full</button>
        </div>
        <label class="up-perm"><input type="checkbox" data-perm-star
          ${!isNew && u.perms.includes("*") ? "checked" : ""}> <b>All permissions (*)</b>
          <span class="dim">covers every key, present and future</span></label>
        <div class="up-grid">${permGrid(isNew ? [] : u.perms)}</div>
        <div class="up-grid">${tabGrid(tabs, access, allTabs)}</div>
        <p class="dim">Renaming or setting a password ends that account's live
        session; they sign in again. Tab access limits where an account can
        work; permissions limit what they can do there. Review/approve needs
        the "Approve / mark done" permission.</p>
        <p class="error" id="u-err"></p>
        <div class="row"><button id="u-ok">${isNew ? "Create" : "Save"}</button>
        <button class="ghost" id="u-cancel">Cancel</button></div>`, m => {
        $("#u-cancel", m).onclick = closeModal;
        $(".p-read", m).onclick = () => gridKeys(m, []);
        $(".p-writer", m).onclick = () => gridKeys(m, WRITER_PRESET);
        $(".p-full", m).onclick = () => gridKeys(m, ["*"]);
        const at = $("#u-alltabs", m);
        const syncTabs = () => $("#u-tab-list", m)?.classList.toggle("hidden", at.checked);
        at.onchange = syncTabs;
        $("#u-ok", m).onclick = async () => {
          const body = { perms: readKeys(m), ...readTabAccess(m) };
          const name = $("#u-name", m).value.trim();
          const pass = $("#u-pass", m).value;
          try {
            if (isNew) {
              await jget("/api/users", "POST",
                { username: name, password: pass, ...body });
            } else {
              if (name && name !== u.username) body.username = name;
              if (pass) body.password = pass;
              await jget(`/api/users/${u.id}`, "PATCH", body);
            }
            closeModal();
            renderCard();
          } catch (err) {
            const fe = err.fieldErrors?.();
            $("#u-err", m).textContent = fe ? fe.map(x => x.message).join("; ") : err.message;
          }
        };
      }, { wide: true });
    })();
  }

  function delUser(u) {
    confirmDialog(`Delete account <b>${esc(u.username)}</b>? The catalog is
      untouched; the person just loses access.`,
      async () => {
        try { await jget(`/api/users/${u.id}`, "DELETE"); renderCard(); }
        catch (err) { alert(err.message); }
      });
  }

  async function renderCard(root) {
    const box = $("#users-box", root || document);
    if (!box) return;
    await registry().catch(() => {});
    try {
      const users = await api("/api/users");
      box.innerHTML = "";
      box.appendChild(el(`<div class="row"><button class="plus" id="u-new">+ user</button>
        <span class="dim">new accounts start with no tab access.</span></div>`));
      for (const u of users) {
        const r = el(`<div class="rule-row up-row">
          <b>${esc(u.username)}</b>
          ${u.must_change ? `<span class="chip up-warn">default password</span>` : ""}
          <span class="dim">${esc(summary(u.perms))} · ${esc(tabSummary(u))}</span>
          <span class="spacer"></span>
          <button class="ghost up-edit">edit</button>
          <button class="danger up-del">delete</button></div>`);
        $(".up-edit", r).onclick = () => editDialog(u);
        $(".up-del", r).onclick = () => delUser(u);
        box.appendChild(r);
      }
      $("#u-new", box).onclick = () => editDialog(null);
    } catch (err) {
      box.innerHTML = `<p class="error">${esc(err.message)}</p>`;
    }
  }

  async function renderScreen(root) {
    if (!can("users.manage")) return;
    root.innerHTML = "";
    const c = el(`<div class="card"><h2>Users</h2>
      <p class="dim">Accounts sign in to the web UI, the API (HTTP Basic), and
      the MCP endpoint. GAM_USER/GAM_PASSWORD only seeded the first admin on
      an empty database; this list is the truth now. Each account's boxes map
      to one server-side policy table (shared by REST, MCP, and UI).
      The last holder of users.manage cannot be deleted or demoted.</p>
      <div id="users-box"></div></div>`);
    root.appendChild(c);
    await renderCard(c);
  }

  window.SCREENS.users = { el: "#screen-users", render: renderScreen };
  return { renderScreen };
})();

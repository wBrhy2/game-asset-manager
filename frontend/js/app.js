"use strict";

/* ------------------------------------------------------------------ state */
const S = {
  meta: null,
  me: null,          // /api/users/me: {username, perms, must_change} (§33)
  tabs: [],
  counts: { subtabs: {}, global: {} },
  tabId: null,
  subId: null,
  assets: [],
  expanded: new Set(),   // asset ids whose row body stays open across renders
  screen: "tabs",
};

const $ = (sel, root = document) => root.querySelector(sel);
const $all = (sel, root = document) => [...root.querySelectorAll(sel)];

/* -------------------------------------------------------------- api layer */
class ApiError extends Error {
  constructor(status, detail) {
    super(typeof detail === "string" ? detail
        : (detail?.validation?.[0]?.message
           || (detail?.permission ? `Missing permission: ${detail.permission}` : null)
           || detail?.message || "error"));
    this.status = status; this.detail = detail;
  }
  fieldErrors() {
    return (typeof this.detail === "object" && this.detail?.validation) || null;
  }
}

async function api(path, opts = {}) {
  const res = await fetch(path, { credentials: "same-origin", ...opts });
  let body = null;
  try { body = await res.json(); } catch { /* no body */ }
  if (!res.ok) throw new ApiError(res.status, body?.detail ?? res.statusText);
  return body;
}

async function jget(path, method = "GET", data) {
  return api(path, {
    method,
    headers: data !== undefined ? { "content-type": "application/json" } : {},
    body: data !== undefined ? JSON.stringify(data) : undefined,
  });
}

function localNameCheck(name) {
  const r = S.meta.ruleset;
  const bad = [...name].filter(ch => r.forbidden_chars.includes(ch) || ch < " ");
  if (!name.trim()) return "Name is required.";
  if (bad.length) return `Invalid characters: ${[...new Set(bad)].join(" ")}`;
  if (/^[. ]|[. ]$/.test(name)) return "Cannot start/end with dot or space.";
  if (r.reserved_basenames.includes(name.toLowerCase())) return "Reserved system name.";
  return null;
}

/* ------------------------------------------------------------- modal/help */
function modal(html, onMount = () => {}, opts = {}) {
  // opts.wide: roomier dialog for multi-column content (the Users perm
  // grid); always re-toggled so a narrow dialog never inherits "wide".
  $("#modal-backdrop .modal").classList.toggle("wide", !!opts.wide);
  $("#modal-body").innerHTML = html;
  $("#modal-backdrop").classList.remove("hidden");
  onMount($("#modal-body"));
  permFilter($("#modal-body"));   // §33: drop actions this account lacks
}
function closeModal() { $("#modal-backdrop").classList.add("hidden"); $("#drawer")?.classList.add("hidden"); }
document.addEventListener("click", e => { if (e.target.id === "modal-backdrop") closeModal(); });
document.addEventListener("keydown", e => { if (e.key === "Escape") closeModal(); });

function confirmDialog(text, onYes, yesLabel = "Delete") {
  modal(`<p>${text}</p><div class="row">
    <button class="danger" id="c-yes">${yesLabel}</button>
    <button class="ghost" id="c-no">Cancel</button></div>`,
    m => {
      $("#c-yes", m).onclick = async () => { closeModal(); await onYes(); };
      $("#c-no", m).onclick = closeModal;
    });
}

/* Typed-confirmation dialog (PLAN §36/§59): onConfirm(value) runs the retried
   request; a thrown error stays in the dialog so the server's field errors
   (a mismatched name) are visible. */
function typedConfirmDialog({title, message, confirmValue, actionLabel},
                            onConfirm) {
  modal(`<h3>${esc(title)}</h3>
    <p class="error">${esc(message)}</p>
    <p class="dim">Type <b>${esc(confirmValue)}</b> exactly to continue.</p>
    <input id="pd-name" placeholder="${escAttr(confirmValue)}" autocomplete="off"><br>
    <p class="error" id="pd-err"></p>
    <div class="row"><button class="danger" id="pd-go">${esc(actionLabel)}</button>
    <button class="ghost" id="pd-cancel">Cancel</button></div>`, mm => {
      $("#pd-cancel", mm).onclick = closeModal;
      $("#pd-go", mm).onclick = async () => {
        try {
          await onConfirm($("#pd-name", mm).value);
          closeModal();
        } catch (err) {
          const fe = err.fieldErrors?.();
          $("#pd-err", mm).textContent =
            fe ? fe.map(e => e.message).join("; ") : err.message;
        }
      };
    });
}

function flash(el, msg, isError = false) {
  el.textContent = msg;
  el.classList.toggle("error", isError);
  if (msg) setTimeout(() => { if (el.textContent === msg) el.textContent = ""; }, 2600);
}

const rawUrl = f => `/api/files/${f.id}/raw?t=${encodeURIComponent(f.updated_at || f.sha256 || "")}`;
const openPiskel = a => window.open(`/piskel-edit.html?asset=${encodeURIComponent(a.id)}`, "_blank");

/* ------------------------------------------------- permissions (PLAN §33) */
/* The server decides (gam/perms.py policy table). The UI only avoids
   offering actions the account cannot take. data-perm attributes on any
   generated button get removed by permFilter after each render pass. */
function can(k) {
  const p = (S.me && S.me.perms) || [];
  return p.includes("*") || p.includes(k);
}
function tabLevel(id) {
  if (!S.me) return null;
  if (S.me.all_tabs) return "edit";
  return (S.me.tab_access || {})[id] || null;
}
function canEditTab(id = S.tabId) { return tabLevel(id) === "edit"; }
function permFilter(root) {
  const r = root && root.querySelectorAll ? root : document;
  // hide (not remove): the static shell survives logout/re-login as another
  // account within one page load, and re-filtering can grant again
  r.querySelectorAll("[data-perm]").forEach(n =>
    n.classList.toggle("hidden", !can(n.dataset.perm)));
}
window.can = can;      // sibling modules (caps/vocab/export/settings) use it
window.permFilter = permFilter;

function applyMe() {
  $("#who").textContent = S.me ? S.me.username : "";
  const banner = $("#cred-banner");
  banner.classList.toggle("hidden", !(S.me && S.me.must_change));
  // §41: creating a tab is an all-tabs action; export reads the whole library
  $("#new-tab-btn")?.classList.toggle("hidden", !(S.me?.all_tabs && can("library.write")));
  $all(".screen-btn[data-screen='export']").forEach(b =>
    b.classList.toggle("hidden", !(S.me?.all_tabs && can("export.run"))));
  permFilter(document);   // static shell buttons
  refreshRemoteBanner();
}

/* PLAN §39: a live Tailscale tunnel is a full-width flag for every
   signed-in account, so a claim nobody started is visible at a glance.
   The server endpoint is deliberately narrow (active + node address). */
async function refreshRemoteBanner() {
  const b = $("#remote-banner");
  if (!b) return;
  if (!S.me) { b.classList.add("hidden"); b.innerHTML = ""; return; }
  try {
    const r = await api("/api/remote/banner");
    if (r.pending) {
      b.textContent = "Tailscale remote access is active and has not yet been claimed.";
      b.classList.remove("hidden");
      return;
    }
    if (!r.active) { b.classList.add("hidden"); b.innerHTML = ""; return; }
    const where = r.url || r.hostname || "";
    b.innerHTML = `Remote access is active: this server is claimed by a
      Tailscale network${where ? ` and reachable at <code>${esc(where)}</code>` : ""}.`;
    b.classList.remove("hidden");
  } catch {
    b.classList.add("hidden");   // never block the shell on this read
  }
}
window.GAMRemoteBanner = refreshRemoteBanner;

/* PLAN §44: the centered site-banner label. /api/meta is public, so this
 * runs before login too (the banner sits outside the app shell). The text
 * is set with textContent only - the display name is admin-entered text.
 * The tab title follows only a custom override; the default instance name
 * keeps the static "GAM - Game Asset Manager" title. */
function applyInstanceName() {
  const inst = S.meta?.instance;
  const title = $("#site-banner-title");
  if (!title || !inst?.display_name) return;
  title.textContent = inst.display_name;
  document.title = inst.display_name !== inst.name
    ? `${inst.display_name} - GAM` : "GAM - Game Asset Manager";
}
async function refreshInstanceName() {
  try { S.meta = await api("/api/meta"); } catch { return; }
  applyInstanceName();
}
window.GAMInstanceName = refreshInstanceName;

function passwordDialog() {
  modal(`<h3>Change my password</h3>
    <input id="pw-cur" type="password" placeholder="current password" autocomplete="current-password"><br>
    <input id="pw-new" type="password" placeholder="new password" autocomplete="new-password"><br>
    <p class="dim">Your session follows the new password: the app signs you
       back in automatically.</p>
    <p class="error" id="pw-err"></p>
    <div class="row"><button id="pw-ok">Change</button>
    <button class="ghost" id="pw-cancel">Cancel</button></div>`, m => {
    $("#pw-cancel", m).onclick = closeModal;
    $("#pw-ok", m).onclick = async () => {
      try {
        await jget("/api/users/me/password", "PUT",
          { current: $("#pw-cur", m).value, new: $("#pw-new", m).value });
        const user = S.me.username;
        await jget("/api/login", "POST", { user, password: $("#pw-new", m).value });
        closeModal();
        await boot();
      } catch (err) {
        const fe = err.fieldErrors?.();
        $("#pw-err", m).textContent = fe ? fe.map(x => x.message).join("; ") : err.message;
      }
    };
  });
}

/* ------------------------------------------------------------------ load */
async function loadTabs(keep = true) {
  [S.tabs, S.counts] = await Promise.all([api("/api/tabs"), api("/api/counts")]);
  if (!keep || !S.tabs.some(t => t.id === S.tabId)) {
    S.tabId = S.tabs[0]?.id ?? null;
    S.subId = null;
  }
  const tab = S.tabs.find(t => t.id === S.tabId);
  if (tab && !tab.subtabs.some(s => s.id === S.subId)) S.subId = tab.subtabs[0]?.id ?? null;
  renderNav();
  await loadAssets();
}

/* --------------------------------------------------------------- screens */
function showScreen(name) {
  S.screen = name || "tabs";
  $("#screen-tabs").classList.toggle("hidden", S.screen !== "tabs");
  $all(".screen").forEach(s => s.classList.toggle("hidden", s.id !== "screen-" + S.screen));
  $all(".screen-btn").forEach(b => b.classList.toggle("active", b.dataset.screen === S.screen));
  $("#utilities-btn")?.classList.toggle("active",
    ["capabilities", "values", "links", "export", "settings", "jobs", "codes"]
      .includes(S.screen));
  if (S.screen !== "tabs" && window.SCREENS[S.screen])
    window.SCREENS[S.screen].render($("#screen-" + S.screen));
  permFilter($("#screen-" + S.screen) || document);   // §33
}

async function loadAssets() {
  if (!S.subId) { S.assets = []; renderAssets(); return; }
  S.assets = await api(`/api/subtabs/${S.subId}/assets`);
  renderAssets();
}

/* ------------------------------------------------------------------- nav */
function subMeter(sid) {
  const c = S.counts.subtabs[sid] || { total: 0, done_px: 0, total_px: 0 };
  const pct = c.total_px ? Math.round(100 * c.done_px / c.total_px) : (c.total ? 0 : 0);
  return `<span class="meter" title="${c.with_final}/${c.total} finals · ${pct}% px"><i style="width:${pct}%"></i></span>`;
}

/* One full tab per arrow tap: arrows span the tab height and step the strip
   to the next tab boundary, not a fixed pixel page. Shared with the codes
   key strip (itemSel names its chips). Arrows hide when everything fits. */
function wireTabScroll(nav, prev, next, itemSel = ".tab-wrap") {
  if (!nav || !prev || !next) return;
  const offsets = () => {
    const base = nav.getBoundingClientRect().left - nav.scrollLeft;
    return [...nav.querySelectorAll(itemSel)]
      .map(k => Math.round(k.getBoundingClientRect().left - base));
  };
  const update = () => {
    const over = nav.scrollWidth > nav.clientWidth + 1;
    prev.classList.toggle("hidden", !over);
    next.classList.toggle("hidden", !over);
    prev.disabled = nav.scrollLeft <= 1;
    next.disabled = nav.scrollLeft + nav.clientWidth >= nav.scrollWidth - 1;
  };
  const step = dir => {
    const offs = offsets();
    const left = nav.scrollLeft;
    if (dir > 0) {
      const target = offs.find(o => o > left + 2);
      return target === undefined ? 0 : target - left;
    }
    const before = offs.filter(o => o < left - 2);
    return before.length ? before[before.length - 1] - left : -left;
  };
  prev.onclick = () => nav.scrollBy({ left: step(-1), behavior: "smooth" });
  next.onclick = () => nav.scrollBy({ left: step(1), behavior: "smooth" });
  nav.onscroll = update;
  // renderNav can run while the shell is still hidden (zero layout), so the
  // overflow check also re-runs whenever the strip's box changes.
  if (typeof ResizeObserver !== "undefined") {
    nav._arrowObserver?.disconnect();
    nav._arrowObserver = new ResizeObserver(update);
    nav._arrowObserver.observe(nav);
  }
  update();
}

function renderNav() {
  const nav = $("#tab-nav");
  nav.innerHTML = "";
  for (const t of S.tabs) {
    const w = document.createElement("span");
    w.className = "tab-wrap";
    const b = document.createElement("button");
    b.className = "tab" + (t.id === S.tabId ? " active" : "");
    const total = t.subtabs.reduce((n, s) => n + s.asset_count, 0);
    const dn = t.subtabs.reduce((n, s) =>
      n + (((S.counts.subtabs || {})[s.id] || {}).done || 0), 0);
    const cnt = total ? `${dn}/${total} (${Math.round(100 * dn / total)}%)` : "0";
    b.innerHTML = `${esc(t.name)} <span class="count" title="marked done / assets">${cnt}</span>`;
    b.onclick = () => selectTab(t.id);
    b.oncontextmenu = e => { e.preventDefault(); if (tabLevel(t.id) === "edit") tabMenu(t); };
    w.append(b);
    if (tabLevel(t.id) === "edit" && (can("library.write") || can("library.delete"))) {
      const dot = document.createElement("button");
      dot.className = "menu-dot";
      dot.title = "menu";
      dot.textContent = "⋮";
      dot.onclick = e => { e.stopPropagation(); tabMenu(t); };
      w.append(dot);
    }
    nav.appendChild(w);
  }
  $("#empty-state").classList.toggle("hidden", S.tabs.length > 0);
  const tab0 = S.tabs.find(t => t.id === S.tabId);
  const noSubs = !!tab0 && tab0.subtabs.length === 0;
  $("#no-subtabs").classList.toggle("hidden", !noSubs);
  if (noSubs) $("#no-subtabs-title").textContent = `Tab "${tab0.name}" has no subtabs yet`;
  const editable = canEditTab(S.tabId);
  $("#asset-toolbar").classList.toggle("hidden", !S.tabId || !S.subId || !editable || !can("library.write"));
  $("#new-subtab-btn")?.classList.toggle("hidden", !S.tabId || !editable || !can("library.write"));
  $all("#no-subtabs .plus").forEach(b => b.classList.toggle("hidden", !editable || !can("library.write")));
  renderSubNav();
  wireTabScroll(nav, $("#tab-prev"), $("#tab-next"));
}

function renderSubNav() {
  const nav = $("#subtab-nav");
  nav.innerHTML = "";
  const tab = S.tabs.find(t => t.id === S.tabId);
  if (!tab) return;
  for (const s of tab.subtabs) {
    const w = document.createElement("span");
    w.className = "subtab-wrap";
    const b = document.createElement("button");
    b.className = "subtab" + (s.id === S.subId ? " active" : "");
    b.innerHTML = `${esc(s.name)} <span class="count">${s.asset_count}</span> <span class="kindtag">${s.kind}</span> ${subMeter(s.id)}`;
    b.onclick = () => { S.subId = s.id; renderNav(); loadAssets(); };
    b.oncontextmenu = e => { e.preventDefault(); subtabMenu(tab, s); };
    w.append(b);
    if (tabLevel(tab.id) === "edit" && (can("library.write") || can("library.delete") || can("caps.write"))) {
      const dot = document.createElement("button");
      dot.className = "menu-dot";
      dot.title = "menu";
      dot.textContent = "⋮";
      dot.onclick = e => { e.stopPropagation(); subtabMenu(tab, s); };
      w.append(dot);
    }
    nav.appendChild(w);
  }
  const sub = tab.subtabs.find(s => s.id === S.subId);
  $("#toolbar-info").textContent = sub
    ? `${tab.name} / ${sub.name} — ${sub.kind}, ${sub.asset_count} assets` : "";
}

function selectTab(id) {
  showScreen("tabs");
  S.tabId = id;
  const tab = S.tabs.find(t => t.id === id);
  S.subId = tab?.subtabs[0]?.id ?? null;
  renderNav(); loadAssets();
}

/* ------------------------------------------------------------ create UI */
function kindPicker(defaultKind) {
  return ["image", "text", "blank", "floorplan"].map(k =>
    `<label class="kind-opt"><input type="radio" name="kind" value="${k}" ${k === defaultKind ? "checked" : ""}> ${k}</label>`).join(" ");
}

$("#new-tab-btn").onclick = () => modal(`
  <h3>New tab</h3>
  <form id="t-form"><input id="t-name" placeholder="name" maxlength="64" required autofocus>
  <p class="dim">Tabs are organizational; the kind (image / text / blank /
     floorplan) is chosen per subtab. Creates
     <code>library/&lt;name&gt;/&lt;name&gt;/…</code>
     and an empty tab — add subtabs next.</p>
  <p class="error" id="t-err"></p>
  <button type="submit">Create tab</button> <button type="button" class="ghost" id="t-cancel">Cancel</button></form>`,
  m => {
    $("#t-cancel", m).onclick = closeModal;
    $("#t-form", m).onsubmit = async e => {
      e.preventDefault();
      const name = $("#t-name", m).value.trim();
      const local = localNameCheck(name);
      if (local) return void ($("#t-err", m).textContent = local);
      try {
        const r = await jget("/api/tabs", "POST", { name, kind: "image" });
        closeModal(); S.tabId = r.id; S.subId = null;   // empty-tab state (PLAN §15)
        showScreen("tabs");
        if (window.GAMCaps) window.GAMCaps.invalidate();
        await loadTabs();
      } catch (err) { $("#t-err", m).textContent = err.message; }
    };
  });

function subtabDialog(tab, presetKind) {
  (async () => {
    let tpls = [];
    try { tpls = await api("/api/templates"); } catch { /* offline list is fine */ }
    const defaultKind = presetKind || tab.kind || "image";
    modal(`
      <h3>New ${presetKind || tab.kind || "image"} subtab in ${esc(tab.name)}</h3>
      <form id="s-form"><input id="s-name" placeholder="name" maxlength="64" required autofocus>
      <div class="row kinds">${kindPicker(defaultKind)}</div>
      ${tpls.length ? `<div class="row kinds">from template:
        ${tpls.map(t => `<button type="button" class="ghost tpl-pick" data-id="${t.id}">
          ${esc(t.name)} <span class="dim">(${t.kind})</span></button>`).join("")}</div>` : ""}
      <p class="dim">The kind decides the asset layout; capabilities are added per
         asset with the + buttons. A template also carries a saved field structure.</p>
      <p class="error" id="s-err"></p>
      <button type="submit">Create subtab</button> <button type="button" class="ghost" id="s-cancel">Cancel</button></form>`,
    m => {
      let tplId = null;
      $all(".tpl-pick", m).forEach(b => b.onclick = () => {
        const t = tpls.find(x => x.id === b.dataset.id);
        if (!t) return;
        tplId = t.id;
        const radio = $(`input[name=kind][value=${t.kind}]`, m);
        if (radio) radio.checked = true;
        $all(".tpl-pick", m).forEach(x => x.classList.toggle("active", x === b));
      });
      $all('input[name=kind]', m).forEach(r => r.onchange = () => {
        tplId = null;
        $all(".tpl-pick", m).forEach(x => x.classList.remove("active"));
      });
      $("#s-cancel", m).onclick = closeModal;
      $("#s-form", m).onsubmit = async e => {
        e.preventDefault();
        const name = $("#s-name", m).value.trim(), kind = $('input[name=kind]:checked', m).value;
        const local = localNameCheck(name);
        if (local) return void ($("#s-err", m).textContent = local);
        try {
          const body = { name, kind };
          if (tplId) body.template_id = tplId;
          const r = await jget(`/api/tabs/${tab.id}/subtabs`, "POST", body);
          closeModal(); S.subId = r.id;
          if (window.GAMCaps) window.GAMCaps.invalidate();
          await loadTabs();
        } catch (err) { $("#s-err", m).textContent = err.message; }
      };
    });
  })();
}

$("#new-subtab-btn").onclick = () => {
  const tab = S.tabs.find(t => t.id === S.tabId);
  if (tab) subtabDialog(tab, null);
};
$("#refresh-btn").onclick = async () => {
  // re-read tabs/subtabs/counts and the current subtab's assets (e.g. after
  // another browser tab, an agent, or a Piskel save changed them)
  const btn = $("#refresh-btn");
  btn.disabled = true;
  btn.classList.add("spin");
  try { await loadTabs(); } finally {
    btn.disabled = false;
    btn.classList.remove("spin");
  }
};
for (const [sel, kind] of [["#new-sub-image", "image"], ["#new-sub-text", "text"],
                           ["#new-sub-blank", "blank"],
                           ["#new-sub-floorplan", "floorplan"]]) {
  $(sel).onclick = () => {
    const tab = S.tabs.find(t => t.id === S.tabId);
    if (tab) subtabDialog(tab, kind);
  };
}

function fieldsDialog(tab, sub) {
  (async () => {
    const ts = await api("/api/capability-types?include_owned=true");
    const owned = ts.find(t => t.owner_subtab_id === sub.id);
    const designer = window.GAMForms.fieldDesigner(owned?.field_schema || []);
    modal(`<h3>${esc(tab.name)} / ${esc(sub.name)} — asset fields</h3>
      <div id="fd-fields"></div>
      <p class="dim">Saved instances keep their payload; on a field list (not a
         blank-subtab entries) type every asset is seeded automatically.</p>
      <p class="error" id="fd-err"></p>
      <div class="row"><button id="fd-ok">Save</button>
      <button class="ghost" id="fd-cancel">Cancel</button></div>`, m => {
      $("#fd-fields", m).appendChild(designer.el);
      $("#fd-cancel", m).onclick = closeModal;
      $("#fd-ok", m).onclick = async () => {
        try {
          const r = await jget(`/api/subtabs/${sub.id}`, "PATCH", { entry_fields: designer.getSchema() });
          closeModal();
          if (r.invalid_instances?.length)
            alert(`${r.invalid_instances.length} existing instance(s) no longer fit the schema; data kept: `
              + r.invalid_instances.map(i => i.label || "(fields)").join(", "));
          if (window.GAMCaps) window.GAMCaps.invalidate();
          await loadTabs();
        } catch (err) {
          const fe = err.fieldErrors?.();
          $("#fd-err", m).textContent = fe ? fe.map(e => e.message).join("; ") : err.message;
        }
      };
    });
  })();
}

function tabMenu(tab) {
  modal(`<h3>${esc(tab.name)}</h3>
    <div class="row"><button id="mm-rename" data-perm="library.write">Rename</button>
    <button class="danger" id="mm-del" data-perm="library.delete">Delete tab</button>
    <button class="ghost" id="mm-close">Close</button></div>`, m => {
    $("#mm-close", m).onclick = closeModal;
    $("#mm-rename", m).onclick = () => renameDialog(`/api/tabs/${tab.id}`, tab.name, loadTabs);
    $("#mm-del", m).onclick = async () => {
      closeModal();
      // Re-read fresh state before branching: the menu can be clicked
      // while a loadTabs re-render is still in flight, and the tab object
      // captured at render time would then send an already-empty tab to
      // the info modal instead of the delete confirm.
      let fresh = tab;
      try {
        const tabs = await api("/api/tabs");
        fresh = tabs.find(t => t.id === tab.id) || tab;
      } catch { /* fall back to the captured object */ }
      if (fresh.subtabs.length) {
        const n = fresh.subtabs.reduce((a, s) => a + s.asset_count, 0);
        modal(`<h3>Delete tab "${esc(fresh.name)}"?</h3>
          <p class="error">The tab still has ${fresh.subtabs.length} subtab(s)${n ? ` holding ${n} asset(s)` : ""}.
             Delete them first (the <b>⋮</b> menu on each subtab chip), or use Settings → Delete tabs.</p>
          <div class="row"><button class="ghost" id="td-close">Close</button></div>`,
          mm => { $("#td-close", mm).onclick = closeModal; });
        return;
      }
      tabDeleteDialog(fresh);
    };
  });
}

function tabDeleteDialog(tab, onDone) {
  // PLAN §36: empty tabs delete with a plain click confirm - no name typing.
  // §59: a spawn pool entry targeting the tab adds the typed step.
  const done = async () => {
    if (window.GAMCaps) window.GAMCaps.invalidate();
    await loadTabs();
    if (onDone) onDone();
  };
  confirmDialog(`Delete empty tab <b>${esc(tab.name)}</b>? The folder moves
    to <code>library/.deleted/</code>.`, async () => {
    try {
      await jget(`/api/tabs/${tab.id}`, "DELETE");
      await done();
    } catch (err) {
      const d = err.detail;
      if (d && d.needs_confirmation) {
        typedConfirmDialog({
          title: `Drop spawn entries for "${tab.name}"?`,
          message: spawnRefMessage(d),
          confirmValue: d.confirm_value || tab.name,
          actionLabel: "Drop entries & delete",
        }, async value => {
          await jget(`/api/tabs/${tab.id}`, "DELETE", {confirm: value});
          await done();
        });
      } else alert(err.message);
    }
  });
}

function spawnRefMessage(d) {
  const list = (d.spawns || []).map(s => `${s.plan} · ${s.tag}`).join(", ");
  return `${d.message}${list ? `: ${list}` : ""}`;
}

function subtabDeleteFlow(tab, sub, onDone) {
  const others = tab.subtabs.filter(s => s.id !== sub.id);
  const mode = others.length ? "reassign" : "delete";
  const target = others.length ? others[0].id : null;
  const url = `/api/subtabs/${sub.id}?mode=${mode}${target ? "&target=" + target : ""}`;
  const warn = others.length
    ? `Move ${sub.asset_count} asset(s) <b>and their files</b> into <b>${esc(others[0].name)}</b> and delete <b>${esc(sub.name)}</b>?`
    : `Delete <b>${esc(sub.name)}</b> and its ${sub.asset_count} asset(s)? Folder moves to <code>library/.deleted/</code>.`;
  const done = async () => {
    if (S.subId === sub.id) S.subId = target;  // heal NOW: loadTabs needs
    await loadTabs();                          // 2 round trips, and the
    if (onDone) onDone();                      // page is clickable already
  };
  confirmDialog(warn, async () => {
    try {
      await jget(url, "DELETE", {});
      await done();
    } catch (err) {
      const d = err.detail;
      if (d && d.needs_confirmation) {
        // PLAN §36: the purge second step demands the subtab name typed.
        // §59: spawn pool entries are listed and dropped with it.
        const cval = d.confirm_value || sub.name;
        const refs = (d.spawns || []).map(s => `${s.plan} · ${s.tag}`).join(", ");
        modal(`<h3>Purge "${esc(sub.name)}"?</h3>
          <p class="error">${esc(d.message)}${refs ? `: ${esc(refs)}` : ""}</p>
          <p class="dim">This cannot be undone from the app. Type the
             subtab name exactly to continue.</p>
          <input id="pd-name" placeholder="${escAttr(cval)}" autocomplete="off"><br>
          <p class="error" id="pd-err"></p>
          <div class="row"><button class="danger" id="pd-go">${mode === "reassign" ? "Move & purge entries" : "Purge for good"}</button>
          <button class="ghost" id="pd-cancel">Cancel</button></div>`,
          mm => {
            $("#pd-cancel", mm).onclick = closeModal;
            $("#pd-go", mm).onclick = async () => {
              try {
                await jget(url, "DELETE", { confirm: $("#pd-name", mm).value });
                closeModal();
                await done();
              } catch (err2) {
                const fe = err2.fieldErrors?.();
                $("#pd-err", mm).textContent = fe ? fe.map(e => e.message).join("; ") : err2.message;
              }
            };
          });
      } else {
        alert(err.message);
      }
    }
  });
}
// settings.js wires its Delete-tabs subtab rows through the window global,
// same mechanism as window.tabDeleteDialog (top-level declaration).
window.subtabDeleteDialog = subtabDeleteFlow;

function subtabMenu(tab, sub) {
  modal(`<h3>${esc(tab.name)} / ${esc(sub.name)}</h3>
    <div class="row"><button id="mm-rename" data-perm="library.write">Rename</button>
    <button id="mm-fields" data-perm="library.write">Edit fields</button>
    <button id="mm-tpl" data-perm="caps.write">Save as template</button>
    <button id="mm-display" data-perm="library.write">${sub.display === "list" ? "Switch to gallery" : "Switch to list"}</button>
    <button class="danger" id="mm-del" data-perm="library.delete">Delete</button>
    <button class="ghost" id="mm-close">Close</button></div>`, m => {
    $("#mm-close", m).onclick = closeModal;
    $("#mm-rename", m).onclick = () => renameDialog(`/api/subtabs/${sub.id}`, sub.name, loadTabs);
    $("#mm-fields", m).onclick = () => { closeModal(); fieldsDialog(tab, sub); };
    $("#mm-tpl", m).onclick = async () => {
      const name = prompt("Template name:");
      if (!name || !name.trim()) return;
      try {
        await jget("/api/templates/from-subtab", "POST", { name: name.trim(), subtab_id: sub.id });
        closeModal(); alert(`Saved template '${name.trim()}'.`);
      } catch (err) { alert(err.message); }
    };
    $("#mm-display", m).onclick = async () => {
      await jget(`/api/subtabs/${sub.id}`, "PATCH", { display: sub.display === "list" ? "gallery" : "list" });
      closeModal(); await loadTabs();
    };
    $("#mm-del", m).onclick = () => { closeModal(); subtabDeleteFlow(tab, sub); };
  });
}

function renameDialog(path, oldName, onDone) {
  modal(`<h3>Rename</h3><form id="r-form">
    <input id="r-name" value="${escAttr(oldName)}" maxlength="64" required autofocus>
    <p class="dim">Files in the library are moved to match.</p>
    <p class="error" id="r-err"></p>
    <button type="submit">Rename</button> <button type="button" class="ghost" id="r-cancel">Cancel</button></form>`, m => {
    $("#r-name", m).focus();
    $("#r-cancel", m).onclick = closeModal;
    $("#r-form", m).onsubmit = async e => {
      e.preventDefault();
      const name = $("#r-name", m).value.trim();
      const local = localNameCheck(name);
      if (local) return void ($("#r-err", m).textContent = local);
      try { await jget(path, "PATCH", { name }); closeModal(); await onDone(); }
      catch (err) { $("#r-err", m).textContent = err.message; }
    };
  });
}

/* --------------------------------------------------------- asset rendering */
function renderAssets() {
  const list = $("#asset-list");
  list.innerHTML = "";
  list.classList.remove("gallery-grid");  // renderGallery re-adds it below
  const sub = currentSub();
  if (sub?.display === "gallery") return renderGallery(list, sub);
  const frag = document.createDocumentFragment();
  for (const a of S.assets) frag.appendChild(assetRow(a));
  list.appendChild(frag);
  permFilter(list);
}

function renderGallery(list, sub) {
  list.classList.add("gallery-grid");
  for (const a of S.assets) {
    const card = document.createElement("div");
    card.className = "card-g";
    if (window.GAMRules) {   // same server verdict as assetRow (PLAN §24)
      const g = window.GAMRules.evaluate(a);
      if (g.grey) { card.classList.add("greyed"); card.title = "greyed: " + g.grey; }
      if (g.collapse) card.classList.add("done-styled");
    }
    const fin = (a.files || []).find(f => f.role === "final");
    card.innerHTML = `<div class="thumb">${fin
      ? `<img src="${rawUrl(fin)}" alt="">`
      : (sub.kind === "floorplan"
          ? "" : `<span class="noart">no final</span>`)}</div>
      <div class="cg-name">${esc(a.name)}</div>`;
    if (!fin && sub.kind === "floorplan" && window.GAMFloorplan)
      window.GAMFloorplan.fillThumb($(".thumb", card), a, 192);
    card.onclick = () => openDrawer(a);
    list.appendChild(card);
  }
}

function assetRow(a) {
  const node = $("#asset-row-tpl").content.firstElementChild.cloneNode(true);
  node.dataset.assetId = a.id;
  const kind = currentSub()?.kind;
  if (S.expanded.has(a.id)) {   // keep open rows open across re-renders
    node.classList.add("open");
    $(".row-body", node).classList.remove("hidden");
    $(".twist", node).innerHTML = "&#9662;";
  }
  if (window.GAMRules) {
    const g = window.GAMRules.evaluate(a);
    if (g.grey) { node.classList.add("greyed"); node.title = "greyed: " + g.grey; }
    if (g.collapse) node.classList.add("done-styled");
  }
  const msg = $(".row-msg", node);
  const fin = (a.files || []).find(f => f.role === "final");

  $(".a-name", node).value = a.name;
  $(".a-desc", node).value = a.description;
  $(".a-done", node).checked = a.done;
  const doneLbl = $(".done-lbl", node);
  if (doneLbl) doneLbl.textContent = a.done && a.done_by ? `done (${a.done_by})` : "done";
  const doneChip = $(".done-chip", node);
  if (doneChip) doneChip.title = a.done && a.done_by
    ? `reviewed by ${a.done_by}` : "mark reviewed (review permission)";
  $(".a-tw", node).value = a.target_w ?? "";
  $(".a-th", node).value = a.target_h ?? "";
  $(".kind-chip", node).textContent = kind ?? "";
  const thumb = $(".row-thumb", node);
  if (kind === "text" || kind === "floorplan") {
    // text and floorplan assets use their own layout: no target size inputs
    $(".a-tw", node)?.closest("label")?.remove();
    $(".a-th", node)?.closest("label")?.remove();
    if (kind === "text") {
      thumb.hidden = true;
      $(".files-zone", node)?.remove();
    }
  }
  if (fin) { const i = document.createElement("img"); i.src = rawUrl(fin); thumb.appendChild(i); }
  else if (kind === "floorplan" && window.GAMFloorplan)
    window.GAMFloorplan.fillThumb(thumb, a, 68);
  thumb.onclick = () => toggleOpen(node);

  $(".twist", node).onclick = () => toggleOpen(node);

  autoSave($(".a-name", node), "name", a, msg, v => v.trim());
  autoSave($(".a-desc", node), "description", a, msg);
  if (kind !== "text" && kind !== "floorplan") {   // those rows removed the inputs
    autoSave($(".a-tw", node), "target_w", a, msg, v => v === "" ? null : parseInt(v, 10));
    autoSave($(".a-th", node), "target_h", a, msg, v => v === "" ? null : parseInt(v, 10));
  }
  $(".a-done", node).onchange = async () => {
    const want = $(".a-done", node).checked;
    try {
      await jget(`/api/assets/${a.id}`, "PATCH", { done: want });
      a.done = want;
      a.done_by = want ? (S.me?.username || null) : null;
      const dl = $(".done-lbl", node);
      if (dl) dl.textContent = a.done && a.done_by ? `done (${a.done_by})` : "done";
      const dc = $(".done-chip", node);
      if (dc) dc.title = a.done && a.done_by ? `reviewed by ${a.done_by}` : "mark reviewed (review permission)";
      flash(msg, "saved");
      loadTabs();
    } catch (err) {
      $(".a-done", node).checked = a.done;  // revert
      flash(msg, err.message, true);
    }
  };
  if (!can("review.approve")) $(".a-done", node).disabled = true;
  if (!can("library.write")) {
    // §33: a read-only account sees the row as a form it cannot submit; the
    // server would 403 every edit anyway, the UI just says it up front
    for (const inp of node.querySelectorAll("input, select")) inp.disabled = true;
  }

  const sel = $(".a-move", node);
  sel.innerHTML = `<option value="">—</option>` + S.tabs.flatMap(t =>
    t.subtabs.filter(s => s.id !== S.subId)
      .map(s => `<option value="${s.id}">${esc(t.name)} / ${esc(s.name)}</option>`)).join("");
  sel.onchange = async () => {
    if (!sel.value) return;
    try { await jget("/api/assets/move", "POST", { asset_id: a.id, target_subtab_id: sel.value }); await loadTabs(); }
    catch (err) { flash(msg, err.message, true); sel.value = ""; }
  };

  $(".a-delete", node).onclick = () => confirmDialog(
    `Delete asset <b>${esc(a.name)}</b> and move its files to <code>.deleted/</code>?`,
    async () => {
      try { await jget(`/api/assets/${a.id}`, "DELETE"); await loadTabs(); }
      catch (err) {
        const d = err.detail;
        if (d && d.needs_confirmation) {
          typedConfirmDialog({
            title: `Drop spawn entries for "${a.name}"?`,
            message: spawnRefMessage(d),
            confirmValue: d.confirm_value || a.name,
            actionLabel: "Drop entries & delete",
          }, async value => {
            await jget(`/api/assets/${a.id}`, "DELETE", {confirm: value});
            await loadTabs();
          });
        } else alert(err.message);
      }
    });

  $(".mv.up", node).onclick = () => nudge(a, -1);
  $(".mv.down", node).onclick = () => nudge(a, +1);

  if (kind === "floorplan" && window.GAMFloorplan)
    window.GAMFloorplan.buildRowZone($(".files-zone", node), a);
  else if (kind !== "text") buildFilesZone($(".files-zone", node), a, msg);
  buildLinksZone($(".links-zone", node), a);
  if (window.GAMCaps) window.GAMCaps.buildZone($(".caps-zone", node), a, msg);
  return node;
}

function toggleOpen(node) {
  const open = node.classList.toggle("open");
  if (open) S.expanded.add(node.dataset.assetId);
  else S.expanded.delete(node.dataset.assetId);
  $(".twist", node).innerHTML = open ? "&#9662;" : "&#9656;";
  $(".row-body", node).classList.toggle("hidden", !open);
}

function openDrawer(a) {
  const d = $("#drawer");
  d.classList.remove("hidden");
  d.innerHTML = "";
  const head = document.createElement("div");
  head.className = "drawer-head";
  head.innerHTML = `<b>${esc(a.name)}</b><button class="ghost" id="d-close">✕</button>`;
  $("#d-close", head).onclick = closeModal;
  d.appendChild(head);
  const body = document.createElement("div");
  body.className = "drawer-body";
  const drawerKind = currentSub()?.kind;
  if (drawerKind === "floorplan" && window.GAMFloorplan)
    window.GAMFloorplan.buildRowZone(body, a);
  else if (drawerKind !== "text") buildFilesZone(body, a);
  const lz = document.createElement("div");
  body.appendChild(lz);
  buildLinksZone(lz, a);
  const cz = document.createElement("div");
  body.appendChild(cz);
  if (window.GAMCaps) window.GAMCaps.buildZone(cz, a);
  d.appendChild(body);
  permFilter(d);
}

/* --------------------------------------------------------- object links */
async function navigateToObject(kind, tabId, subtabId, assetId) {
  if (!tabId) return;
  S.tabId = tabId;
  const tab = S.tabs.find(t => t.id === tabId);
  S.subId = subtabId || (tab?.subtabs[0]?.id ?? null);
  showScreen("tabs");
  renderNav();
  await loadAssets();
  if (assetId) {
    S.expanded.add(assetId);
    renderAssets();
    const row = document.querySelector(`[data-asset-id="${CSS.escape(assetId)}"]`);
    if (row) {
      row.scrollIntoView({block: "center"});
      row.classList.add("flash-hit");
      setTimeout(() => row.classList.remove("flash-hit"), 1400);
    }
  }
}

async function buildLinksZone(zone, a) {
  zone.innerHTML = `<div class="links-head"><button class="ghost links-toggle" type="button">Links</button><span class="dim links-summary"></span><button class="ghost links-map" type="button" title="open the full relationship map">open map ↗</button></div><div class="links-body hidden"></div>`;
  $(".links-map", zone).onclick = () => window.GAMLinks.openFor(a.id);
  const btn = $(".links-toggle", zone);
  const body = $(".links-body", zone);
  const summary = $(".links-summary", zone);
  const load = async () => {
    body.innerHTML = `<span class="dim">loading…</span>`;
    try {
      const r = await api(`/api/links?asset_id=${encodeURIComponent(a.id)}`);
      const links = r.links || [];
      const out = links.filter(l => l.source_asset_id === a.id);
      const inc = links.filter(l => String(l.target_id) === String(a.id));
      summary.textContent = links.length ? ` ${out.length} out, ${inc.length} in` : " none";
      if (!links.length) { body.innerHTML = `<span class="dim">No object links.</span>`; return; }
      const renderLink = (l, dir) => {
        const isOut = dir === "out";
        const ref = isOut ? (l.target_ref || l.target_id || "(unknown)") : `${l.source_tab_name} / ${l.source_subtab_name} / ${l.source_asset_name}`;
        const label = l.source_type_name + (l.source_value_label ? `: ${l.source_value_label}` : "");
        const arrow = isOut ? "->" : "<-";
        const dangling = isOut && l.dangling;
        const kind = isOut ? (l.target_kind || "") : "asset";
        const tabId = isOut ? (l.target_tab_id || "") : l.source_tab_id;
        const subId = isOut ? (l.target_subtab_id || "") : l.source_subtab_id;
        const assetId = isOut ? (l.target_asset_id || "") : l.source_asset_id;
        const click = dangling ? "" : ` data-link-kind="${escAttr(kind)}" data-link-tab="${escAttr(tabId)}" data-link-sub="${escAttr(subId)}" data-link-asset="${escAttr(assetId)}"`;
        const cls = dangling ? "link-ref dangling" : "link-ref link-nav";
        return `<div class="link-row"><span class="dim link-arrow">${esc(arrow)}</span> <button type="button" class="${cls}"${click} title="${escAttr(isOut ? 'Open target' : 'Open source')}">${esc(ref)}</button> <span class="dim link-meta">(${esc(label)})${dangling ? " dangling" : ""}</span></div>`;
      };
      body.innerHTML = (out.length ? `<div class="link-group"><div class="dim link-group-title">Outbound</div>${out.map(l=>renderLink(l,"out")).join("")}</div>` : "")
        + (inc.length ? `<div class="link-group"><div class="dim link-group-title">Inbound</div>${inc.map(l=>renderLink(l,"in")).join("")}</div>` : "");
      body.querySelectorAll(".link-nav").forEach(b => b.onclick = () => navigateToObject(
        b.dataset.linkKind, b.dataset.linkTab, b.dataset.linkSub || null, b.dataset.linkAsset || null));
    } catch (err) {
      body.innerHTML = `<span class="error">${esc(err.message)}</span>`;
    }
  };
  btn.onclick = async () => {
    const nowHidden = body.classList.toggle("hidden");
    if (!nowHidden) await load();
  };
}

/* files zone: final slot + transform bar + refs grid [core of M2] */
function buildFilesZone(zone, a, msg = null) {
  zone.innerHTML = "";
  const files = a.files || [];
  const fin = files.find(f => f.role === "final");
  const refs = files.filter(f => f.role === "reference");

  /* ---- final slot ---- */
  const sec = el(`<div class="fsec"><div class="fsec-title">final art</div></div>`);
  const inner = sec;
  if (fin) {
    const row = el(`<div class="frow">
      <img class="fthumb big" src="${rawUrl(fin)}" alt="">
      <div class="fmeta">${fin.width}×${fin.height} px · ${fmtBytes(fin.bytes)}
        ${fin.original_path ? "· original archived" : ""}<br>
        <label title="${fin.approved_by ? `approved by ${escAttr(fin.approved_by)}` : "mark approved (review permission)"}"><input type="checkbox" class="f-appr" ${fin.approved ? "checked" : ""}> <span class="f-appr-lbl">${fin.approved && fin.approved_by ? `approved (${esc(fin.approved_by)})` : "approved"}</span></label>
      </div>
      <div class="tools">
        ${["rot90", "rot270", "rot180", "mirrorH", "mirrorV"].map(op =>
          `<button class="ghost tx" data-perm="files.write" data-op="${op}" title="${op}">${TX_GLYPH[op]}</button>`).join("")}
        ${fin.original_path ? `<button class="ghost tx" data-perm="files.write" data-op="reset" title="reset from archived original">↺</button>` : ""}
        <button class="danger del" data-perm="files.delete" title="delete file (trashed)">✕</button>
        <button class="ghost psk" data-perm="files.write" title="edit in Piskel">✎</button>
        <button class="ghost rep" data-perm="files.write" title="upload asset (replaces the final, previous version archived)">⇪</button>
      </div></div>`);
    wireUpload($(".rep", row), a, "final", () => refresh(a));
    $(".psk", row).onclick = () => openPiskel(a);
    const appr = $(".f-appr", row);
    if (!can("review.approve")) appr.disabled = true;
    appr.onchange = async e => {
      const want = e.target.checked;
      try {
        await jget(`/api/files/${fin.id}`, "PATCH", { approved: want });
        fin.approved = want; fin.approved_by = want ? (S.me?.username || null) : null;
        const l = $(".f-appr-lbl", row);
        if (l) l.textContent = fin.approved && fin.approved_by ? `approved (${fin.approved_by})` : "approved";
      } catch (err) { e.target.checked = fin.approved; alert(err.message); }
    };
    $(".del", row).onclick = () => confirmDialog("Move this final file (and archived original) to <code>.deleted/</code>?",
      async () => { await jget(`/api/files/${fin.id}`, "DELETE"); refresh(a); });
    $all(".tx", row).forEach(btn => btn.onclick = async () => {
      try { await jget(`/api/files/${fin.id}/transform`, "POST", { op: btn.dataset.op }); if (msg) flash(msg, "transformed"); refresh(a); }
      catch (err) { if (msg) flash(msg, err.message, true); }
    });
    inner.appendChild(row);
    /* version archives strip (PLAN §31): replaced uploads survive as -vN
       siblings; click to cycle the preview through them, restore one back */
    const vsec = el(`<div class="vstrip hidden"></div>`);
    inner.appendChild(vsec);
    loadVersionStrip(vsec, fin, $(".fthumb", row), a, msg);
  } else {
    const up = el(`<div class="frow"><span class="noart">no final yet</span></div>`);
    wireUpload(up, a, "final", () => refresh(a), "⇪ upload asset");
    if (a.source_path) {
      const psk = el(`<button class="ghost psk" data-perm="files.write"
        title="edit the saved Piskel source">✎ edit source</button>`);
      psk.onclick = () => openPiskel(a);
      up.appendChild(psk);
    }
    inner.appendChild(up);
  }
  zone.appendChild(sec);

  /* ---- refs grid ---- */
  const rsec = el(`<div class="fsec"><div class="fsec-title">reference art · ${refs.length}
      <span class="spacer"></span></div><div class="ref-grid"></div></div>`);
  const grid = $(".ref-grid", rsec);
  for (const rf of refs) {
    const cell = el(`<div class="ref-cell">
      <img class="fthumb" src="${rawUrl(rf)}" alt="">
      <div class="ref-tools">
        <label title="${rf.approved_by ? `approved by ${escAttr(rf.approved_by)}` : "approved (review permission)"}"><input type="checkbox" class="r-appr" ${rf.approved ? "checked" : ""}></label>
        <button class="ghost del-r" data-perm="files.delete" title="delete">✕</button>
      </div></div>`);
    const rap = $(".r-appr", cell);
    if (!can("review.approve")) rap.disabled = true;
    rap.onchange = async e => {
      const want = e.target.checked;
      try {
        await jget(`/api/files/${rf.id}`, "PATCH", { approved: want });
        rf.approved = want; rf.approved_by = want ? (S.me?.username || null) : null;
        rap.parentElement.title = rf.approved_by ? `approved by ${rf.approved_by}` : "approved (review permission)";
      } catch (err) { e.target.checked = rf.approved; alert(err.message); }
    };
    $(".del-r", cell).onclick = () => confirmDialog("Move this reference image to <code>.deleted/</code>?",
      async () => { await jget(`/api/files/${rf.id}`, "DELETE"); refresh(a); });
    grid.appendChild(cell);
  }
  const add = el(`<div class="ref-cell add" data-perm="files.write" title="upload reference image"><span>+</span></div>`);
  wireUpload(add, a, "reference", () => refresh(a));
  grid.appendChild(add);
  zone.appendChild(rsec);
  permFilter(zone);
}

const TX_GLYPH = { rot90: "⟳", rot270: "⟲", rot180: "⌟", mirrorH: "⇋", mirrorV: "⇅", reset: "↺" };

/* version archives (PLAN §31): every upload that replaced this final left
   the old bytes behind as <name>-vN.* siblings. The strip cycles the big
   preview through them; "use as current" restores one (which archives
   today's content as the next vN). Disk-only — the DB row never moves. */
async function loadVersionStrip(host, fin, img, a, msg) {
  try {
    const vs = await api(`/api/files/${fin.id}/versions`);
    if (!vs.length) return;
    host.innerHTML = `<span class="dim">versions:</span>
      <button class="ghost vchip cur" title="the current file">current</button>` +
      vs.map(v => `<button class="ghost vchip" data-label="${esc(v.label)}"
        title="${esc(v.label)} · ${fmtBytes(v.bytes || 0)}">${esc(v.label)}</button>`).join("") +
      ` <button class="ghost v-restore hidden" data-perm="files.write">⟲ use as current</button>`;
    host.classList.remove("hidden");
    let viewing = null;
    const show = label => {
      viewing = label;
      $all(".vchip", host).forEach(b =>
        b.classList.toggle("on", label === null ? b.classList.contains("cur")
                                               : b.dataset.label === label));
      img.src = label === null ? rawUrl(fin)
                               : `/api/files/${fin.id}/versions/${label}/raw?t=arch`;
      const vr = $(".v-restore", host);
      if (vr) vr.classList.toggle("hidden", label === null);  // §33: may be filtered out
    };
    show(null);
    $all(".vchip", host).forEach(b => b.onclick = () =>
      show(b.classList.contains("cur") ? null : b.dataset.label));
    const vrest = $(".v-restore", host);
    if (vrest) vrest.onclick = () => confirmDialog(
      `Replace the current file with <b>${esc(viewing)}</b>? The current one is
       kept as the next version — nothing is destroyed.`,
      async () => {
        try {
          await jget(`/api/files/${fin.id}/versions/${viewing}/restore`, "POST");
          if (msg) flash(msg, `${viewing} restored as current`);
          refresh(a);
        } catch (err) { if (msg) flash(msg, err.message, true); }
      }, "Restore");
    permFilter(host);   // §33: restore is a files.write action
  } catch { /* strip is best-effort: uploads keep working without it */ }
}

function wireUpload(holder, a, role, onDone, label = null) {
  if (!can("files.write")) return;   // §33: readers get no upload affordance
  const inp = document.createElement("input");
  inp.type = "file"; inp.accept = "image/*"; inp.className = "hidden";
  // the picker click must not bubble back into the trigger's handler
  inp.onclick = e => e.stopPropagation();
  inp.onchange = async () => {
    if (!inp.files.length) return;
    const fd = new FormData();
    fd.append("file", inp.files[0]); fd.append("role", role);
    try { await fetch(`/api/assets/${a.id}/files`, { method: "POST", body: fd, credentials: "same-origin" })
      .then(async r => { if (!r.ok) throw new ApiError(r.status, (await r.json()).detail); return r.json(); });
      if (onDone) await onDone(); }
    catch (err) { alert(err.message); }
    inp.value = "";
  };
  if (label) {
    // the holder is a container: render ONE labelled trigger, never a second
    // ambiguous affordance next to an existing button
    const btn = document.createElement("button");
    btn.className = "ghost up-btn"; btn.textContent = label;
    btn.onclick = () => inp.click();
    holder.append(btn);
  } else {
    // the holder IS the trigger (the arrow, the reference + box): clicking it
    // opens the picker, nothing extra is appended
    holder.onclick = () => inp.click();
  }
  holder.append(inp);
}

async function refresh(a) {
  S.assets = await api(`/api/subtabs/${S.subId}/assets`);
  renderAssets();
  const latest = S.assets.find(x => x.id === a.id);
  if (latest) { /* drawer is rebuilt on next open; list is authoritative */ }
}
function refresh0() { loadTabs(); }

async function nudge(a, dir) {
  const idx = S.assets.findIndex(x => x.id === a.id);
  const j = idx + dir;
  if (idx < 0 || j < 0 || j >= S.assets.length) return;
  const ids = S.assets.map(x => x.id);
  [ids[idx], ids[j]] = [ids[j], ids[idx]];
  await jget(`/api/subtabs/${S.subId}/assets/reorder`, "POST", { ids });
  await loadAssets();
}

function currentSub() {
  return S.tabs.find(t => t.id === S.tabId)?.subtabs.find(s => s.id === S.subId);
}

async function patch(fields, a, msg) {
  try {
    const r = await jget(`/api/assets/${a.id}`, "PATCH", fields);
    if (r.name) a.name = r.name;
    Object.assign(a, fields);
    flash(msg, "saved");
    // nav labels show tab names and done/total counts: refetch on those edits
    if ("name" in fields || "done" in fields) loadTabs();
  } catch (err) {
    const fe = err.fieldErrors?.();
    flash(msg, fe ? fe.map(e => e.message).join("; ") : err.message, true);
    if ("name" in fields) loadAssets();  // revert input to server truth
  }
}

function autoSave(input, field, a, msg, parse = v => v) {
  input.onblur = () => {
    const v = parse(input.value);
    if (JSON.stringify(v) === JSON.stringify(a[field])) return;
    patch({ [field]: v }, a, msg);
  };
}

/* --------------------------------------------------------------- toolbar */
$("#new-asset-form").onsubmit = async e => {
  e.preventDefault();
  const input = $("#new-asset-name");
  const name = input.value.trim();
  const local = localNameCheck(name);
  if (local) return void flashInline(local);
  try {
    const r = await jget(`/api/subtabs/${S.subId}/assets`, "POST", { name });
    input.value = "";
    S.expanded.add(r.id);
    await loadTabs();
  } catch (err) { flashInline(err.message); }
};
function flashInline(m) { $("#toolbar-info").textContent = m; setTimeout(loadAssets, 2200); }

/* --------------------------------------------------------------- helpers */
function el(html) { const t = document.createElement("template"); t.innerHTML = html.trim(); return t.content.firstElementChild; }
function fmtBytes(n) { return n > 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.round(n / 1024) + " KB"; }
function esc(s) { return s.replace(/[&<>]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c])); }
function escAttr(s) { return esc(s).replace(/"/g, "&quot;"); }

/* ------------------------------------------------------------------ boot */
async function boot() {
  S.meta = await api("/api/meta");
  applyInstanceName();   // §44: banner label works pre-login as well
  S.me = await api("/api/users/me").catch(() => null);   // §33 (null = anon)
  applyMe();
  $("#cred-set-pw").onclick = passwordDialog;
  $all(".screen-btn").forEach(b => b.onclick = () => showScreen(b.dataset.screen));
  { // Utilities dropdown: the six permanent screens live behind one button
    const umenu = $("#utilities-menu"), ubtn = $("#utilities-btn");
    const closeMenu = () => {
      umenu.classList.add("hidden");
      ubtn.setAttribute("aria-expanded", "false");
    };
    ubtn.onclick = e => {
      e.stopPropagation();
      const open = umenu.classList.toggle("hidden") === false;
      ubtn.setAttribute("aria-expanded", String(open));
    };
    document.addEventListener("click", e => {
      if (e.target instanceof Element && !e.target.closest(".util-wrap"))
        closeMenu();
    });
    document.addEventListener("keydown", e => {
      if (e.key === "Escape") closeMenu();
    });
    $all(".util-item").forEach(b => b.addEventListener("click", closeMenu));
  }
  showScreen("tabs");
  try {
    await loadTabs();
    $("#app-view").classList.remove("hidden");
  } catch (e) {
    if (e.status !== 401) throw e;
    $("#login-view").classList.remove("hidden");
  }
}

$("#login-form").addEventListener("submit", async e => {
  e.preventDefault();
  try {
    await jget("/api/login", "POST", { user: $("#user-input").value, password: $("#pass-input").value });
    $("#login-view").classList.add("hidden");
    await boot();
  } catch (err) {
    const out = $("#login-error"); out.textContent = err.message; out.classList.remove("hidden");
  }
});

$("#logout-btn").onclick = async () => {
  await jget("/api/logout", "POST").catch(() => {});
  location.reload();
};

// the tunnel can appear or be revoked while this tab sits on another
// screen; the banner polls the narrow read every 15 s
setInterval(() => { if (S.me) refreshRemoteBanner(); }, 15000);

boot();

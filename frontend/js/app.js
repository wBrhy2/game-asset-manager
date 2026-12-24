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
  drawerId: null,        // asset the drawer shows (the change poll re-renders it)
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
/* save an image file to disk under a readable name (the raw endpoint serves
   it inline, so the anchor's download attribute is what forces the save) */
function downloadFile(f, filename) {
  const a = document.createElement("a");
  a.href = rawUrl(f);
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
}
/* ---------------------------------------------------- editor choice (§65) */
const EDITOR_PAGES = {
  piskel: a => `/piskel-edit.html?asset=${encodeURIComponent(a.id)}`,
  pixelorama: a => `/pixelorama-edit.html?asset=${encodeURIComponent(a.id)}`,
  blockbench: a => `/blockbench-edit.html?asset=${encodeURIComponent(a.id)}`,
  libresprite: a => `/libresprite-edit.html?asset=${encodeURIComponent(a.id)}`,
};
const EDITOR_LABEL = { piskel: "Piskel", pixelorama: "Pixelorama",
                       blockbench: "Blockbench", libresprite: "LibreSprite" };
/* Which stored source format each editor reads natively. Anything else
   opens as a flattened PNG copy (§67): the wrapper converts on boot. */
const EDITOR_READS = { piskel: [".piskel"], pixelorama: [".pxo"],
                       blockbench: [".bbmodel"], libresprite: [".aseprite", ".ase"] };
const EDITOR_SAVES = { piskel: ".piskel", pixelorama: ".pxo",
                       blockbench: ".bbmodel", libresprite: ".aseprite" };
const editorPref = () => (S.me && S.me.prefs && S.me.prefs.editor) || "prompt";
const sourceExt = a => {
  const fin = (a.files || []).find(f => f.role === "final");
  const p = (a.source_path || (fin && fin.original_path) || "").toLowerCase();
  return p.slice(p.lastIndexOf("."));
};
const readsSource = (kind, a) =>
  !a.source_path || (EDITOR_READS[kind] || []).includes(sourceExt(a));

function launchEditor(kind, a) {
  window.open(EDITOR_PAGES[kind](a), "_blank");
}

function incompatibleModal(kind, a) {
  const ext = sourceExt(a);
  modal(`<h3>${EDITOR_LABEL[kind]} cannot open this file</h3>
    <img class="src-thumb" src="/api/assets/${a.id}/source.png" alt="">
    <p>The stored file is a <code>${esc(ext)}</code> document, and
    ${EDITOR_LABEL[kind]} cannot read that format.</p>
    <p class="dim">GAM can make a flattened PNG copy and open that instead.
    Saving from ${EDITOR_LABEL[kind]} then replaces it with a
    ${EDITOR_SAVES[kind] || "document"} (the old one joins the
    version trail).</p>
    <div class="row">
      <button id="ed-flat">Open the PNG copy</button>
      <button class="ghost" id="ed-cancel">Cancel</button>
    </div>`,
    m => {
      $("#ed-flat", m).onclick = () => { closeModal(); launchEditor(kind, a); };
      $("#ed-cancel", m).onclick = closeModal;
    });
}

function openEditor(a) {
  const pref = editorPref();
  if (pref !== "prompt") {
    if (pref === "blockbench") return launchEditor(pref, a);
    if (!readsSource(pref, a)) return incompatibleModal(pref, a);
    return launchEditor(pref, a);
  }
  const hasSource = !!a.source_path;
  modal(`<h3>Edit ${esc(a.name)}</h3>
    ${hasSource ? `<img class="src-thumb" src="/api/assets/${a.id}/source.png" alt="">` : ""}
    <p class="dim">Integrated editors open here, in this app.</p>
    <div class="row">
      <button id="ed-piskel">Piskel</button>
      <button id="ed-pixelorama">Pixelorama</button>
      <button id="ed-libresprite">LibreSprite</button>
      <button id="ed-blockbench">Blockbench (3D)</button>
    </div>
    <hr class="ed-sep">
    <p class="dim">Desktop tools work through a GAM plugin: install it once,
      then edit locally and save back.</p>
    <div class="row kinds">${[
        ["blender", "Blender"], ["gimp", "GIMP"], ["inkscape", "Inkscape"],
        ["krita", "Krita"], ["fontforge", "FontForge"], ["tiled", "Tiled"]
      ].map(([k, l]) =>
        `<button class="ghost" data-plugin="${k}">${l}</button>`).join(" ")}
    </div>
    <p class="dim">A plugin button opens its instruction page, with the
      download.</p>
    <div class="row">
      <button class="ghost" id="ed-cancel">Cancel</button>
    </div>`,
    m => {
      $("#ed-piskel", m).onclick = () => {
        closeModal();
        readsSource("piskel", a) ? launchEditor("piskel", a) : incompatibleModal("piskel", a);
      };
      $("#ed-pixelorama", m).onclick = () => {
        closeModal();
        readsSource("pixelorama", a) ? launchEditor("pixelorama", a) : incompatibleModal("pixelorama", a);
      };
      $("#ed-libresprite", m).onclick = () => {
        closeModal();
        readsSource("libresprite", a) ? launchEditor("libresprite", a) : incompatibleModal("libresprite", a);
      };
      // the Blockbench wrapper copes with foreign formats (it starts a new
      // project and says so), so there is no incompatible branch
      $("#ed-blockbench", m).onclick = () => { closeModal(); launchEditor("blockbench", a); };
      $all("[data-plugin]", m).forEach(b => b.onclick = () => {
        closeModal();
        if (window.GAMWiki) GAMWiki.open(`${b.dataset.plugin}-plugin`);
      });
      $("#ed-cancel", m).onclick = closeModal;
    });
}

/* -------------------------------------------------- checkouts (PLAN §66) */
/* One chip carries the whole advisory lock: "check out" when free, "🔒 name"
   while held. Clicking a held chip asks before cancelling it - any writer can
   cancel, the holder is only warned. The TTL frees abandoned checkouts. */
function checkoutChip(a) {
  const co = a.checkout;
  if (!co) {
    if (!can("files.write") || !canEditTab()) return null;
    const b = el(`<button class="chip lock-chip"
      title="hold this asset while you edit it (advisory)">check out</button>`);
    b.onclick = async () => {
      try { await jget(`/api/assets/${a.id}/checkout`, "POST"); }
      catch (err) { alert(err.message); }
      await loadTabs();
    };
    return b;
  }
  const mine = co.username === (S.me && S.me.username);
  const b = el(`<button class="chip lock-chip held"
    title="${escAttr(co.username)} checked this out - click to cancel">🔒 ${esc(co.username)}${mine ? " (you)" : ""}</button>`);
  b.onclick = () => confirmDialog(
    `Cancel the check-out on <b>${esc(a.name)}</b>? <b>${esc(co.username)}</b>
     may still be editing it.`,
    async () => { await jget(`/api/assets/${a.id}/checkout/release`, "POST"); await loadTabs(); },
    "Cancel check-out");
  return b;
}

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
/* Keep the selection valid after a re-read (a tab or subtab may be gone). */
function fixSelection() {
  if (!S.tabs.some(t => t.id === S.tabId)) {
    S.tabId = S.tabs[0]?.id ?? null;
    S.subId = null;
  }
  const tab = S.tabs.find(t => t.id === S.tabId);
  if (tab && !tab.subtabs.some(s => s.id === S.subId)) S.subId = tab.subtabs[0]?.id ?? null;
}

async function loadTabs(keep = true) {
  [S.tabs, S.counts] = await Promise.all([api("/api/tabs"), api("/api/counts")]);
  if (!keep) {
    S.tabId = null;
    S.subId = null;
  }
  fixSelection();
  renderNav();
  await loadAssets();
}

/* PLAN §66: live view. One opaque revision is polled; when it changed, the
 * view re-reads its data and re-renders ONLY what actually differs, so
 * another browser, an agent or an editor save appears without a manual
 * refresh. Skipped while a dialog is open, a field has focus, or the user
 * just interacted (an auto re-render must never eat a click). */
let lastRev = null;
let lastActivity = 0;
for (const ev of ["pointerdown", "keydown", "wheel", "touchstart"]) {
  document.addEventListener(ev, () => { lastActivity = Date.now(); },
    { capture: true, passive: true });
}

function revisionIdle() {
  if (document.hidden || !S.me) return false;
  if (!$("#modal-backdrop").classList.contains("hidden")) return false;
  const tag = document.activeElement && document.activeElement.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return false;
  return Date.now() - lastActivity > 1500;
}

async function pollRevision() {
  if (!revisionIdle()) return;
  let rev;
  try { rev = (await jget("/api/revision")).rev; } catch { return; }
  if (lastRev === null) { lastRev = rev; return; }
  if (rev === lastRev) return;
  lastRev = rev;
  try { await softRefresh(); } catch { /* the next poll retries */ }
}

async function softRefresh() {
  const drawerId = S.drawerId;
  const oldTabs = JSON.stringify(S.tabs);
  const oldCounts = JSON.stringify(S.counts);
  const oldAssets = JSON.stringify(S.assets);
  const oldDrawer = drawerId ? JSON.stringify(S.assets.find(x => x.id === drawerId)) : null;
  [S.tabs, S.counts] = await Promise.all([api("/api/tabs"), api("/api/counts")]);
  fixSelection();
  S.assets = S.subId ? await api(`/api/subtabs/${S.subId}/assets`) : [];
  const tabsChanged = JSON.stringify(S.tabs) !== oldTabs ||
                      JSON.stringify(S.counts) !== oldCounts;
  const assetsChanged = JSON.stringify(S.assets) !== oldAssets;
  if (tabsChanged) renderNav();
  if (assetsChanged) renderAssets();
  if (drawerId && !$("#drawer").classList.contains("hidden")) {
    const now = S.assets.find(x => x.id === drawerId);
    if (!now) closeModal();
    else if (JSON.stringify(now) !== oldDrawer) openDrawer(now);
  }
  if (tabsChanged || assetsChanged) {
    const info = $("#toolbar-info");
    if (info) {
      info.textContent = "updated from the server";
      setTimeout(() => {
        if (info.textContent === "updated from the server") info.textContent = "";
      }, 2500);
    }
  }
}

setInterval(pollRevision, 5000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) pollRevision(); });

/* --------------------------------------------------------------- screens */
function showScreen(name) {
  S.screen = name || "tabs";
  $("#screen-tabs").classList.toggle("hidden", S.screen !== "tabs");
  $all(".screen").forEach(s => s.classList.toggle("hidden", s.id !== "screen-" + S.screen));
  $all(".screen-btn").forEach(b => b.classList.toggle("active", b.dataset.screen === S.screen));
  $("#utilities-btn")?.classList.toggle("active",
    [...document.querySelectorAll("#utilities-menu .screen-btn")]
      .some(b => b.dataset.screen === S.screen));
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
  return `<span class="meter" title="${c.with_final}/${c.total} game art · ${pct}% px"><i style="width:${pct}%"></i></span>`;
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

/* ------------------------------------------------------ subtab sort (view) */
/* A display order for the subtab chips, remembered per browser. The stored
   order in the DB is untouched: "manual order" is the one everyone shares. */
const SUB_SORTS = {
  manual: () => 0,   // server order (sort_order); the sort is stable
  name: (a, b) => a.name.localeCompare(b.name),
  name_desc: (a, b) => b.name.localeCompare(a.name),
  assets: (a, b) => (b.asset_count || 0) - (a.asset_count || 0)
                    || a.name.localeCompare(b.name),
  kind: (a, b) => a.kind.localeCompare(b.kind) || a.name.localeCompare(b.name),
};
let subtabSort = localStorage.getItem("gam-subtab-sort") || "manual";

function renderSubNav() {
  const nav = $("#subtab-nav");
  nav.innerHTML = "";
  const tab = S.tabs.find(t => t.id === S.tabId);
  if (!tab) return;
  for (const s of [...tab.subtabs].sort(SUB_SORTS[subtabSort] || SUB_SORTS.manual)) {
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
$("#subtab-sort").value = subtabSort;
$("#subtab-sort").onchange = e => {
  subtabSort = e.target.value;
  localStorage.setItem("gam-subtab-sort", subtabSort);
  renderSubNav();
};
$("#refresh-btn").onclick = async () => {
  // re-read tabs/subtabs/counts and the current subtab's assets (e.g. after
  // another browser tab, an agent, or a Piskel save changed them)
  const btn = $("#refresh-btn");
  btn.disabled = true;
  btn.classList.add("spin");
  lastRev = null;   // the poll re-syncs from the refreshed state, no extra flash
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
          ? "" : `<span class="noart">no game art</span>`)}</div>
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
  const lock = checkoutChip(a);
  if (lock) $(".kind-chip", node).after(lock);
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
  S.drawerId = a.id;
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

/* files zone: game art slot + transform bar + refs grid [core of M2] */
function buildFilesZone(zone, a, msg = null) {
  zone.innerHTML = "";
  const files = a.files || [];
  const fin = files.find(f => f.role === "final");
  const refs = files.filter(f => f.role === "reference");

  /* ---- game art slot ---- */
  const sec = el(`<div class="fsec"><div class="fsec-title">game art
    <span class="spacer"></span>
    <button class="ghost v-ret" data-perm="files.write"
      title="version retention for this asset (override the global policy)">⚙ versions</button></div></div>`);
  $(".v-ret", sec).onclick = () => window.GAMRetention.openAssetDialog(a);
  /* the blank-editor entry lives next to the upload affordance, same size */
  const newArtBtn = () => {
    const b = el(`<button class="ghost newart" data-perm="files.write"
      title="open an image editor (blank when the asset has no files yet)">+ new</button>`);
    b.onclick = () => openEditor(a);
    return b;
  };
  const inner = sec;
  let bigThumb = null;
  const fmtOf = path => ((path || "").split(".").pop() || "").toLowerCase();
  if (fin) {
    const fmt = fmtOf(fin.original_path || a.source_path);
    const row = el(`<div class="frow">
      <img class="fthumb big" src="${rawUrl(fin)}" alt="">
      <div class="fmeta">${fin.width}×${fin.height} px · ${fmtBytes(fin.bytes)}
        ${fmt ? `· stored as <code>${esc(fmt)}</code>` : ""}<br>
        <label title="${fin.approved_by ? `approved by ${escAttr(fin.approved_by)}` : "mark approved (review permission)"}"><input type="checkbox" class="f-appr" ${fin.approved ? "checked" : ""}> <span class="f-appr-lbl">${fin.approved && fin.approved_by ? `approved (${esc(fin.approved_by)})` : "approved"}</span></label>
      </div>
      <div class="tools">
        ${["rot90", "rot270", "rot180", "mirrorH", "mirrorV"].map(op =>
          `<button class="ghost tx" data-perm="files.write" data-op="${op}" title="${op}">${TX_GLYPH[op]}</button>`).join("")}
        ${fin.original_path ? `<button class="ghost tx" data-perm="files.write" data-op="reset" title="reset from archived original">↺</button>` : ""}
        <button class="danger del" data-perm="files.delete" title="delete file (trashed)">✕</button>
        <button class="ghost psk" data-perm="files.write"
          title="edit in an image editor">✎</button>
        <button class="ghost rep" data-perm="files.write" title="upload asset (replaces the game art, previous version archived)">⇪</button>
        <button class="ghost dl" title="download game art">⤓</button>
      </div></div>`);
    bigThumb = $(".fthumb", row);
    wireUpload($(".rep", row), a, "final", () => refresh(a));
    $(".dl", row).onclick = () => downloadFile(fin, `${a.name}.${fin.ext || "png"}`);
    $(".tools", row).appendChild(newArtBtn());
    $(".psk", row).onclick = () => openEditor(a);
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
    $(".del", row).onclick = () => confirmDialog("Move this game art file (and archived original) to <code>.deleted/</code>?",
      async () => { await jget(`/api/files/${fin.id}`, "DELETE"); refresh(a); });
    $all(".tx", row).forEach(btn => btn.onclick = async () => {
      try { await jget(`/api/files/${fin.id}/transform`, "POST", { op: btn.dataset.op }); if (msg) flash(msg, "transformed"); refresh(a); }
      catch (err) { if (msg) flash(msg, err.message, true); }
    });
    inner.appendChild(row);
  } else {
    const up = el(`<div class="frow"></div>`);
    wireUpload(up, a, "final", () => refresh(a), "⇪ upload asset");
    up.appendChild(newArtBtn());
    if (a.source_path) {
      const src = el(`<div class="src-only">
        <img class="src-thumb" src="/api/assets/${a.id}/source.png" alt="">
        <span class="dim">stored as <code>${esc(sourceExt(a).replace(".", ""))}</code></span></div>`);
      const psk = el(`<button class="ghost psk" data-perm="files.write"
        title="edit the stored document">✎ edit</button>`);
      psk.onclick = () => openEditor(a);
      src.appendChild(psk);
      up.appendChild(src);
    } else {
      up.prepend(el(`<span class="noart">no game art yet</span>`));
    }
    inner.appendChild(up);
  }
  /* version archives strip (PLAN §31/§68): every superseded save survives as
     a -vN sibling, source-only ones included. Rendered with or without game
     art; select one to preview it, restore it or trash it. */
  const vsec = el(`<div class="vstrip hidden"></div>`);
  inner.appendChild(vsec);
  loadVersionStrip(vsec, a, fin, bigThumb, msg);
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
        <button class="ghost dl-r" title="download">⤓</button>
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
    $(".dl-r", cell).onclick = () => downloadFile(rf, `${a.name}-ref-${rf.ordinal}.${rf.ext || "png"}`);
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

/* version archives (PLAN §31/§68): every save that superseded content left
   the old bytes behind as <name>-vN.* siblings. The strip cycles the big
   preview through them, "use as current" restores one (which archives
   today's content as the next vN) and "trash" moves exactly one to
   .deleted/. Numbers are max+1, never renumbered. Disk-only, the DB row
   never moves. */
async function loadVersionStrip(host, a, fin, img, msg) {
  try {
    const vs = await api(`/api/assets/${a.id}/versions`);
    if (!vs.length) return;
    const holds = v => [v.has_final ? "game art" : "", v.source_path ? "document" : ""]
      .filter(Boolean).join(" + ") || "archive";
    const vfmt = v => {
      const x = ((v.original_path || v.source_path || "").split(".").pop() || "").toLowerCase();
      return x && x !== "png" ? ` · ${esc(x)}` : "";
    };
    host.innerHTML = `<span class="dim">versions:</span>
      <button class="ghost vchip cur" title="the current file">current</button>` +
      vs.map(v => `<button class="ghost vchip" data-label="${esc(v.label)}"
        title="${esc(v.label)} · ${esc(holds(v))} · ${fmtBytes(v.bytes || 0)}">${esc(v.label)}${vfmt(v)}</button>`).join("") +
      ` <button class="ghost v-restore hidden" data-perm="files.write">⟲ use as current</button>
        <button class="ghost danger v-del hidden" data-perm="files.delete">✕ trash</button>
        <button class="ghost v-manage" title="every version as a thumbnail">⊞ manage</button>`;
    host.classList.remove("hidden");
    let viewing = null;
    const show = label => {
      viewing = label;
      $all(".vchip", host).forEach(b =>
        b.classList.toggle("on", label === null ? b.classList.contains("cur")
                                               : b.dataset.label === label));
      if (img) {
        img.src = label === null ? rawUrl(fin)
          : `/api/assets/${a.id}/versions/${label}/raw?t=arch`;
      }
      const on = label !== null;
      // the per-version actions also respect the account's keys (§33)
      $(".v-restore", host)?.classList.toggle("hidden", !on || !can("files.write"));
      $(".v-del", host)?.classList.toggle("hidden", !on || !can("files.delete"));
    };
    show(null);
    $all(".vchip", host).forEach(b => b.onclick = () =>
      show(b.classList.contains("cur") ? null : b.dataset.label));
    const vrest = $(".v-restore", host);
    if (vrest) vrest.onclick = () => confirmDialog(
      `Make <b>${esc(viewing)}</b> current again? The current content is
       kept as the next version - nothing is destroyed.`,
      async () => {
        try {
          await jget(`/api/assets/${a.id}/versions/${viewing}/restore`, "POST");
          if (msg) flash(msg, `${viewing} restored as current`);
          refresh(a);
        } catch (err) { if (msg) flash(msg, err.message, true); }
      }, "Restore");
    const vdel = $(".v-del", host);
    if (vdel) vdel.onclick = () => {
      const v = vs.find(x => x.label === viewing) || {};
      const what = [v.has_final ? "game art" : "", v.source_path ? "source" : ""]
        .filter(Boolean).join(" + ") || "archive";
      confirmDialog(
        `Move <b>${esc(viewing)}</b> (${esc(what)}) to <code>.deleted/</code>?
         The trail is not renumbered: the next save continues after the highest number.`,
        async () => {
          try {
            await jget(`/api/assets/${a.id}/versions/${viewing}`, "DELETE");
            if (msg) flash(msg, `${viewing} trashed`);
            refresh(a);
          } catch (err) { if (msg) flash(msg, err.message, true); }
        }, "Trash");
    };
    const vman = $(".v-manage", host);
    if (vman) vman.onclick = () => versionsManager(a, msg);
    permFilter(host);   // §33: restore is a files.write, trash a files.delete
  } catch { /* strip is best-effort: uploads keep working without it */ }
}

/* the versions manager (PLAN §75): every archive as a thumbnail card, so a
   long trail can be scanned, restored or trashed in bulk instead of
   cycling one big preview. Disk-only, like the strip: the DB row never
   moves and the current content is not in the list. */
async function versionsManager(a, msg) {
  let vs;
  try { vs = await api(`/api/assets/${a.id}/versions`); }
  catch (err) { if (msg) flash(msg, err.message, true); return; }
  const holds = v => [v.has_final ? "game art" : "", v.source_path ? "document" : ""]
    .filter(Boolean).join(" + ") || "archive";
  const when = v => v.mtime ? new Date(v.mtime * 1000).toLocaleString() : "";
  modal(`<h3>${esc(a.name)} - archived versions</h3>
    <p class="dim">${vs.length
      ? `${vs.length} archive(s) on disk. Restore makes one current again (today's content becomes the next version, nothing is lost). Trash moves the selected ones to <code>.deleted/</code>; numbers are never reused.`
      : "No archived versions yet - every save that replaced content leaves one here."}</p>
    <div class="vmgrid">${vs.map(v => `<div class="vmcard" data-label="${esc(v.label)}">
        <input type="checkbox" class="vm-pick" value="${esc(v.label)}" title="select ${esc(v.label)}">
        <a href="/api/assets/${a.id}/versions/${esc(v.label)}/raw?t=arch" target="_blank" title="open the full image">
          <img loading="lazy" src="/api/assets/${a.id}/versions/${esc(v.label)}/raw?t=arch" alt="${esc(v.label)}"></a>
        <div class="vmmeta"><b>${esc(v.label)}</b> · ${esc(holds(v))}<br>
          <span class="dim">${fmtBytes(v.bytes || 0)} · ${esc(when(v))}</span></div>
        <button class="ghost vm-restore" data-perm="files.write">⟲ restore</button>
      </div>`).join("")}</div>
    <div class="row" style="margin-top:10px">
      <button class="ghost" id="vm-all">select all</button>
      <button class="danger" id="vm-trash" data-perm="files.delete" disabled>✕ trash selected</button>
      <button class="ghost" id="vm-close">Close</button>
    </div>`, m => {
      const picks = () => [...m.querySelectorAll(".vm-pick:checked")].map(x => x.value);
      const trash = $("#vm-trash", m);
      const sync = () => {
        const n = picks().length;
        trash.disabled = !n;
        trash.textContent = n ? `✕ trash selected (${n})` : "✕ trash selected";
      };
      m.querySelectorAll(".vm-pick").forEach(x => x.onchange = sync);
      $("#vm-all", m).onclick = () => {
        const boxes = [...m.querySelectorAll(".vm-pick")];
        const want = boxes.some(b => !b.checked);
        boxes.forEach(b => { b.checked = want; });
        sync();
      };
      m.querySelectorAll(".vm-restore").forEach(btn => btn.onclick = () => {
        const label = btn.closest(".vmcard").dataset.label;
        confirmDialog(`Make <b>${esc(label)}</b> current again? The current content
          is kept as the next version - nothing is destroyed.`, async () => {
          try {
            await jget(`/api/assets/${a.id}/versions/${label}/restore`, "POST");
            closeModal();
            if (msg) flash(msg, `${label} restored as current`);
            refresh(a);
          } catch (err) { if (msg) flash(msg, err.message, true); }
        }, "Restore");
      });
      trash.onclick = () => {
        const labels = picks();
        if (!labels.length) return;
        confirmDialog(`Move <b>${labels.length}</b> version(s)
          (${labels.map(esc).join(", ")}) to <code>.deleted/</code>?
          The trail is not renumbered.`, async () => {
          try {
            await jget(`/api/assets/${a.id}/versions`, "DELETE", { labels });
            if (msg) flash(msg, `${labels.join(", ")} trashed`);
            closeModal();
            refresh(a);
          } catch (err) { if (msg) flash(msg, err.message, true); }
        }, "Trash");
      };
      $("#vm-close", m).onclick = closeModal;
    }, { wide: true });
}

function wireUpload(holder, a, role, onDone, label = null) {
  if (!can("files.write")) return;   // §33: readers get no upload affordance
  const inp = document.createElement("input");
  inp.type = "file";
  /* The final slot holds one content: an image OR an editor document
     (§70/§76 - fonts, audio, Piskel/.pxo/.kra/.blend/... all flatten to a
     PNG working copy server-side). References stay images. */
  inp.accept = role === "final"
    ? "image/*,.piskel,.pxo,.kra,.blend,.aseprite,.ase,.bbmodel,.xcf,.svg,"
      + ".tmx,.tsx,.tmj,.tsj,.sfd,.ttf,.otf,.woff,.woff2,.wav,.ogg,.mp3,.flac"
    : "image/*";
  inp.className = "hidden";
  // the picker click must not bubble back into the trigger's handler
  inp.onclick = e => e.stopPropagation();
  inp.onchange = async () => {
    if (!inp.files.length) return;
    const picked = inp.files[0];
    const fd = new FormData();
    fd.append("role", role);
    if ((picked.type || "").startsWith("image/") || role !== "final") {
      fd.append("file", picked);
    } else {
      // a document is the content: the server keeps it and derives the PNG
      fd.append("source_file", picked);
    }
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

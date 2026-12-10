"use strict";
/* GAMTheme: dark / light / custom interface colours.
   Preference lives in THIS BROWSER only (localStorage), not in the DB.
   Loaded from <head> so the theme applies before first paint.
   Modes: dark   = :root defaults in style.css
          light  = [data-theme="light"] override block
          custom = dark base + inline per-var overrides (Settings pickers) */
window.GAMTheme = (() => {
  const VARS = [
    ["--bg", "page background"],
    ["--panel", "panels, cards & top bar"],
    ["--panel2", "active / hover fills"],
    ["--panel3", "capability cards"],
    ["--border", "borders"],
    ["--text", "main text"],
    ["--dim", "secondary text"],
    ["--accent", "accent (buttons & highlights)"],
    ["--ok", "success / progress"],
    ["--err", "errors"],
    ["--warn", "warnings / running jobs"],
    ["--field", "input backgrounds"],
    ["--inset", "image wells & log"],
    ["--btn-text", "text on accent buttons"],
  ];
  const KEY = "gam-theme", CKEY = "gam-theme-colors";
  const root = document.documentElement;

  /* Capture the dark defaults BEFORE any override is applied. */
  const css = getComputedStyle(root);
  const DEFAULTS = Object.fromEntries(VARS.map(([v]) => [v, css.getPropertyValue(v).trim()]));

  function mode() {
    const m = localStorage.getItem(KEY);
    return m === "light" || m === "custom" ? m : "dark";
  }
  function colors() {
    try { return JSON.parse(localStorage.getItem(CKEY) || "{}"); } catch { return {}; }
  }
  function apply() {
    const m = mode(), c = colors();
    root.removeAttribute("data-theme");
    for (const [v] of VARS) root.style.removeProperty(v);
    if (m !== "dark") root.dataset.theme = m;
    if (m === "custom")
      for (const [v] of VARS) if (c[v]) root.style.setProperty(v, c[v]);
  }

  function setMode(m) { localStorage.setItem(KEY, m); apply(); }
  function setColor(name, val) {
    const c = colors(); c[name] = val;
    localStorage.setItem(CKEY, JSON.stringify(c)); apply();
  }
  function resetColors() { localStorage.removeItem(CKEY); apply(); }

  apply();
  return { VARS, DEFAULTS, mode, colors, setMode, setColor, resetColors };
})();

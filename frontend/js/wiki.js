"use strict";
/* GAMWiki: the built-in manual screen. Markdown pages live in
   frontend/wiki/ (index.json orders them) and are served statically.
   Rendering uses the vendored marked parser (js/marked.min.js). Links
   ending in .md switch pages inside the reader. */
window.SCREENS = window.SCREENS || {};
window.GAMWiki = (() => {
  let INDEX = null;      // parsed wiki/index.json
  let current = null;    // slug
  const mdCache = new Map();

  const flat = () => INDEX.flatMap(g => g.pages);

  async function loadIndex() {
    if (INDEX) return INDEX;
    const res = await fetch("wiki/index.json", { credentials: "same-origin" });
    if (!res.ok) throw new Error("wiki index -> HTTP " + res.status);
    INDEX = await res.json();
    return INDEX;
  }

  async function loadPage(p) {
    if (mdCache.has(p.slug)) return mdCache.get(p.slug);
    const res = await fetch("wiki/" + p.file, { credentials: "same-origin" });
    if (!res.ok) throw new Error(p.file + " -> HTTP " + res.status);
    const md = await res.text();
    mdCache.set(p.slug, md);
    return md;
  }

  async function renderScreen(container) {
    container.innerHTML = "";
    let nav, body;
    const wrap = el(`<div class="wiki-wrap"><nav class="wiki-nav card"></nav>
      <div><article class="wiki-body card"></article>
      <div class="wiki-foot row"></div></div></div>`);
    nav = $(".wiki-nav", wrap); body = $(".wiki-body", wrap);
    const foot = $(".wiki-foot", wrap);
    container.appendChild(wrap);

    try { await loadIndex(); }
    catch (e) { body.innerHTML = `<p class="error">Manual unavailable: ${esc(e.message)}</p>`; return; }

    const pages = flat();
    if (!current || !pages.some(p => p.slug === current)) {
      const saved = localStorage.getItem("gam-wiki-page");
      current = pages.some(p => p.slug === saved) ? saved : pages[0].slug;
    }

    nav.innerHTML = "";
    for (const group of INDEX) {
      nav.appendChild(el(`<div class="wiki-group">${esc(group.group)}</div>`));
      for (const p of group.pages) {
        const b = el(`<button class="wiki-page" data-slug="${escAttr(p.slug)}">${esc(p.title)}</button>`);
        b.onclick = () => show(p.slug);
        nav.appendChild(b);
      }
    }

    async function show(slug) {
      current = slug;
      localStorage.setItem("gam-wiki-page", slug);
      $all(".wiki-page", nav).forEach(b =>
        b.classList.toggle("active", b.dataset.slug === slug));
      const p = pages.find(x => x.slug === slug);
      body.innerHTML = `<p class="dim">Loading ${esc(p.title)}…</p>`;
      foot.innerHTML = "";
      try {
        const md = await loadPage(p);
        body.innerHTML = marked.parse(md);
        // relative image srcs are written for the repo layout (the page
        // lives in frontend/wiki/), so prefix them for the served tree;
        // absolute and external sources pass through untouched
        $all("img[src]", body).forEach(im => {
          const src = im.getAttribute("src") || "";
          if (!/^(https?:|\/|data:)/i.test(src)) {
            im.setAttribute("src", "wiki/" + src.replace(/^\.\//, ""));
          }
        });
        // in-page links: .md targets switch pages; external links open a tab
        $all("a[href]", body).forEach(a => {
          const href = a.getAttribute("href") || "";
          if (href.endsWith(".md")) {
            a.onclick = ev => { ev.preventDefault(); show(href.slice(0, -3)); };
          } else if (/^https?:/i.test(href)) {
            a.target = "_blank"; a.rel = "noopener";
          }
        });
        const i = pages.indexOf(p);
        if (i > 0)
          foot.appendChild(el(`<button class="ghost" dir="-1">← ${esc(pages[i - 1].title)}</button>`))
            .onclick = () => show(pages[i - 1].slug);
        if (i < pages.length - 1)
          foot.appendChild(el(`<button class="ghost" dir="1">${esc(pages[i + 1].title)} →</button>`))
            .onclick = () => show(pages[i + 1].slug);
      } catch (e) {
        body.innerHTML = `<p class="error">${esc(e.message)}</p>`;
      }
    }
    show(current);
  }

  window.SCREENS.wiki = { el: "#screen-wiki", render: renderScreen };

  /* Deep link from elsewhere in the app (the editor chooser's plugin
     buttons): select a page and show the Manual screen. */
  function open(slug) {
    current = slug;
    localStorage.setItem("gam-wiki-page", slug);
    showScreen("wiki");
  }

  return { renderScreen, open };
})();

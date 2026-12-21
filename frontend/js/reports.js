"use strict";
/* GAMReports: the Completion report screen (PLAN §54). One read-only
 * aggregate over GET /api/reports/completion: current review completion by
 * tab/subtab/type, and - once a date range is picked - decision history
 * (gained/lost/net/rate), a per-bucket series and an as-of snapshot.
 * Everything is aggregated server-side; this file only pivots the rows. */
window.SCREENS = window.SCREENS || {};
window.GAMReports = (() => {
  const MEASURE_LABEL = { asset: "Assets", file: "Files", capability: "Capabilities" };
  const DIM_LABEL = { tab: "Tab", subtab: "Subtab", type: "Type", person: "Person" };
  const ROLES = ["final", "preview", "reference"];
  const state = {
    group: ["tab", "subtab", "type"],
    measures: ["asset", "file", "capability"],
    tab: "", subtab: "", type: "", person: "",
    preset: "", since: "", until: "", backfill: "include",
  };
  let types = null;          // capability types, fetched once
  let peopleSel = null;      // repopulated from each response
  let seq = 0;               // stale-response guard

  const pad = n => String(n).padStart(2, "0");
  const isoDate = d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;

  function range() {
    if (state.preset === "custom")
      return { since: state.since || undefined, until: state.until || undefined };
    if (!state.preset) return {};
    const days = parseInt(state.preset, 10);
    const until = new Date();
    const since = new Date(until.getTime() - (days - 1) * 86400000);
    return { since: isoDate(since), until: isoDate(until) };
  }

  function typeParams() {
    if (!state.type) return {};
    if (state.type.startsWith("cap:")) return { type_id: state.type.slice(4) };
    return { role: state.type.slice(5) };
  }

  async function loadTypes() {
    if (types) return types;
    try { types = await api("/api/capability-types?include_owned=true"); }
    catch { types = []; }
    return types;
  }

  /* ------------------------------------------------------------ widgets */
  function field(label, node) {
    const l = document.createElement("label");
    l.className = "rep-field";
    const s = document.createElement("span");
    s.className = "dim";
    s.textContent = label;
    l.append(s, node);
    return l;
  }

  function select(options, value, onchange) {
    const s = document.createElement("select");
    for (const [v, text] of options) {
      const o = document.createElement("option");
      o.value = v;
      o.textContent = text;
      s.append(o);
    }
    s.value = value;
    s.onchange = () => onchange(s.value);
    return s;
  }

  function check(text, on, onchange) {
    const l = document.createElement("label");
    l.className = "rep-check";
    const i = document.createElement("input");
    i.type = "checkbox";
    i.checked = on;
    i.onchange = () => onchange(i.checked, i);
    l.append(i, document.createTextNode(" " + text));
    return l;
  }

  function toggle(list, key, on) {
    const i = list.indexOf(key);
    if (on && i < 0) list.push(key);
    if (!on && i >= 0) list.splice(i, 1);
    if (!list.length) { list.push(key); return false; }   // refused: keep one
    return true;
  }

  /* ------------------------------------------------------------ filters */
  async function buildFilters(host) {
    const box = document.createElement("div");
    box.className = "rep-filter-rows";
    // host is used only for the Period re-render below; the caller mounts
    // the returned node (see renderScreen).

    const tabOpts = [["", "All tabs"],
      ...(S.tabs || []).map(t => [t.id, t.name])];
    const tabSel = select(tabOpts, state.tab, v => {
      state.tab = v; state.subtab = ""; renderScreen(host);
    });
    const subOpts = [["", "All subtabs"]];
    const tab = (S.tabs || []).find(t => t.id === state.tab);
    for (const s of (tab?.subtabs || [])) subOpts.push([s.id, s.name]);
    const subSel = select(subOpts, state.subtab, v => { state.subtab = v; refresh(); });

    await loadTypes();
    const typeOpts = [["", "All types"],
      ...ROLES.map(r => ["role:" + r, "file role: " + r]),
      ...(types || []).map(t => ["cap:" + t.id, "type: " + t.name])];
    const typeSel = select(typeOpts, state.type, v => { state.type = v; refresh(); });

    peopleSel = select([["", "Anyone"]], state.person, v => { state.person = v; refresh(); });

    const presetSel = select([["", "All time"], ["7", "Last 7 days"],
      ["30", "Last 30 days"], ["90", "Last 90 days"], ["custom", "Custom range"]],
      state.preset, v => { state.preset = v; renderScreen(host); });

    const row1 = el(`<div class="row rep-row"></div>`);
    row1.append(field("Tab", tabSel), field("Subtab", subSel),
                field("Type", typeSel), field("Person", peopleSel),
                field("Period", presetSel));
    box.append(row1);

    if (state.preset === "custom") {
      const since = document.createElement("input");
      since.type = "date"; since.value = state.since;
      since.onchange = () => { state.since = since.value; refresh(); };
      const until = document.createElement("input");
      until.type = "date"; until.value = state.until;
      until.onchange = () => { state.until = until.value; refresh(); };
      const custom = el(`<div class="row rep-row"></div>`);
      custom.append(field("From", since), field("To", until));
      box.append(custom);
    }
    if (state.preset) {
      const back = select([["include", "History: include backfill"],
        ["exclude", "History: real decisions only"],
        ["only", "History: backfill only"]],
        state.backfill, v => { state.backfill = v; refresh(); });
      const rowB = el(`<div class="row rep-row"></div>`);
      rowB.append(field("History", back));
      box.append(rowB);
    }

    const measureRow = el(`<div class="row rep-row"></div>`);
    for (const m of Object.keys(MEASURE_LABEL))
      measureRow.append(check(MEASURE_LABEL[m], state.measures.includes(m),
        (on, inp) => { if (!toggle(state.measures, m, on)) inp.checked = true; refresh(); }));
    const groupRow = el(`<div class="row rep-row"></div>`);
    for (const k of Object.keys(DIM_LABEL))
      groupRow.append(check("Group by " + DIM_LABEL[k], state.group.includes(k),
        (on, inp) => { if (!toggle(state.group, k, on)) inp.checked = true; refresh(); }));
    box.append(measureRow, groupRow);
    return box;
  }

  /* ------------------------------------------------------------- output */
  function dimText(key, id, value) {
    if (key === "person") return value || "(unassigned)";
    return value || "(deleted)";
  }

  function summaryCard(data) {
    const card = el(`<div class="card rep-summary"></div>`);
    const chips = el(`<div class="row rep-chips"></div>`);
    for (const m of data.measures) {
      const s = data.summary[m];
      const chip = el(`<span class="rep-chip"></span>`);
      const pct = s.pct === null ? "-" : s.pct + "%";
      chip.textContent = `${MEASURE_LABEL[m]} ${s.done}/${s.total} (${pct})`;
      if (data.as_of) chip.textContent +=
        ` · +${s.gained} / -${s.lost} (${s.rate === null ? "-" : s.rate + "%"})`;
      chips.append(chip);
    }
    card.append(chips);
    if (data.truncated) {
      const n = el(`<p class="dim"></p>`);
      n.textContent = "Too many groups - showing the first 500. Narrow with the filters.";
      card.append(n);
    }
    return card;
  }

  function table(data) {
    const hist = !!data.as_of;
    const head = [...data.group_by.map(k => DIM_LABEL[k]), "Measure",
                  "Total", "Done", "%"];
    if (hist) head.push("Gained", "Lost", "Net", "Rate");
    const t = el(`<table class="grid rep-table"><thead><tr></tr></thead>
                  <tbody></tbody></table>`);
    const trh = $("tr", t);
    for (const h of head) {
      const th = document.createElement("th");
      th.textContent = h;
      trh.append(th);
    }
    const body = $("tbody", t);
    for (const r of data.rows) {
      const tr = document.createElement("tr");
      for (const k of data.group_by) {
        const td = document.createElement("td");
        td.textContent = dimText(k, r[k + "_id"], r[k]);
        if (!r[k]) td.className = "dim";
        tr.append(td);
      }
      for (const v of [MEASURE_LABEL[r.measure], r.total, r.done,
                       r.pct === null ? "-" : r.pct + "%"]) {
        const td = document.createElement("td");
        td.textContent = v;
        tr.append(td);
      }
      if (hist) {
        for (const v of [r.gained, r.lost, (r.net > 0 ? "+" : "") + r.net,
                         r.rate === null ? "-" : r.rate + "%"]) {
          const td = document.createElement("td");
          td.textContent = v;
          tr.append(td);
        }
      }
      body.append(tr);
    }
    if (!data.rows.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = head.length;
      td.className = "dim";
      td.textContent = "Nothing matches these filters.";
      tr.append(td);
      body.append(tr);
    }
    return t;
  }

  function seriesTable(data) {
    const card = el(`<div class="card"></div>`);
    card.append(el(`<h3>Progress over time</h3>`));
    const t = el(`<table class="grid"><thead><tr><th>Bucket</th></tr></thead>
                  <tbody></tbody></table>`);
    for (const m of data.measures) {
      const th = document.createElement("th");
      th.textContent = MEASURE_LABEL[m] + " (+/- net, rate, cumulative)";
      $("tr", t).append(th);
    }
    for (const b of (data.series || [])) {
      const tr = document.createElement("tr");
      const day = document.createElement("td");
      day.textContent = b.bucket;
      tr.append(day);
      for (const m of data.measures) {
        const v = b[m] || { gained: 0, lost: 0, net: 0, rate: null, cumulative: 0 };
        const td = document.createElement("td");
        td.textContent = `+${v.gained} / -${v.lost} · net ${v.net > 0 ? "+" : ""}${v.net}` +
          ` · ${v.rate === null ? "-" : v.rate + "%"} · cum ${v.cumulative}`;
        tr.append(td);
      }
      $("tbody", t).append(tr);
    }
    if (!data.series || !data.series.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = data.measures.length + 1;
      td.className = "dim";
      td.textContent = "No recorded decisions in this range.";
      tr.append(td);
      $("tbody", t).append(tr);
    }
    card.append(t);
    return card;
  }

  function asofCard(data) {
    const card = el(`<div class="card"></div>`);
    card.append(el(`<h3>As of ${data.as_of.at}</h3>`));
    const p = el(`<p class="dim"></p>`);
    p.textContent = data.measures.map(m => {
      const s = data.as_of.summary[m];
      const pct = s.pct === null ? "-" : s.pct + "%";
      return `${MEASURE_LABEL[m]} ${s.done}/${s.total} (${pct})`;
    }).join("   ");
    card.append(p);
    card.append(table({ ...data, rows: data.as_of.rows, as_of: null }));
    return card;
  }

  function renderOut(out, data) {
    out.innerHTML = "";
    out.append(summaryCard(data), table(data));
    if (data.series) out.append(seriesTable(data));
    if (data.as_of) out.append(asofCard(data));
  }

  function syncPeople(data) {
    if (!peopleSel) return;
    const keep = state.person;
    peopleSel.innerHTML = "";
    const all = document.createElement("option");
    all.value = "";
    all.textContent = "Anyone";
    peopleSel.append(all);
    for (const p of (data.people || [])) {
      const o = document.createElement("option");
      o.value = p;
      o.textContent = p;
      peopleSel.append(o);
    }
    peopleSel.value = (data.people || []).includes(keep) ? keep : "";
    if (peopleSel.value !== keep) state.person = "";
  }

  /* -------------------------------------------------------------- fetch */
  async function refresh() {
    const out = $("#rep-out");
    if (!out) return;
    const q = new URLSearchParams();
    q.set("group_by", state.group.join(","));
    q.set("measure", state.measures.join(","));
    if (state.tab) q.set("tab_id", state.tab);
    if (state.subtab) q.set("subtab_id", state.subtab);
    if (state.person) q.set("person", state.person);
    for (const [k, v] of Object.entries(typeParams())) q.set(k, v);
    const r = range();
    for (const [k, v] of Object.entries(r)) if (v) q.set(k, v);
    if (r.since || r.until) q.set("backfill", state.backfill);
    const mine = ++seq;
    let data;
    try {
      data = await api("/api/reports/completion?" + q.toString());
    } catch (e) {
      if (mine !== seq) return;
      out.innerHTML = "";
      const p = el(`<p class="error"></p>`);
      p.textContent = e.message;
      out.append(p);
      return;
    }
    if (mine !== seq) return;
    renderOut(out, data);
    syncPeople(data);
  }

  let rendering = Promise.resolve();
  function renderScreen(host) {
    // one pass at a time: the Period select re-enters here, and an
    // un-awaited buildFilters used to mount a second #rep-out inside a
    // detached card while refresh() kept painting the stale one
    rendering = rendering.then(async () => {
      host.innerHTML = "";
      const head = el(`<div class="row rep-head"></div>`);
      const h = el(`<h2>Completion reports</h2>`);
      const hint = el(`<span class="dim">approval counts across assets, files and capabilities</span>`);
      head.append(h, hint);
      host.append(head);
      const filters = el(`<div class="card rep-filters"></div>`);
      host.append(filters);
      const out = el(`<div id="rep-out"></div>`);
      host.append(out);
      filters.append(await buildFilters(host));
      await refresh();
    }).catch(() => { /* a later render wins; stale DOM is cleared by it */ });
    return rendering;
  }

  window.SCREENS.reports = { el: "#screen-reports", render: renderScreen };
  return { renderScreen, refresh };
})();

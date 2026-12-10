"use strict";
/* GAMJobs: queue monitor screen + per-scope batch script render. */
window.SCREENS = window.SCREENS || {};
window.GAMJobs = (() => {
  let timer = null;

  async function renderScreen(container) {
    clearInterval(timer);
    container.innerHTML = "";
    const head = el(`<div class="screen-head"><h2>Jobs</h2>
      <span class="spacer"></span>
      <button id="render-here" class="ghost" title="queue every godot script in the current subtab">▶ render scripts in this subtab</button></div>`);
    const table = el(`<table class="grid"><thead><tr>
      <th>kind</th><th>status</th><th>attempts</th><th>exit</th><th>created</th><th></th>
      </tr></thead><tbody></tbody></table>`);
    const log = el(`<pre id="job-log" class="job-log hidden"></pre>`);
    container.append(head, table, log);

    const renderBtn = $("#render-here", container);
    if (renderBtn && !(can("run.godot") || can("run.python")))
      renderBtn.remove();     // §33: batch render needs a run key
    if (renderBtn) renderBtn.onclick = async () => {
      if (!S.subId) return;
      const r = await jget("/api/jobs/render", "POST", { subtab_ids: [S.subId] })
        .catch(e => alert(e.message));
      if (r) { $("#render-here", container).textContent = `queued ${r.count}`; refresh(); }
    };

    async function refresh() {
      if (!container.isConnected) { clearInterval(timer); return; }
      const rows = await api("/api/jobs?limit=50").catch(() => []);
      const tb = $("tbody", container);
      tb.innerHTML = "";
      for (const j of rows) {
        const tr = document.createElement("tr");
        tr.className = "job-" + j.status;
        tr.innerHTML = `<td>${j.kind}</td><td>${j.status}${j.cancel_requested ? " (cancelling)" : ""}</td>
          <td>${j.attempts}</td><td>${j.exit_code ?? ""}</td>
          <td class="dim">${(j.created_at || "").slice(0, 19)}</td>
          <td class="row">
            ${["queued", "claimed", "running"].includes(j.status)
              ? `<button class="ghost cancel">cancel</button>` : ""}
            <button class="ghost view">log</button></td>`;
        $(".view", tr).onclick = async () => {
          const full = await api(`/api/jobs/${j.id}`);
          const pre = $("#job-log", container);
          pre.classList.remove("hidden");
          pre.textContent = `# ${full.id}  ${full.kind}  ${full.status}\n`
            + `payload: ${JSON.stringify(full.payload)}\nresult: ${JSON.stringify(full.result)}\n`
            + `--- log ---\n${full.log || "(empty)"}`;
        };
        const c = $(".cancel", tr);
        if (c && !(can("run.godot") || can("run.python") || can("export.run")))
          c.remove();   // §33: only people who queue jobs may cancel them
        if (c && c.isConnected) c.onclick = () => jget(`/api/jobs/${j.id}/cancel`, "POST").then(refresh);
        tb.appendChild(tr);
      }
    }
    refresh();
    timer = setInterval(refresh, 3000);
  }

  window.SCREENS.jobs = { el: "#screen-jobs", render: renderScreen };
  return { renderScreen };
})();

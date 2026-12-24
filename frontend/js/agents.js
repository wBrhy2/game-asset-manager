"use strict";
/* GAMAgents: the Agent / MCP screen (Utilities menu). Every block renders
   from one connection document, GET /mcp.json: endpoint, tool count, skill
   link and both prompts. This file holds layout only, never a copy of the
   text, so the server stays the single source. The MCP mode radios read the
   same document and save through the settings API. */
window.SCREENS = window.SCREENS || {};
window.GAMAgents = (() => {
  const ACCOUNT_SLOT = "<account>";   // placeholder agent_connect.py renders
  // Same writer preset as the Users screen: everything except delete and
  // admin keys.
  const WRITER_PRESET = [
    "library.write", "files.write", "caps.write", "vocab.write",
    "export.run", "settings.write",
  ];
  const PRESETS = { read: [], write: WRITER_PRESET, full: ["*"] };
  // The MCP switch: value, radio label, one-line note per mode. The server
  // enforces each one, the notes only explain it.
  const MODES = [
    ["off", "MCP off (closes the service)",
     "The /mcp endpoint answers 503. Agents cannot connect."],
    ["read_only", "MCP on - read only (read-only permissions forced)",
     "Agents can read. Every mutation answers 403, whatever the account's keys."],
    ["full", "MCP on - full",
     "Tools act with the account's own permissions."],
  ];

  let DOC = null;             // cached /mcp.json payload
  let transport = "http";     // HTTP is the default, stdio hides under "other ways"
  let preview = "prompt";      // which copy block the preview shows
  let suggestedPassword = genPassword();

  async function loadDoc(refresh) {
    if (!DOC || refresh) DOC = await api("/mcp.json");
    return DOC;
  }

  function accountName() {
    return (S.me && S.me.username) || ACCOUNT_SLOT;
  }

  function fill(text) {
    return text.split(ACCOUNT_SLOT).join(accountName());
  }

  function genPassword() {
    let bytes;
    if (window.crypto && crypto.getRandomValues) {
      bytes = [...crypto.getRandomValues(new Uint8Array(6))];
    } else {
      bytes = Array.from({ length: 6 }, () => Math.floor(Math.random() * 256));
    }
    return "gam-" + bytes.map(b => b.toString(16).padStart(2, "0")).join("");
  }

  function httpConfig(doc) {
    return JSON.stringify({
      mcpServers: {
        gam: {
          type: "http",
          url: doc.url,
          headers: { Authorization: "Basic <base64(account:password)>" },
        },
      },
    }, null, 2);
  }

  function stdioConfig(doc) {
    return JSON.stringify({
      mcpServers: {
        gam: {
          command: doc.stdio.command,
          args: doc.stdio.args,
          env: { GAM_USER: accountName(), GAM_PASSWORD: "<password>" },
        },
      },
    }, null, 2);
  }

  function copyBlocks(doc) {
    return {
      prompt: fill(doc.prompt),
      offline: fill(doc.prompt_offline),
      http: httpConfig(doc),
      stdio: stdioConfig(doc),
    };
  }

  async function copyText(text, btn) {
    try {
      await navigator.clipboard.writeText(text);
    } catch (e) {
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

  function pre(text) {
    return `<pre class="ag-pre">${esc(text)}</pre>`;
  }

  function permSummary(me) {
    const p = me.perms || [];
    if (p.includes("*")) return "all permissions";
    if (!p.length) return "read-only";
    return p.join(", ");
  }

  function accountCard() {
    const me = S.me;
    if (!me) return "";
    return `<div class="card"><h2>Agent / MCP</h2>
      <div class="ag-account">
        <span>Signed in as <b>${esc(me.username)}</b></span>
        <span class="chip">${esc(permSummary(me))}</span>
        ${me.must_change ? `<span class="chip up-warn">default password</span>` : ""}
      </div>
      <p class="dim">An agent should run under its own account, never yours.
      Its permission keys decide what it can change.</p></div>`;
  }

  function modeCard(doc) {
    const current = doc.mode || "full";
    const editable = can("settings.write");
    const note = (MODES.find(m => m[0] === current) || MODES[2])[2];
    return `<div class="card"><h3>MCP mode</h3>
      <div class="row">${MODES.map(([value, label]) =>
        `<label class="kind-opt"><input type="radio" name="ag-mcp-mode"
           value="${value}" ${value === current ? "checked" : ""}
           ${editable ? "" : "disabled"}> ${esc(label)}</label>`).join("")}
      </div>
      <p class="ag-note" id="ag-mode-note">${esc(note)}</p>
      ${editable ? "" : `<p class="dim">Changing the mode needs settings.write.</p>`}
    </div>`;
  }

  function wireMode(root, doc) {
    $all("input[name=ag-mcp-mode]", root).forEach(r => r.onchange = async () => {
      if (!r.checked) return;
      try {
        await jget("/api/settings/mcp_mode", "PUT", r.value);
        await loadDoc(true);
        renderScreen(root);
      } catch (err) {
        const note = $("#ag-mode-note", root);
        if (note) {
          note.className = "error";
          note.textContent = err.message;
        }
      }
    });
  }

  function createForm() {
    return `<div class="card"><h3>Create an agent account</h3>
      <p class="dim">The presets mirror the Users screen. Fine-tune tabs and
      keys afterwards on Utilities → Users. The password is generated, edit
      it if you like, and record it before creating: it is not shown again.</p>
      <div class="ag-form">
        <input id="ag-name" placeholder="account name" maxlength="64" autocomplete="off">
        <input id="ag-pass" value="${escAttr(suggestedPassword)}" autocomplete="off">
        <button class="ghost" id="ag-pass-new" type="button" title="generate another password">⟳</button>
        <select id="ag-preset">
          <option value="read">read-only (no permissions)</option>
          <option value="write">writer (no delete)</option>
          <option value="full">full (*)</option>
        </select>
        <button class="plus" id="ag-create" type="button">create account</button>
      </div>
      <p id="ag-msg" class="dim"></p></div>`;
  }

  function wireCreate(root) {
    $("#ag-pass-new", root).onclick = () => {
      suggestedPassword = genPassword();
      $("#ag-pass", root).value = suggestedPassword;
    };
    $("#ag-create", root).onclick = async () => {
      const name = $("#ag-name", root).value.trim();
      const pass = $("#ag-pass", root).value;
      const preset = $("#ag-preset", root).value;
      const msg = $("#ag-msg", root);
      try {
        await jget("/api/users", "POST", {
          username: name, password: pass,
          perms: PRESETS[preset] || [], all_tabs: true,
        });
        msg.className = "dim";
        msg.textContent = `created ${name}. Open Utilities → Users to narrow its tabs.`;
        $("#ag-name", root).value = "";
        suggestedPassword = genPassword();
        $("#ag-pass", root).value = suggestedPassword;
      } catch (err) {
        msg.className = "error";
        const fe = err.fieldErrors?.();
        msg.textContent = fe ? fe.map(x => x.message).join("; ") : err.message;
      }
    };
  }

  function clientExample(client, doc) {
    if (client === "Claude Code") {
      return transport === "http"
        ? `claude mcp add --transport http gam ${doc.url} \\\n  --header "Authorization: Basic <base64(account:password)>"`
        : `claude mcp add gam -- ${doc.stdio.command} ${doc.stdio.args.join(" ")}\n` +
          `# then export GAM_USER / GAM_PASSWORD (or pass --user / --password)`;
    }
    if (client === "Cursor") {
      return (transport === "http" ? httpConfig(doc) : stdioConfig(doc)) +
        "\n\n// save as .cursor/mcp.json (project) or ~/.cursor/mcp.json";
    }
    if (client === "OpenCode") {
      return transport === "http"
        ? `opencode mcp add gam --global --url ${doc.url}\n` +
          `# Basic auth: keep it in an env var, never inline, e.g.\n` +
          `# "headers": { "Authorization": "Basic {env:GAM_MCP_AUTH}" }`
        : `# local MCP command (mcp.servers in opencode.json)\n` +
          `${doc.stdio.command} ${doc.stdio.args.join(" ")}\n` +
          `# with GAM_USER / GAM_PASSWORD exported`;
    }
    if (client === "Ollama") {
      return `# Ollama has no MCP client of its own. Run it as the model\n` +
        `# behind an MCP-capable client, e.g. OpenCode above:\n` +
        `ollama serve\n` +
        `ollama pull qwen3\n` +
        `# then pick the ollama/qwen3 model in your client`;
    }
    // Codex reads TOML. Its HTTP support varies by version, the stdio
    // bridge works everywhere.
    return transport === "http"
      ? `# ~/.codex/config.toml\n[mcp_servers.gam]\nurl = "${doc.url}"\n` +
        `# if your Codex cannot send Basic headers, use the stdio bridge below`
      : `# ~/.codex/config.toml\n[mcp_servers.gam]\ncommand = "${doc.stdio.command}"\n` +
        `args = ${JSON.stringify(doc.stdio.args)}\n` +
        `env = { GAM_USER = "${accountName()}", GAM_PASSWORD = "<password>" }`;
  }

  function connectCard(doc) {
    const clients = ["Claude Code", "Cursor", "Codex", "OpenCode", "Ollama"];
    const off = doc.mode === "off";
    return `<div class="card${off ? " ag-off" : ""}"><h3>Connect an agent</h3>
      ${off ? `<p class="ag-note">MCP is off: agents cannot connect until it is on again.</p>` : ""}
      <p class="dim">This origin publishes one connection document at
      <code>/mcp.json</code>. It lists <b>${doc.tools}</b> MCP tools, the
      endpoint and the skill at
      <a href="${escAttr(doc.skill_url)}" target="_blank" rel="noopener">/skill/SKILL.md</a>.</p>
      <div class="row">
        <label class="kind-opt"><input type="radio" name="ag-transport" value="http"
          ${transport === "http" ? "checked" : ""}> HTTP (default)</label>
        <label class="kind-opt"><input type="radio" name="ag-transport" value="stdio"
          ${transport === "stdio" ? "checked" : ""}> other ways: stdio</label>
      </div>
      <p class="ag-note">${transport === "http"
        ? "Point an HTTP MCP client at the endpoint. It needs Basic auth."
        : "For clients that can only spawn a local process, run the stdio bridge."}</p>
      <div class="row ag-copy-row">
        <button class="ghost" type="button" data-copy="prompt">short prompt</button>
        <button class="ghost" type="button" data-copy="http">HTTP config JSON</button>
        <button class="ghost" type="button" data-copy="stdio">stdio config JSON</button>
        <button class="ghost" type="button" data-copy="offline">offline prompt</button>
      </div>
      <div class="row ag-preview-head">
        <h4>Preview</h4>
        <button class="ghost" type="button" id="ag-copy-preview">copy</button>
      </div>
      <pre class="ag-pre" id="ag-preview"></pre>
      <h4>Per-client examples</h4>
      ${clients.map(c => `<details class="ag-client"><summary>${esc(c)}</summary>
        ${pre(clientExample(c, doc))}</details>`).join("")}
    </div>`;
  }

  function wireConnect(root, doc) {
    const blocks = copyBlocks(doc);
    const previewEl = $("#ag-preview", root);
    const drawPreview = () => { previewEl.textContent = blocks[preview] || blocks.prompt; };
    drawPreview();
    $all("input[name=ag-transport]", root).forEach(r => r.onchange = () => {
      transport = r.value;
      renderScreen(root);   // rebuilds the note, the examples and the configs
    });
    $all("[data-copy]", root).forEach(b => b.onclick = async () => {
      preview = b.dataset.copy;
      drawPreview();
      await copyText(blocks[preview], b);
    });
    $("#ag-copy-preview", root).onclick = async (e) => {
      await copyText(previewEl.textContent, e.currentTarget);
    };
  }

  async function renderScreen(root) {
    root.innerHTML = "";
    let doc;
    try { doc = await loadDoc(true); }
    catch (err) {
      root.appendChild(el(`<div class="card"><h2>Agent / MCP</h2>
        <p class="error">${esc(err.message)}</p></div>`));
      return;
    }
    root.appendChild(el(accountCard()));
    root.appendChild(el(modeCard(doc)));
    wireMode(root, doc);
    if (can("users.manage")) {
      root.appendChild(el(createForm()));
      wireCreate(root);
    }
    root.appendChild(el(connectCard(doc)));
    wireConnect(root, doc);
    permFilter(root);
  }

  window.SCREENS.agents = { el: "#screen-agents", render: renderScreen };
  return { renderScreen };
})();

"""Agent onboarding: one canonical connection document (GET /mcp.json).

Every agent setup surface reads this module. The Agents screen renders the
document and copies blocks out of it, so the prompts live here once. The
document is public by design: it carries an endpoint, an auth MODE, the
stdio bridge command, a live tool count, the skill location and prompts.
It never carries a credential. Accounts and passwords are typed by the
operator in their own client.

The tool count is read from the running MCP registry, never written down,
so adding a tool updates the document by itself.
"""
from . import instance_display, mcp_mode, mcpserver

# The account slot inside rendered prompts. /mcp.json ships the prompts
# with this placeholder, and the Agents screen swaps in the signed-in
# account name when it copies. No credential is ever part of it.
ACCOUNT_PLACEHOLDER = "<account>"

# Short prompt: for an agent that can fetch the skill from this server.
SHORT_PROMPT = """\
You are working with GAM (Game Asset Manager) at {url}.
Connect over MCP at {url}/mcp (streamable HTTP) with HTTP Basic auth and the
GAM account {account}.
Read the agent skill first: {url}/skill/SKILL.md. It covers the data model,
the naming rules, the payload conventions and the permission model.
Ask before any destructive call.
"""

# Offline prompt: self-contained, for a client that cannot fetch the skill.
# It condenses the essentials of skill/SKILL.md.
OFFLINE_PROMPT = """\
You are working with GAM (Game Asset Manager) at {url}.
MCP endpoint: {url}/mcp (streamable HTTP, HTTP Basic auth, account {account}).

The data model: tabs hold subtabs, subtabs hold assets. A subtab is one kind
(image, text, blank or floorplan). An asset carries files (one game art,
references, previews) and capability instances (animations, text bodies,
scripts, tags, entries of a subtab-owned type).

Rules that never bend:
- Typed names ARE filenames: library/<tab>/<sub>/finals/<asset>.png. Names
  are unique case-insensitively per scope. A 409 collision means pick
  another name.
- Never hardcode library paths. A generation script reads env GAM_CTX, a
  JSON file of absolute paths {tab, subtab, asset, lib, out, final, base,
  inputs}, and argv --out/--lib/--base.
- Mint game variables before payloads use them: POST /api/vocab
  {"vocab": "game_var", "value": "...", "kind": "int|string|bool"}. An
  unregistered param rejects 422, and an amount must match the kind.
- Reads are open to any signed-in account. Mutations need permission keys
  (GET /api/perms lists them). A 403 names the missing key.
- Jobs are async: poll GET /api/jobs/{id} until it finishes.
- Ask before destructive calls: deletes, purge, export with prune, rebuild.
- Exports write to the server's output folder. animations.json carries
  approved animations only.
"""


def render(template: str, url: str, account: str) -> str:
    """Fill the two slots by plain replacement. Prompts quote JSON with
    braces, so str.format is not an option."""
    return (template.replace("{url}", url.rstrip("/"))
            .replace("{account}", account))


async def tool_count() -> int:
    """Live size of the MCP tool registry (the public list_tools API)."""
    return len(await mcpserver.server.list_tools())


async def document(base_url: str) -> dict:
    """The /mcp.json payload for one request origin. Stable shape:
    name, url, auth, mode, stdio, tools, skill_url, prompt, prompt_offline.
    mode is the live MCP switch: off, read_only or full. The document is
    served in every mode, so an agent can read why it cannot connect."""
    base = base_url.rstrip("/")
    url = f"{base}/mcp"
    return {
        "name": instance_display.default_name(),
        "url": url,
        "auth": "HTTP Basic with a GAM account",
        "mode": mcp_mode.mode(),
        "stdio": {"command": "python",
                  "args": ["-m", "gam.mcp_stdio", "--url", url]},
        "tools": await tool_count(),
        "skill_url": f"{base}/skill/SKILL.md",
        "prompt": render(SHORT_PROMPT, base, ACCOUNT_PLACEHOLDER),
        "prompt_offline": render(OFFLINE_PROMPT, base, ACCOUNT_PLACEHOLDER),
    }

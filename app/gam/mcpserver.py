"""Built-in MCP server (docs/PLAN.md §9, M6): a streamable-HTTP endpoint at
/mcp on the same origin and account as REST. Every tool is a thin wrapper
around the real REST surface — issued IN-PROCESS through httpx's
ASGITransport with the caller's own Authorization header forwarded — so
validation, error semantics, and auth are byte-identical to the API, and
there is no second implementation to drift.

The tool inventory is the frozen one from frontend/wiki/mcp.md (plus
get_job, which agents need to poll the async jobs run_script/export_run
return). Instructions encode the §9 conventions, pointing at the Manual.
"""
import base64
import json
import re

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError

from . import mcp_mode

SERVER_NAME = "gam"

INSTRUCTIONS = """\
GAM: Game Asset Manager. Hierarchy: tabs > subtabs (kind: image, text,
blank or floorplan) > assets. Every asset carries files (one final, N
references, generated previews) and capability instances (animation
strips and clips, text bodies, scripts, tags, custom types).

Hard conventions. Violations are rejected, so do not fight them.
- Typed names ARE the filenames: library/<tab>/<sub>/finals/<asset>.png.
  Names are unique case-insensitively per scope (tab: global, subtab: per
  tab, asset: per subtab). Collisions return 409.
- Derivation-first art. A Godot or Python script capability renders by
  READING existing library files. Contract: argv --out <png> --lib <root>
  [--base <file>], plus env GAM_CTX, a JSON file with {tab, subtab, asset,
  lib, out, final, base, inputs}. Those are absolute resolved paths for
  the asset's own final and every named input. Never hardcode library
  paths. base_file (a file_ref payload key) binds any library file, and
  the inputs group binds named extras (ctx.inputs[alias]).
- Script outputs land as previews. adopt_preview replaces the final (the
  old one is version-archived). add_image_as_reference adds the preview
  to the asset's image list WITHOUT touching the final.
- Replacements are never destructive. A re-uploaded or adopted final
  keeps its superseded working copy and original on disk as <name>-vN.*
  siblings. The DB always points at the versionless canonical name.
  Every save pushes the same trail, document saves included (a document
  is asset content too), and an asset can have document-only versions.
  list_versions reads the trail, get_version_raw_url views one,
  restore_version makes an old version current (archiving today's as the
  next vN), delete_version trashes ONE version to library/.deleted/.
  Numbers are never reused downward: the next save is max+1. Retention
  (Settings > version retention, per-asset override) can auto-purge old
  versions by count/age rules or a storage cap.
- Blank subtabs are entry tables. Their entries are capability instances
  of the subtab-owned type. Define fields once at creation
  (create_subtab entry_fields=[{key,type,...}]).
- Exports emit APPROVED work only for animation registries. export_preview
  shows the diff, export_run queues the job. Read get_manifest('export')
  after a run: it lists every written file with hashes. A game consumes
  animations.json (-> SpriteFrames) and text/<tab>/<sub>/<asset>.json.
- Jobs (run_script, export_run) are async. Poll get_job until status is
  succeeded, failed or cancelled.
- Game variables are registered values (vocab game_var). mint_vocab
  first: kind "int" for math deltas, "string" for text vars, "bool" for
  flags. Then use the value as an event segment param. Unknown vars are
  rejected, and amounts must match the variable's type (PLAN §25). set_vocab_type
  retypes an unused var. The Values screen / /api/vocab lists them with
  their kinds. Namespaces carry a human description and each value an
  optional note: set_vocab_description / set_vocab_note write them,
  list_vocab reads them (PLAN §29).
- Accounts are multi-user with granular permissions (PLAN §33). Your Basic
  credentials select the account. Reads are always allowed. Every
  mutation needs the permission key the route demands (403 "permission
  denied - this account lacks: <key>"). Prefer a dedicated agent account.
  A browsing agent gets zero permission boxes, a building agent only the
  keys it needs. GET /api/perms lists the registry. The Utilities > Users
  screen mints accounts.
- Event flow rows may point at a library OBJECT (tab, subtab or asset)
  with a target field. The payload stores {"obj_id": uuid}. Find ids via
  search_objects / list_assets / list_tabs, resolve via get_object.
  Exports carry the resolved name locator. Deleting a target leaves a
  dangling pointer that check_integrity reports (PLAN §30).
- list_links maps every cross-object obj_ref relationship (any capability
  type). One query shows source -> target (tab/subtab/asset), the edge's
  segment_kind/field_path, and dangling refs. The DB view object_links
  answers the same as a single SQL query. The Links screen draws it as a
  filterable diagram, and asset rows carry a smaller Links panel.
- search_library is the global search. q matches names, labels, paths,
  descriptions and notes of every table ('*' is a wildcard). target
  scopes one level, and filters=[{field, value}] narrows on any field
  listed by GET /api/search/fields (capability.payload searches
  capability data). The narrow reads search_objects / search_files stay
  for pickers.
- Remote collaborator access runs through a tailscale sidecar (PLAN §34/§35/§38/§39) that stays
  inert until two consents hold: hardened passwords and the Settings
  remote-access switch. No host file exists and no service restart is
  needed. get_remote_status (needs users.manage) reports the enrollment
  state, nothing more. This server never starts, stops or configures the
  tunnel.
- Redeemable codes live under Utilities > Keys & codes (PLAN §61). Key types own a
  gift catalog, secrets and an issuance ledger. list_code_key_types /
  create_code_key_type / list_code_gifts / create_code_gift /
  add_code_secrets / generate_code_secrets / issue_codes / verify_code /
  list_issued_codes / burn_code / import_codes / delete_issued_code cover
  it. The tiers are honest: symmetric ships its shared secret, toy_ecc
  ships a public point over a deliberately small curve, and only rsa_file
  keeps a private key. Treat the first two as friction against cheating,
  not security. Symmetric codes carry 18 expiry bits from the key type's
  epoch, about 718 years. The generator lives here. The export ships
  codes/<key_type>.json plus godot/gam_codes.gd (verifier + redeem UI) to
  the game. Access is a read gate (codes.view), and secret material reads
  need codes.secrets.
- Hosted editors relay through GAM. A page connected on /ws/editor shows
  up in list_editor_sessions. open_in_editor focuses it, editor_edit sends
  an op batch (mode auto | live | headless picks the session role),
  editor_read_png returns the canvas as base64 PNG, editor_save asks the
  editor to save and pushes the bytes through the normal pipeline (a PNG
  becomes game art, a document the final's original). Driving an editor
  needs editor.control, saving also needs files.write. With no connected
  session the call answers 409 and lists the live ones.
- Bulk image edits run server-side, no editor page needed: edit_asset_image
  applies a strict op chain to the asset's game art (resize, crop, scale,
  flip, rotate90, recolor, palette_map, split_frames, compose_frames,
  add_frame, trim, sizes cap at 8192 px). save=false returns the PNG(s) as
  base64, save=true uploads the single result as the new final and
  version-archives the previous one. Saving needs files.write.
- Floorplans are their own subtab kind (PLAN §47), backed by a GLOBAL object library
  (cell, edge or overlay types, each with a colour, an optional linked
  asset and an optional glyph), named palettes as saved selections, and a
  per-asset plan. A plan holds cells (one type each), edges (one object
  per border), in-cell overlays (max 4 per cell, single/many/large),
  portal markers and tagged spawn points. A spawn has a trigger, a
  runtime envelope and a weighted pool of tab/subtab/asset targets. Its
  mechanism is an Event flow validated like a capability payload. Types
  carry movement data: cell passable, edge blocks movement / blocks sight
  / door. get_floorplan / save_floorplan use a revision guard: a stale
  save is refused, reload first. Portal markers pair 1:1 (same plan or
  across plans) through link_floorplan_portals, and the pair colour is
  shared. Exports always emit the plan JSON. Every export also ships the
  Godot loaders under godot/ (gam_animations, gam_text, gam_events,
  gam_floorplan). The emit_godot_* options toggle them, on by default.

Full documentation ships in the app's Manual:
/wiki/overview.md, /wiki/concepts.md, /wiki/storage.md, /wiki/db-schema.md,
/wiki/json-outputs.md, /wiki/api.md, /wiki/scripts.md, /wiki/mcp.md,
/wiki/ops.md and /wiki/codes.md on this server's origin.
"""

# the ASGI app of THIS process (set by main.py at import time via init_app)
_APP = None


def init_app(app) -> None:
    global _APP
    _APP = app


def _client(ctx: Context) -> httpx.AsyncClient:
    # Every in-process REST call is marked as MCP traffic. The auth
    # middleware refuses mutations under it while the mode is read_only.
    headers = {mcp_mode.MARKER_HEADER: "1"}
    request = getattr(ctx.request_context, "request", None)
    if request is not None:
        auth = request.headers.get("authorization")
        if auth:
            headers["authorization"] = auth
        cookie = request.headers.get("cookie")
        if cookie:
            headers["cookie"] = cookie
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=_APP),
                             base_url="http://gam.loopback", headers=headers,
                             timeout=300)


def _out(resp: httpx.Response) -> dict | str:
    """REST result as the tool result: JSON payloads pass through as text;
    non-2xx raises so the MCP layer reports isError with the API detail."""
    try:
        body = resp.json()
    except ValueError:
        body = resp.text
    if resp.status_code >= 400:
        detail = body.get("detail") if isinstance(body, dict) else body
        if isinstance(detail, dict) and detail.get("permission"):
            # §33: role denials arrive as {"message", "permission"}
            raise ToolError(
                f"HTTP {resp.status_code}: permission denied - this account "
                f"lacks: {detail['permission']}")
        raise ToolError(f"HTTP {resp.status_code}: "
                           f"{json.dumps(detail, default=str) if not isinstance(detail, str) else detail}")
    return json.dumps(body, default=str)


async def _req(ctx, method: str, path: str, *, json_body=None, params=None,
               files=None, data=None) -> dict | str:
    async with _client(ctx) as c:
        r = await c.request(method, path, json=json_body, params=params,
                            files=files, data=data)
    return _out(r)


async def _get(ctx, path, params=None):
    return await _req(ctx, "GET", path, params=params)


async def _post(ctx, path, body=None):
    return await _req(ctx, "POST", path, json_body=body if body is not None else {})


async def _patch(ctx, path, body):
    return await _req(ctx, "PATCH", path, json_body=body)


async def _resolve_type(ctx, name: str) -> dict | None:
    types = json.loads(await _get(ctx, "/api/capability-types",
                                  {"include_owned": "true"}))
    low = name.lower()
    return next((t for t in types
                 if t["name"].lower() == low or (t.get("builtin_key") or "").lower() == low),
                None)


server = MCPServer(name=SERVER_NAME, instructions=INSTRUCTIONS)


# ------------------------------------------------------------- structure
@server.tool()
async def list_tabs(ctx: Context) -> str:
    """Tabs with their subtabs (ids, kinds, displays, asset counts)."""
    tabs = json.loads(await _get(ctx, "/api/tabs"))
    return json.dumps([{k: t[k] for k in ("id", "name", "kind")} | {
        "subtabs": [{k: s[k] for k in ("id", "name", "kind", "display",
                                       "asset_count")} for s in t["subtabs"]]}
        for t in tabs])


@server.tool()
async def create_tab(ctx: Context, name: str, kind: str = "image") -> str:
    """Create a tab (name-only; tabs start EMPTY, kind is the subtab default)."""
    return await _post(ctx, "/api/tabs", {"name": name, "kind": kind})


@server.tool()
async def create_subtab(ctx: Context, tab_id: str, name: str, kind: str,
                        entry_fields: list | None = None,
                        template_id: str | None = None) -> str:
    """Create a subtab: kind is image | text | blank | floorplan. blank (or
    any kind) may define entry_fields inline: [{key,type,label?,required?,
    default?,...}]; types: text,long,int,num,bool,scalar,color,vocab,tags,
    group,size,range,file_ref,obj_ref. Creates library/<tab>/<sub>/ with
    its mirror."""
    body: dict = {"name": name, "kind": kind}
    if entry_fields is not None:
        body["entry_fields"] = entry_fields
    if template_id:
        body["template_id"] = template_id
    return await _post(ctx, f"/api/tabs/{tab_id}/subtabs", body)


# ---------------------------------------------------------------- assets
@server.tool()
async def create_asset(ctx: Context, subtab_id: str, name: str,
                       description: str = "") -> str:
    return await _post(ctx, f"/api/subtabs/{subtab_id}/assets",
                       {"name": name, "description": description})


@server.tool()
async def get_asset(ctx: Context, asset_id: str) -> str:
    """One asset with files[] and caps[] (cap ids included for set_payload)."""
    return await _get(ctx, f"/api/assets/{asset_id}")


@server.tool()
async def list_assets(ctx: Context, subtab_id: str) -> str:
    """All assets of one subtab (rows carry id + name + done + approval
    state). Use with list_tabs, which nests the subtab rows - together
    they walk the whole structure and yield obj ids for obj_ref targets
    (PLAN §30)."""
    return await _get(ctx, f"/api/subtabs/{subtab_id}/assets")


@server.tool()
async def set_description(ctx: Context, asset_id: str, description: str) -> str:
    return await _patch(ctx, f"/api/assets/{asset_id}", {"description": description})


@server.tool()
async def set_target_size(ctx: Context, asset_id: str, width: int, height: int) -> str:
    """Export resize target (1..16384 px; 0/0 clears)."""
    return await _patch(ctx, f"/api/assets/{asset_id}", {
        "target_w": width or None, "target_h": height or None})


@server.tool()
async def set_done(ctx: Context, asset_id: str, done: bool = True) -> str:
    return await _patch(ctx, f"/api/assets/{asset_id}", {"done": done})


@server.tool()
async def approve(ctx: Context, target: str, target_id: str,
                  approved: bool = True) -> str:
    """Approve a final file or a capability instance (target: file |
    capability). Approved animation clips/strips are what export emits."""
    if target == "file":
        return await _patch(ctx, f"/api/files/{target_id}", {"approved": approved})
    if target == "capability":
        return await _patch(ctx, f"/api/capability-values/{target_id}",
                            {"approved": approved})
    raise ToolError("target must be 'file' or 'capability'")


# ----------------------------------------------------------------- files
@server.tool()
async def upload_file(ctx: Context, asset_id: str, filename: str,
                      data_base64: str, role: str = "reference") -> str:
    """role: final | reference. The working copy is normalised to PNG;
    the raw bytes are archived under originals/."""
    raw = base64.b64decode(data_base64)
    return await _req(ctx, "POST", f"/api/assets/{asset_id}/files",
                      files={"file": (filename, raw, "image/png")},
                      data={"role": role})


@server.tool()
async def list_files(ctx: Context, asset_id: str) -> str:
    return await _get(ctx, f"/api/assets/{asset_id}/files")


@server.tool()
async def search_files(ctx: Context, q: str = "", role: str = "",
                       limit: int = 40) -> str:
    """Labelled file rows across the whole library (id + 'tab / sub / asset
    · role · file') — use this to wire base_file / file_ref fields (PLAN §22)."""
    return await _get(ctx, "/api/files", {"q": q, "role": role, "limit": limit})


@server.tool()
async def get_file_raw_url(ctx: Context, file_id: str) -> str:
    """Direct URL for the bytes (needs the same Basic auth as every API call)."""
    request = ctx.request_context.request
    base = str(request.base_url).rstrip("/") if request else ""
    return f"{base}/api/files/{file_id}/raw"


@server.tool()
async def list_versions(ctx: Context, asset_id: str) -> str:
    """An asset's replacement archive on disk (PLAN §68): every superseded
    save survives as <name>-vN siblings, newest last, source-only ones
    included. No DB rows; labels feed get_version_raw_url / restore_version /
    delete_version."""
    return await _get(ctx, f"/api/assets/{asset_id}/versions")


@server.tool()
async def get_version_raw_url(ctx: Context, asset_id: str, label: str) -> str:
    """Direct URL for an archived version as an image (label: 'v1', 'v2', ...).
    A version without game art serves its source flattened to PNG."""
    if not re.match(r"^v\d+$", label or ""):
        raise ToolError("label must look like v1, v2, ...")
    request = ctx.request_context.request
    base = str(request.base_url).rstrip("/") if request else ""
    return f"{base}/api/assets/{asset_id}/versions/{label}/raw"


@server.tool()
async def restore_version(ctx: Context, asset_id: str, label: str) -> str:
    """Make archived version N the current content again: today's content is
    first archived as the next -vN, then the archive's bytes are restored.
    A source-only version restores the source and leaves the game art.
    Nothing is ever destroyed."""
    if not re.match(r"^v\d+$", label or ""):
        raise ToolError("label must look like v1, v2, ...")
    return await _req(ctx, "POST", f"/api/assets/{asset_id}/versions/{label}/restore")


@server.tool()
async def delete_version(ctx: Context, asset_id: str, label: str) -> str:
    """Trash ONE archived version (its game art, original and source) to
    library/.deleted/. Numbers are never renumbered; the next save is max+1."""
    if not re.match(r"^v\d+$", label or ""):
        raise ToolError("label must look like v1, v2, ...")
    return await _req(ctx, "DELETE", f"/api/assets/{asset_id}/versions/{label}")


# ---------------------------------------------------------------- objects
@server.tool()
async def search_objects(ctx: Context, q: str = "", limit: int = 40) -> str:
    """Tabs, subtabs and assets whose NAME matches q, each labelled
    {id, kind: tab|subtab|asset, ref: 'Tab/Sub/asset', label} - use this
    to wire obj_ref target fields (event effects/gates pointing at game
    objects, PLAN §30). The id is what the payload stores."""
    return await _get(ctx, "/api/objects", {"q": q, "limit": limit})


@server.tool()
async def get_object(ctx: Context, obj_id: str) -> str:
    """Resolve one {"obj_id": uuid} to its labelled locator (kind + name
    path). 409 when nothing has that id - a payload may legitimately still
    point at a deleted target (integrity reports it, PLAN §30)."""
    return await _get(ctx, f"/api/objects/{obj_id}")


@server.tool()
async def search_library(ctx: Context, q: str = "", limit: int = 20,
                         target: str = "everything",
                         filters: list | None = None) -> str:
    """Global search over names, labels, paths, descriptions and notes
    (case-insensitive; '*' is a wildcard, e.g. idon*.png). target scopes one
    level: everything | tab | subtab | asset | file | capability |
    capability_type | template | vocab | floorplan_object_type |
    floorplan_palette | portal (child levels return the owning asset).
    filters=[{field, value}] narrows with AND-ed constraints on ANY field of
    GET /api/search/fields - e.g. {field: "capability.payload", value:
    "sword"} searches capability data, {field: "asset.description", ...}
    descriptions. Rows: {kind, id, label, path, tab_id?, subtab_id?,
    asset_id?, vocab?}."""
    params: dict = {"q": q, "limit": limit, "target": target}
    rows = [f"{x.get('field')}:{x.get('value', '')}"
            for x in (filters or []) if isinstance(x, dict)]
    if rows:
        params["f"] = rows
    return await _get(ctx, "/api/search", params)

@server.tool()
async def list_links(ctx: Context, asset_id: str = "", source_asset_id: str = "",
                     target_id: str = "", tab_id: str = "",
                     source_type_key: str = "", source_type_name: str = "",
                     segment_kind: str = "", target_kind: str = "",
                     dangling: str = "", limit: int = 500) -> str:
    """Cross-object relationship map (every obj_ref link). One call lists who
    links to whom: source asset/type/value -> target tab/subtab/asset (or
    dangling), plus field_key/field_path/segment_kind edge provenance.
    Filters narrow the result; asset_id/tab_id match either side.
    segment_kind filters Event rows (effect, requirement, choice, ...) or
    "field" for custom obj_ref fields. Backed by the object_links DB view
    (single SQL query)."""
    return await _get(ctx, "/api/links", {
        "asset_id": asset_id, "source_asset_id": source_asset_id,
        "target_id": target_id, "tab_id": tab_id,
        "source_type_key": source_type_key,
        "source_type_name": source_type_name,
        "segment_kind": segment_kind, "target_kind": target_kind,
        "dangling": dangling, "limit": limit,
    })


# ---------------------------------------------------------------- editors
@server.tool()
async def list_editor_sessions(ctx: Context) -> str:
    """Connected editor pages: asset id, editor, role (live or worker),
    user and the ops each one supports."""
    return await _get(ctx, "/api/editor/sessions")


@server.tool()
async def open_in_editor(ctx: Context, asset_id: str, editor: str = "") -> str:
    """Focus the asset's connected editor page. 409 with the live-session
    list when none is connected. editor optionally names the expected one."""
    body = {"editor": editor} if editor else {}
    return await _post(ctx, f"/api/editor/{asset_id}/open", body)


@server.tool()
async def editor_edit(ctx: Context, asset_id: str, ops: list,
                      mode: str = "auto") -> str:
    """Send an op batch to the asset's editor: [{"op": "set_pixels",
    "args": {...}}]. mode: auto (live first), live or headless (a worker
    page). Returns the editor's result. 409 without a session, 504 when the
    page does not answer."""
    return await _post(ctx, f"/api/editor/{asset_id}/edit",
                       {"ops": ops, "mode": mode})


@server.tool()
async def editor_read_png(ctx: Context, asset_id: str) -> str:
    """The editor's current canvas as base64 PNG, so an agent can look at
    its own work."""
    return await _get(ctx, f"/api/editor/{asset_id}/png")


@server.tool()
async def editor_save(ctx: Context, asset_id: str) -> str:
    """Ask the editor to save, then push the bytes through the normal upload
    pipeline: a PNG becomes game art, a document the final's original. The
    previous content is version-archived."""
    return await _post(ctx, f"/api/editor/{asset_id}/save")


# ------------------------------------------------------------ raster tier
@server.tool()
async def edit_asset_image(ctx: Context, asset_id: str, ops: list,
                           save: bool = False) -> str:
    """Bulk image edits server-side, no editor page: [{"op": "<name>",
    "args": {...}}] over the asset's game art. Ops: resize {w,h,nearest?},
    crop {x,y,w,h}, scale {factor}, flip {axis: h|v}, rotate90, recolor
    {from,to}, palette_map {palette: ["#rrggbb", ...]}, split_frames /
    compose_frames {frame_w,frame_h,direction}, add_frame {index}, trim
    {transparent?}. save=false returns the result PNG(s) as base64, save=true
    uploads the single result as the new final (the previous one is
    version-archived)."""
    return await _post(ctx, f"/api/assets/{asset_id}/raster",
                       {"ops": ops, "save": save})


# ------------------------------------------------------------- floorplans
@server.tool()
async def list_floorplan_object_types(ctx: Context, category: str = "",
                                      q: str = "") -> str:
    """The global floorplan object library. category: cell (terrain, may
    auto-wall its perimeter) | edge (the object on a cell border: wall,
    doorway, ...) | overlay (the in-cell layer, glyph label). Each row has
    its colour, linked asset and id for save_floorplan."""
    return await _get(ctx, "/api/floorplan/object-types",
                      {"category": category, "q": q})


@server.tool()
async def create_floorplan_object_type(ctx: Context, category: str, name: str,
                                       color: str = "#888888",
                                       symbol: str = "",
                                       auto_wall: bool = True,
                                       default_edge_type_id: str = "",
                                       linked_asset_id: str = "",
                                       passable: bool = True,
                                       blocks_movement: bool = False,
                                       blocks_sight: bool = False,
                                       is_door: bool = False) -> str:
    """Add one library object. overlay needs a glyph `symbol` (unique). For a
    cell type, auto_wall generates its perimeter edges from
    default_edge_type_id (a dropdown of edge types) when painted.
    linked_asset_id ties the type to any library asset (a texture, a scene).
    Movement data: cell types use passable, edge types use blocks_movement,
    blocks_sight and is_door (a door the game opens at runtime)."""
    body: dict = {"category": category, "name": name, "color": color,
                  "symbol": symbol, "auto_wall": auto_wall,
                  "passable": passable, "blocks_movement": blocks_movement,
                  "blocks_sight": blocks_sight, "is_door": is_door}
    if default_edge_type_id:
        body["default_edge_type_id"] = default_edge_type_id
    if linked_asset_id:
        body["linked_asset_id"] = linked_asset_id
    return await _post(ctx, "/api/floorplan/object-types", body)


@server.tool()
async def list_floorplan_palettes(ctx: Context) -> str:
    """Named groupings of library objects (a saved selection). Apply one to a
    plan by unioning its type ids into save_floorplan's type_ids."""
    return await _get(ctx, "/api/floorplan/palettes")


@server.tool()
async def create_floorplan_palette(ctx: Context, name: str,
                                   description: str = "",
                                   type_ids: list | None = None) -> str:
    """Save a reusable grouping of object type ids under a name."""
    return await _post(ctx, "/api/floorplan/palettes",
                       {"name": name, "description": description,
                        "type_ids": type_ids or []})


@server.tool()
async def get_floorplan(ctx: Context, asset_id: str) -> str:
    """The aggregate plan: revision, width/height, selected types, cells
    [x,y,type], edges [x1,y1,x2,y2,type], placements, portals and spawns
    (tag, cell, trigger, runtime envelope, weighted pool entries and the
    Event mechanism). Save it back with the SAME revision or the write is
    refused (no last-writer-wins)."""
    return await _get(ctx, f"/api/assets/{asset_id}/floorplan")


@server.tool()
async def save_floorplan(ctx: Context, asset_id: str, plan: dict) -> str:
    """Replace a plan aggregate (get_floorplan's shape, revision included).
    Cells replace each other, one edge object per border, at most four
    in-cell objects covering a cell. Portals and spawns upsert by id, pool
    entries are replaced. A spawn mechanism is validated against the Event
    schema, and the plan's spawn tags are valid game_var values inside it.
    Dimensions are capped by Settings and painting outside them is
    rejected."""
    return await _req(ctx, "PUT", f"/api/assets/{asset_id}/floorplan",
                      json_body=plan)


@server.tool()
async def list_floorplan_portals(ctx: Context, q: str = "",
                                 unlinked: bool = False,
                                 exclude_id: str = "", limit: int = 100) -> str:
    """Every portal in the library (name, label, plan path, cell, linked).
    Use it to find the partner id for link_floorplan_portals."""
    return await _get(ctx, "/api/floorplan/portals",
                      {"q": q, "unlinked": "true" if unlinked else "false",
                       "exclude_id": exclude_id, "limit": limit})


@server.tool()
async def link_floorplan_portals(ctx: Context, portal_id: str,
                                 target_id: str, color: str = "") -> str:
    """Pair two portals 1:1 (same plan or different ones). Both must be
    unlinked. The pair colour is stored once and shown by both ends."""
    body: dict = {"target_id": target_id}
    if color:
        body["color"] = color
    return await _post(ctx, f"/api/floorplan/portals/{portal_id}/link", body)


@server.tool()
async def unlink_floorplan_portal(ctx: Context, portal_id: str) -> str:
    """Remove a portal's 1:1 partner. Both portals stay, unlinked."""
    return await _req(ctx, "DELETE", f"/api/floorplan/portals/{portal_id}/link")


# ---------------------------------------------------------- capabilities
@server.tool()
async def add_capability(ctx: Context, asset_id: str, type: str,
                         label: str = "", payload: dict = {}) -> str:
    """type: capability type NAME or builtin_key (Tags, Palette, Text body,
    sprite_strip, animation_clip, godot_script, Event, or a custom type).
    Named-cardinality types need a label."""
    t = await _resolve_type(ctx, type)
    if not t:
        raise ToolError(f"no capability type named '{type}'")
    return await _post(ctx, f"/api/assets/{asset_id}/capabilities/{t['id']}",
                       {"label": label, "payload": payload})


@server.tool()
async def set_payload(ctx: Context, value_id: str, payload: dict,
                      label: str | None = None) -> str:
    """Replace a capability instance's payload (validated against its type
    schema; unknown/invalid keys reject with 422)."""
    body: dict = {"payload": payload}
    if label is not None:
        body["label"] = label
    return await _patch(ctx, f"/api/capability-values/{value_id}", body)


# ----------------------------------------------------------- vocabularies
@server.tool()
async def list_vocab(ctx: Context) -> str:
    """Every vocab namespace (game_var, event_segment_kind, tags, ...) with
    its description (PLAN §29), registered values (each with its optional
    note), per-value usage counts, per-value type kind
    (int|string|bool, null when untyped), and which types/templates
    declare it. Full view: unlike the Values screen (?manageable=1, which
    hides the structural namespaces' built-in option rows), nothing is
    filtered here."""
    return await _get(ctx, "/api/vocab")


@server.tool()
async def get_vocab(ctx: Context, vocab: str) -> str:
    """One vocab namespace: its registered values (id, value, is_builtin,
    note, kind). Usage counts and the namespace description are only in
    list_vocab, not here."""
    return await _get(ctx, f"/api/vocab/{vocab}")


@server.tool()
async def mint_vocab(ctx: Context, vocab: str, value: str,
                     kind: str = "int", note: str = "",
                     description: str = "") -> str:
    """Register a new value (1-64 chars; 409 on duplicate). Mint game_var
    entries BEFORE using them in event effect/gate params - unregistered
    values are rejected. kind types the variable's amounts: "int" for
    numeric deltas (math), "string" for text variables, "bool" for flags
    (PLAN §25); it is accepted for any namespace. note comments the value
    itself, description sets the namespace's comment (first row of a new
    namespace; PLAN §29)."""
    body: dict = {"vocab": vocab, "value": value, "kind": kind}
    if note:
        body["note"] = note
    if description:
        body["description"] = description
    return await _post(ctx, "/api/vocab", body)


@server.tool()
async def set_vocab_type(ctx: Context, entry_id: str, kind: str) -> str:
    """Re-type a registered value (int | string | bool). Refuses with 409
    while payloads still reference the value - clear or move those usages
    first (an int var's amounts must be numbers, string's text, bool's
    true/false)."""
    return await _req(ctx, "PUT", f"/api/vocab/{entry_id}/type",
                      json_body={"kind": kind})


@server.tool()
async def rename_vocab(ctx: Context, entry_id: str, value: str) -> str:
    """Rename a registered value and cascade the rewrite into all payloads
    that reference it (manifests re-sync automatically)."""
    return await _req(ctx, "PUT", f"/api/vocab/{entry_id}",
                      json_body={"value": value})


@server.tool()
async def set_vocab_note(ctx: Context, entry_id: str, note: str = "") -> str:
    """Set (or clear with an empty string) a registered value's human
    note, e.g. "coins = player money, spent in shops" (PLAN §29). The
    Values screen shows it and form dropdowns expose it as a tooltip."""
    return await _req(ctx, "PUT", f"/api/vocab/{entry_id}",
                      json_body={"note": note})


@server.tool()
async def set_vocab_description(ctx: Context, vocab: str,
                                description: str = "") -> str:
    """Set (or clear with an empty string) a namespace's description - the
    comment on what the table is for and what points at it (PLAN §29).
    Works on any valid namespace name; a non-empty description keeps an
    as-yet-empty namespace's card listed on the Values screen."""
    return await _req(ctx, "PUT", f"/api/vocab/description/{vocab}",
                      json_body={"description": description})


@server.tool()
async def delete_vocab(ctx: Context, entry_id: str) -> str:
    """Remove an unused value; refuses (409) for built-ins and values still
    referenced by payloads."""
    return await _req(ctx, "DELETE", f"/api/vocab/{entry_id}")


# --------------------------------------------------------------- scripts
@server.tool()
async def write_godot_script(ctx: Context, asset_id: str, script: str,
                             timeout: int = 120,
                             base_file_id: str | None = None) -> str:
    """Store GDScript on the asset's 'Godot script' singleton capability.
    Contract: the script renders a PNG to argv --out; --lib is the library
    root; --base (when base_file_id given) is an existing art file to
    DERIVE from (tint/recolour/glow), the house style. base_file_id may
    point at ANY library file (PLAN §22). At run time the env var GAM_CTX
    names a JSON file with absolute resolved paths: {tab, subtab, asset,
    lib, out, final, base, inputs} — read it instead of hardcoding paths.
    To author a Python runner script instead, use add_capability/set_payload
    against a type with runner='python'."""
    t = await _resolve_type(ctx, "godot_script")
    if not t:
        raise ToolError("godot_script built-in type not found")
    asset = json.loads(await _get(ctx, f"/api/assets/{asset_id}"))
    payload: dict = {"script": script, "timeout": timeout}
    if base_file_id:
        payload["base_file"] = {"file_id": base_file_id}
    existing = next((c for c in asset["caps"] if c["type_id"] == t["id"]), None)
    if existing:
        merged = {**(existing["payload"] or {}), **payload}
        return await _patch(ctx, f"/api/capability-values/{existing['id']}",
                            {"payload": merged})
    return await _post(ctx, f"/api/assets/{asset_id}/capabilities/{t['id']}",
                       {"label": "", "payload": payload})


@server.tool()
async def run_script(ctx: Context, value_id: str) -> str:
    """Queue the script's render job (godot or python runner). Poll get_job;
    the result carries file_id of the generated preview."""
    return await _post(ctx, f"/api/capability-values/{value_id}/run")


@server.tool()
async def adopt_preview(ctx: Context, file_id: str) -> str:
    """Promote a rendered preview to the asset's final art (previous working
    copy archived to originals/)."""
    return await _post(ctx, f"/api/files/{file_id}/adopt")


@server.tool()
async def add_image_as_reference(ctx: Context, file_id: str) -> str:
    """Copy a rendered preview into the asset's image list as a NEW
    reference image; the final art stays untouched (PLAN §22)."""
    return await _post(ctx, f"/api/files/{file_id}/add_image")


@server.tool()
async def get_job(ctx: Context, job_id: str) -> str:
    return await _get(ctx, f"/api/jobs/{job_id}")


# ---------------------------------------------------------------- export
@server.tool()
async def export_preview(ctx: Context, tab_ids: list | None = None,
                         subtab_ids: list | None = None,
                         options: dict = {}) -> str:
    """Preflight + diff, writes nothing. options keys: resize, resample,
    include_refs, include_previews, emit_text, emit_animations,
    emit_floorplans, emit_godot_animations, emit_godot_text,
    emit_godot_events, emit_godot_floorplan, emit_db_dump,
    strict_finals, prune, respect_hand_edits, keep_package."""
    scope = {"tab_ids": tab_ids or [], "subtab_ids": subtab_ids or []}
    return await _post(ctx, "/api/export/preview", {"scope": scope,
                                                    "options": options})


@server.tool()
async def export_run(ctx: Context, tab_ids: list | None = None,
                     subtab_ids: list | None = None,
                     options: dict = {}) -> str:
    """Queue the export job; fails preflight errors up front. Poll get_job,
    then get_manifest('export')."""
    scope = {"tab_ids": tab_ids or [], "subtab_ids": subtab_ids or []}
    return await _post(ctx, "/api/export/run", {"scope": scope,
                                                "options": options})


@server.tool()
async def get_manifest(ctx: Context, kind: str = "export",
                       subtab_id: str | None = None) -> str:
    """kind='export': the record of the last export run (files + hashes +
    full tab/subtab/asset tree). kind='subtab': that subtab's library mirror
    (requires subtab_id) — the DB-independent recovery record."""
    if kind == "export":
        return await _get(ctx, "/api/export/manifest")
    if kind == "subtab":
        if not subtab_id:
            raise ToolError("kind='subtab' needs subtab_id")
        return await _get(ctx, f"/api/subtabs/{subtab_id}/manifest")
    raise ToolError("kind must be 'export' or 'subtab'")


@server.tool()
async def get_rules(ctx: Context) -> str:
    """Saved greying rules (the same JSON the Settings screen edits)."""
    return await _get(ctx, "/api/settings/greying_rules")


# ----------------------------------------------------------------- codes
@server.tool()
async def list_code_key_types(ctx: Context) -> str:
    """Code families (key types) with gift/secret/code counts. Needs
    codes.view - the Keys & codes screen permission."""
    return await _get(ctx, "/api/codes/key-types")


@server.tool()
async def create_code_key_type(ctx: Context, name: str, scheme: str) -> str:
    """Create a code family. scheme: symmetric (short typed codes, the
    shared secret ships in the game), toy_ecc (short pasted codes, only the
    public point ships) or rsa_file (signed JSON license files). Needs
    codes.write."""
    return await _post(ctx, "/api/codes/key-types", {
        "name": name, "scheme": scheme})


@server.tool()
async def list_code_gifts(ctx: Context, key_type_id: str) -> str:
    """One key type's detail: gifts, secret metadata (fingerprints only) and
    ledger stats."""
    return await _get(ctx, f"/api/codes/key-types/{key_type_id}")


@server.tool()
async def create_code_gift(ctx: Context, key_type_id: str, label: str,
                           kind: str = "", value_json: str = "") -> str:
    """Add a gift to the frozen-index catalog. value_json is the payload the
    game applies when redeeming (JSON text: 1000, "victory", {"item": "x"}).
    Needs codes.write."""
    value = None
    if value_json:
        try:
            value = json.loads(value_json)
        except json.JSONDecodeError:
            raise ToolError("value_json is not valid JSON")
    return await _post(ctx, f"/api/codes/key-types/{key_type_id}/gifts",
                       {"label": label, "kind": kind, "value": value})


@server.tool()
async def add_code_secrets(ctx: Context, key_type_id: str, secrets: str) -> str:
    """Paste secrets for a key type: hex lines (symmetric / toy_ecc),
    PEM private keys (rsa_file) or a JSON backup from the export button.
    Duplicates are skipped. Needs codes.write."""
    return await _post(ctx, f"/api/codes/key-types/{key_type_id}/secrets",
                       {"secrets": secrets})


@server.tool()
async def generate_code_secrets(ctx: Context, key_type_id: str,
                                count: int = 1) -> str:
    """Generate fresh secret material (random HMAC secret, toy-ECC keypair
    or RSA keypair, matching the key type's scheme). Needs codes.generate."""
    return await _post(ctx, f"/api/codes/key-types/{key_type_id}/secrets/generate",
                       {"count": count})


@server.tool()
async def issue_codes(ctx: Context, key_type_id: str, gift_id: str,
                      count: int = 1, valid_days: int | None = None,
                      expires_on: str = "", note: str = "") -> str:
    """Generate codes for a key type. expires_on (YYYY-MM-DD) wins over
    valid_days, which wins over the key type's default. rsa_file codes are
    returned as license JSON documents. Needs codes.generate."""
    body: dict = {"gift_id": gift_id, "count": count, "note": note}
    if valid_days:
        body["valid_days"] = valid_days
    if expires_on:
        body["expires_on"] = expires_on
    return await _post(ctx, f"/api/codes/key-types/{key_type_id}/issue", body)


@server.tool()
async def verify_code(ctx: Context, key_type_id: str, code: str) -> str:
    """Decode a code (or license JSON) against a key type's secrets:
    gift, expiry, serial, whether it is already in the ledger."""
    return await _post(ctx, f"/api/codes/key-types/{key_type_id}/verify",
                       {"code": code})


@server.tool()
async def list_issued_codes(ctx: Context, key_type_id: str, q: str = "",
                            burned: str = "", limit: int = 100) -> str:
    """The issuance ledger for one key type. burned: '' (all), 'true' or
    'false'. q filters the code text."""
    params = {"key_type_id": key_type_id, "limit": limit}
    if q:
        params["q"] = q
    if burned in ("true", "false"):
        params["burned"] = burned
    return await _get(ctx, "/api/codes/issues", params)


@server.tool()
async def burn_code(ctx: Context, issue_id: str, burned: bool = True) -> str:
    """Mark a ledger row burned (bookkeeping only: the game cannot see it).
    Needs codes.write."""
    return await _patch(ctx, f"/api/codes/issues/{issue_id}", {"burned": burned})


@server.tool()
async def import_codes(ctx: Context, key_type_id: str, text: str,
                       gift_id: str = "") -> str:
    """Adopt existing codes: plain code lines or a CSV (lightspeed's
    ledger.csv columns are accepted). Decodable rows fill gift/expiry/serial from the code
    itself when a matching secret is present; gift_id overrides the gift.
    Needs codes.write."""
    body: dict = {"text": text}
    if gift_id:
        body["gift_id"] = gift_id
    return await _post(ctx, f"/api/codes/key-types/{key_type_id}/import", body)


@server.tool()
async def delete_issued_code(ctx: Context, issue_id: str) -> str:
    """Delete one ledger row (the code keeps working in the game; only the
    record goes). Needs codes.delete."""
    return await _req(ctx, "DELETE", f"/api/codes/issues/{issue_id}")


# ----------------------------------------------------------------- admin
@server.tool()
async def check_integrity(ctx: Context, deep: bool = False) -> str:
    """Read-only DB <-> library audit (mirrors, dead links, strays)."""
    return await _req(ctx, "GET", "/api/admin/integrity",
                      params={"deep": "1" if deep else "0"})


@server.tool()
async def get_remote_status(ctx: Context) -> str:
    """State of the optional tailscale collaborator sidecar (PLAN §34/§35):
    {state: off|gated|waiting|needs-login|enrolled|error, url, login_url,
    hostname, detail}. Infrastructure-only: never keys. Needs users.manage
    (§37). This server never starts, stops, or configures the tunnel."""
    return await _req(ctx, "GET", "/api/remote/status")


def session_manager():
    """The manager bound to the CURRENT app lifespan (uvicorn boot or a
    TestClient context). Rebuilt per lifespan: the SDK forbids running one
    manager instance twice, and the test suite opens several lifespans in
    one process."""
    return CURRENT_MANAGER


CURRENT_MANAGER = None


def make_session_manager():
    global CURRENT_MANAGER
    from mcp.server.transport_security import TransportSecuritySettings

    # building the stock Starlette sub-app (discarded here) is what
    # instantiates the manager on the low-level server
    server.streamable_http_app(transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=False))  # LAN app: host pinning off
    CURRENT_MANAGER = server.session_manager
    return CURRENT_MANAGER

# MCP protocol

GAM ships a built-in MCP server. It is the agent-facing
side of the product: the everyday REST surface (structure, assets,
files, capabilities, vocab, scripts, export, integrity) wrapped as MCP
tools through the same code path. Admin tooling (rebuild, sync-all, the
XML import) stays REST/UI-only.

## Access model

- **Endpoint:** `/mcp` on the same origin as the app
  (streamable-HTTP transport, python `mcp` SDK served inside the FastAPI
  app, one session manager per app lifespan).
- **Auth:** HTTP Basic with any GAM account. The seeded
  `GAM_USER` / `GAM_PASSWORD` pair is just the first admin. Create a
  dedicated agent user on Utilities → Users and give it only the permission
  keys the agent needs. A browsing agent needs none. An anonymous `/mcp`
  request gets `401` with a `WWW-Authenticate: Basic` challenge.
- **Stdio bridge:** for clients that can only spawn a local process:

  ```bash
  python -m gam.mcp_stdio --url http://10.0.0.20:8420/mcp \
      --user gam --password gam
  ```

  needs the `mcp` package (run it from the container, or `pip install mcp`).
  Env fallbacks: `GAM_URL`, `GAM_USER`, `GAM_PASSWORD`, `GAM_TOKEN`.
- **No second implementation:** every tool calls the REST routes in-process
  (ASGI loopback) with your own Authorization header forwarded, so
  validation, status semantics, and auth are identical to the API. A 409
  collision surfaces as a tool error carrying the API's message. The
  permission middleware grades those same in-process calls, so
  limited accounts get `HTTP 403: permission denied - this account lacks:
  <key>` from exactly the tools their keys exclude.

## Tool inventory

64 tools, mirroring the REST surface:

| Area | Tools |
|---|---|
| Structure | `list_tabs`, `create_tab`, `create_subtab` (kind + `entry_fields` in one call) |
| Assets | `create_asset`, `get_asset`, `set_description`, `set_target_size`, `set_done`, `approve` (file or capability) |
| Files | `upload_file` (base64), `list_files`, `search_files` (library-wide, labelled), `get_file_raw_url`, `list_versions` / `get_version_raw_url` / `restore_version` / `delete_version` (the asset's replacement trail) |
| Objects | `search_objects` (tabs/subtabs/assets by name, labelled with kind + ref), `get_object` (resolve one obj_id), `search_library` (global search: names, labels, paths, descriptions and notes; `*` wildcard; `target` scopes one level; `filters=[{field, value}]` narrows on any field of `GET /api/search/fields`, e.g. `capability.payload`), `list_assets` (walk a subtab), `list_links` (cross-object obj_ref relationship map with `segment_kind` / `field_path` / `source_type_name` / `dangling` filters). These are the obj_ref target reads |
| Capabilities | `add_capability` (type by name or builtin key), `set_payload` |
| Values | `list_vocab`, `get_vocab`, `mint_vocab` (register a game var before use, with its `kind` (`int` (default) \| `string` \| `bool`) plus optional `note` and `description`), `rename_vocab` (cascades payloads + mirrors), `set_vocab_type` (re-type an unused var, 409 while in use), `set_vocab_note` / `set_vocab_description` (human comments on a value / namespace), `delete_vocab` (refuses built-ins and in-use). `list_vocab`/`get_vocab` are the unfiltered views. The Values screen's `?manageable=1` option (which hides the built-in rows of the structural namespaces `event_segment_kind` / `play_direction` / `text_format`) is a UI concern, not a tool parameter |
| Scripts | `write_godot_script`, `run_script`, `adopt_preview`, `add_image_as_reference`, `get_job` |
| Floorplans | `get_floorplan`, `save_floorplan` (aggregate with a revision guard), `list_floorplan_object_types`, `create_floorplan_object_type` (the global library), `list_floorplan_palettes`, `create_floorplan_palette` (saved groupings), `list_floorplan_portals` (find a partner id), `link_floorplan_portals` (1:1, same or another plan), `unlink_floorplan_portal` |
| Codes | `list_code_key_types`, `create_code_key_type` (symmetric / toy_ecc / rsa_file), `list_code_gifts` (one key type's detail), `create_code_gift`, `add_code_secrets` (secrets or a backup), `generate_code_secrets`, `issue_codes` (custom expiry), `verify_code`, `list_issued_codes`, `burn_code`, `import_codes` (plain lines or CSV), `delete_issued_code`. The generator lives in GAM; the export ships the verifier |
| Export | `export_preview`, `export_run`, `get_manifest` (`export` record or `subtab` mirror), `get_rules` |
| Ops | `check_integrity`, `get_remote_status` (tailscale sidecar enrollment state, needs `users.manage`) |

`initialize` returns the server's `instructions` field. The shipped
agent skill (`skill/SKILL.md`) covers the same ground for tools outside
MCP.

## Conventions the server expects you to follow

The instructions text ships from `app/gam/mcpserver.py` (internal plan citations stripped):

```text
GAM — Game Asset Manager. Hierarchy: tabs > subtabs (kind: image | text |
blank | floorplan) > assets. Every asset carries files (one final, N
references, generated previews) and capability instances (animation
strips/clips, text bodies, scripts, tags, custom types).

Hard conventions (violations are rejected, do not fight them):
- Typed names ARE the filenames: library/<tab>/<sub>/finals/<asset>.png.
  Names are unique case-insensitively per scope (tab: global; subtab: per
  tab; asset: per subtab); collisions return 409.
- Derivation-first art: a Godot/Python script capability renders by READING
  existing library files (contract: argv --out <png> --lib <root> [--base
  <file>], plus env GAM_CTX = a JSON file with {tab, subtab, asset, lib,
  out, final, base, inputs}: absolute resolved paths for the asset's own
  final and every named input; never hardcode library paths). base_file
  (file_ref payload key) binds any library file, and the inputs group
  binds named extras (ctx.inputs[alias]).
- Script outputs land as previews; adopt_preview replaces the final (the old
  one is version-archived), add_image_as_reference adds the preview to the
  asset's image list WITHOUT touching the final.
- Replacements are never destructive: a re-uploaded or adopted final keeps
  its superseded working copy + original on disk as <name>-vN.* siblings;
  the DB always points at the versionless canonical name. Every save pushes
  the same trail, document saves included (a document is asset content too),
  and an asset can have document-only versions. list_versions reads the trail,
  get_version_raw_url views one, restore_version makes an old version
  current (archiving today's as the next vN), delete_version trashes ONE
  version to library/.deleted/. Numbers are never reused downward: the next
  save is max+1. Retention (Settings -> version retention, per-asset
  override) can auto-purge old versions by count/age rules or a storage cap.
- Blank subtabs are entry tables: their entries are capability instances of
  the subtab-owned type; define fields once at creation
  (create_subtab entry_fields=[{key,type,...}]).
- Exports emit APPROVED work only for animation registries; export_preview
  shows the diff, export_run queues the job. Read get_manifest('export')
  after a run: it lists every written file with hashes; a game consumes
  animations.json (-> SpriteFrames) and text/<tab>/<sub>/<asset>.json.
- Jobs (run_script, export_run) are async: poll get_job until status is
  succeeded/failed/cancelled.
- Game variables are registered values (vocab game_var): mint_vocab first
  (kind: "int" | "string" | "bool" - pass "int" for math deltas, "string"
  for text vars, "bool" for flags), then use the value as an event segment
  param; unknown vars are rejected and amounts must match the variable's
  type; set_vocab_type retypes an unused var; the Values screen
  / /api/vocab lists them with their kinds. Namespaces carry a human
  description and each value an optional note:
  set_vocab_description / set_vocab_note write them, list_vocab reads them.
- Accounts are multi-user with granular permissions. Your Basic
  credentials select the account. Reads are always allowed, and every
  mutation needs the permission key the route demands (403 "permission
  denied - this account lacks: <key>"). Prefer a dedicated agent account:
  a browsing agent gets zero permission boxes, a building agent only the
  keys it needs. GET /api/perms lists the registry. The Utilities > Users
  screen mints accounts.
- Event flow rows may point at a library OBJECT (tab, subtab or asset)
  with a target field: the payload stores {"obj_id": uuid}; find ids via
  search_objects / list_assets / list_tabs, resolve via get_object.
  Exports carry the resolved name locator; deleting a target leaves a
  dangling pointer that check_integrity reports.
- list_links maps every cross-object obj_ref relationship (any capability
  type). One query shows source -> target (tab/subtab/asset), the edge's
  segment_kind/field_path, and dangling refs; the DB view object_links
  answers the same as a single SQL query. The Links screen draws it as a
  filterable diagram, and asset rows carry a smaller Links panel.
- search_library is the global search: q matches names, labels, paths,
  descriptions and notes of every table ('*' is a wildcard), target scopes
  one level, and filters=[{field, value}] narrows on any field listed by
  GET /api/search/fields (capability.payload searches capability data).
  The narrow reads search_objects / search_files stay for pickers.
- Remote collaborator access runs through a tailscale sidecar that stays inert until two consents hold: hardened
  passwords and the Settings remote-access switch. No host file exists
  and no service restart is needed. get_remote_status (needs
  users.manage) reports the enrollment state, nothing more. This server
  never starts, stops, or configures the tunnel.
- Redeemable codes live under Utilities > Keys & codes: key types own a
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
- Floorplans are their own subtab kind backed by a GLOBAL object
  library (cell | edge | overlay types, each with a colour, an optional
  linked asset and an optional glyph), named palettes as saved selections,
  and a per-asset plan of cells (one type each), edges (one object per
  border), in-cell overlays (max 4 per cell, single/many/large), portal
  markers and tagged spawn points. A spawn has a trigger, a runtime
  envelope and a weighted pool of tab/subtab/asset targets. Its mechanism
  is an Event flow validated like a capability payload. Types carry
  movement data: cell passable, edge blocks movement / blocks sight / door.
  get_floorplan / save_floorplan use a revision guard: a stale save is
  refused, reload first. Portal markers pair 1:1 (same plan or across
  plans) through link_floorplan_portals; the pair colour is shared. Exports
  always emit the plan JSON. Every export also ships the Godot
  loaders under godot/ (gam_animations / gam_text / gam_events /
  gam_floorplan, toggled by the emit_godot_* options, on by default).

Full documentation ships in the app's Manual: pages at
/wiki/overview.md, /wiki/concepts.md, /wiki/storage.md, /wiki/db-schema.md,
/wiki/json-outputs.md, /wiki/api.md, /wiki/scripts.md, /wiki/mcp.md,
/wiki/ops.md, /wiki/codes.md on this server's origin.
```

In practice, beyond that text:

- `search_files` is how you find the file ids to bind as `base_file` /
  `file_ref` values ([Script runners](scripts.md)).
- `search_objects` / `list_assets` / `list_tabs` find the ids to bind as
  `obj_ref` targets. `get_object` resolves one back (event rows acting on
  other objects).
- A blank subtab's owned entries type is named `<tab>/<sub> entries`.
  Rename registered values through `rename_vocab` (the server cascades
  into payloads and re-syncs mirrors), never by hand-editing payloads
  ([Core concepts](concepts.md)).
- `approve(target="capability"|"file", ...)` is the gate on what reaches
  the game ([JSON structures](json-outputs.md)).
- Recovery: `get_manifest(kind="subtab")` reads a folder mirror and
  `check_integrity` reports gaps, but `POST /api/admin/rebuild` stays
  REST-only ([On-disk layout](storage.md)).
- The completion report (`GET /api/reports/completion`, needs
  `report.view`) and the approval history have no MCP tool. Agents read
  review state per asset through the asset tools.

## Worked MCP session (what the smoke does)

`create_tab` → `create_subtab(kind="blank", entry_fields=[...])` →
`create_asset` → `add_capability` (an entry) → `set_payload` →
`set_description`/`set_target_size` → `run_script` + `get_job` +
`adopt_preview` on an image subtab → `approve` → `export_run` →
`get_manifest("export")` and assert the asset paths. The suite
(`app/tests/test_m6_mcp.py`) also asserts 409 collisions surface as tool
errors and that the stdio bridge proxies `tools/list` + `tools/call`
faithfully.

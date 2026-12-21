---
name: gam
description: Operate a GAM (Game Asset Manager) server over its REST API or built-in MCP endpoint - author tabs/subtabs/assets, attach capabilities (sprite strips, animation clips, text bodies, entries, generation scripts), export the asset tree for Godot, and recover the database from the library mirrors. Use when working with a GAM instance (default http://localhost:8420) or its exported output/ folder.
---

# GAM - Game Asset Manager, agent playbook

GAM is a containerized asset manager: **tabs → subtabs → assets**, where
every subtab is one kind (`image`, `text`, `blank`) and everything addable
on an asset is a **capability** instance of a type (built-ins + user
types). It ships a built-in MCP server, so prefer MCP tools when you have
them; otherwise the REST API with HTTP Basic is the same surface (identical
validation and errors).

Connection: `GAM_USER`/`GAM_PASSWORD` (default `gam`/`gam`) seeds the first
admin account. Agents should run under their own users (rule 9, PLAN §33).
Port 8420.
MCP: streamable HTTP at `/mcp`, or spawn `python -m gam.mcp_stdio --url
http://<host>:8420/mcp`. `search_library` is the global search (q over
names/labels/paths/descriptions/notes, `*` wildcard, `target` level,
`filters=[{field,value}]` on any field of `GET /api/search/fields`).
Full docs ship inside the app: fetch
`http://<host>:8420/wiki/<page>.md` (public files; pages: overview,
concepts, storage, db-schema, json-outputs, api, scripts, mcp, ops).

## The rules that never bend

1. **Typed names ARE the filenames.** An asset `hero` in tab `icons`,
   subtab `hud` lives at `library/icons/hud/finals/hero.png`. Uniqueness is
   case-insensitive per scope (tab: global, subtab: per tab, asset: per
   subtab). A collision is a `409` with a helpful message - pick another
   name; never try to work around it.
2. **Ids are invisible to you.** uuids are internal; everything addresses
   by name or by the ids returned in API responses. Library mirrors
   contain no ids at all.
3. **Kind governs defaults, not walls.** Any asset can take files and any
   capability regardless of its subtab's kind.
4. **Entries are capabilities.** A `blank` subtab owns an entry type named
   `<tab>/<sub> entries`; create an entry = `POST /api/assets/{id}/
   capabilities/{type_id}`. The owned type's id comes from
   `GET /api/capability-types?include_owned=true` (without the flag only
   global types list) or from `add_capability` by type NAME over MCP.
   Field schema entries look like
   `{"key": "title", "type": "text"}` (types: text, long, int, num, bool,
   scalar, color, size, range, vocab, tags, file_ref, obj_ref, group).
5. **Derivation first.** Generation scripts must READ existing library art
   and transform it - tint, recolor, overlay - not draw from scratch. A
   `file_ref` (`base_file`, an Event `image` slot, or a custom field) is
   **library-wide**: resolve ids with `GET /api/files?q=<name>`, store
   `{"file_id": uuid}`. At run the script reads env `GAM_CTX` (a JSON
   context file with absolute, rename-safe `out`/`final`/`base`/`inputs`
   paths) rather than hardcoding the hidden layout.
   See [godot-script-recipes.md](godot-script-recipes.md).
   Event rows can additionally name a game OBJECT: an `obj_ref` field
   (`target` on flow segments, PLAN §30) stores `{"obj_id": uuid}` of any
   tab/subtab/asset - find ids with `GET /api/objects?q=<name>`
   (`search_objects`) or `list_tabs` + `list_assets`, resolve with
   `GET /api/objects/{id}`. Unknown ids reject 422 `ownership`; a target
   deleted later is integrity-report `dangling_obj_ref`, never a write
   block.
   Starter capabilities are auto-seeded per kind (`tags` on image/text
   assets, `text_body` on text assets): PATCH the existing instance
   rather than POST a duplicate (409 on singletons).
6. **Approved-only, where it matters.** `animations.json` exports approved
   strips + clips only; approval flags gate review state. Export resizes
   finals to each asset's `target_w/h` when set.
7. **Nothing is deleted from the library.** Removed paths move to
   `library/.deleted/`; rebuild offenders to `library/_invalid/`.
8. **Game variables are registered values** (vocab `game_var`, PLAN
   §24) and they are **typed** (PLAN §25): pass `kind` (`int` |
   `string` | `bool`; the default is `int`) when you `mint_vocab` -
   `POST /api/vocab {vocab, value}`. An Event effect/gate `param` must
   be registered before you reference it: unregistered vars reject 422
   `vocab_unknown` (an empty param stays valid). An `amount` whose JSON
   type contradicts the var's kind rejects 422 `var_type` (number =
   delta/threshold, string = assignment/equality, bool = set-to/
   equality; an empty amount stays valid). Retype with
   `PUT /api/vocab/{id}/type` (`set_vocab_type`) - 409 while the value
   is in use. Rename with `PUT /api/vocab/{id}`
   (`rename_vocab`) - the server cascades into payloads and re-syncs
   mirrors; never hand-edit payloads to rename. In-use and built-in
   values cannot be deleted (409). `GET /api/vocab` lists namespaces
   with usage counts, each var's kind, the namespace `description` and
   per-value `note` (PLAN §29) - plain comments, never part of payloads
   or exports. Write them with `PUT /api/vocab/description/{vocab}`
   (`set_vocab_description`) and `PUT /api/vocab/{id} {note}`
   (`set_vocab_note`); describe a namespace before its first value and it
   stays listed (that is the manual-create flow). Prefer registered
   notes over minting near-duplicate variable names.

9. **Accounts carry permissions** (PLAN §33). Your Basic credentials
   select an account. Every GET is open to any signed-in account, and each
   mutation needs a permission key (`GET /api/perms` is the registry:
   `library.write/delete`, `files.write/delete`, `caps.write/delete`,
   `vocab.write/delete`, `run.godot`, `run.python`, `export.run`,
   `export.prune`, `settings.write`, `admin.rebuild`, `admin.backup`,
   `users.manage`. `*` covers all of them). A denial is `403
   {"detail":{"permission":"<key>"}}`. Do not retry it: ask for the key or
   run with an account that has it. Agents should get their own user (the
   admin mints it at Utilities → Users): a reader needs no keys, a builder
   only what it uses.

10. **Floorplans are relational, not one JSON blob** (PLAN §47). A
    `floorplan` subtab's assets are cell maps. Object types are a GLOBAL
    library (`GET /api/floorplan/object-types`), palettes are saved
    groupings, and each plan selects the types it uses. Read
    `GET /api/assets/{id}/floorplan` (`get_floorplan`) and save the same
    aggregate back with its `revision` (`save_floorplan`): a stale
    revision is a 409 by design, reload and merge. One cell type per cell,
    one object per border, at most four in-cell objects covering a cell.
    A type's link to another asset is a real FK (`linked_asset_id`);
    exports carry the resolved name path, never the uuid. Portals are named
    markers paired 1:1 (`link_floorplan_portals`), and the pair colour is
    stored once so both ends match. Types also carry movement data (a cell
    `passable`, an edge `blocks_movement` / `blocks_sight` / `is_door`).
    Spawn points are tagged rows with a trigger, a runtime envelope and a
    weighted pool of tab/subtab/asset targets. Each carries an Event
    `mechanism` payload validated against the Event schema. The plan's
    spawn tags are usable as `game_var` values inside those flows.
11. **Codes are generated in GAM, verified in the game** (PLAN §61).
    Utilities → Keys & codes holds key types, each with a frozen gift catalog,
    secrets and a ledger. MCP covers it: list_code_key_types,
    create_code_key_type, list_code_gifts, create_code_gift,
    add_code_secrets, generate_code_secrets, issue_codes, verify_code,
    list_issued_codes, burn_code, import_codes, delete_issued_code. The
    export ships `codes/<key_type>.json` plus `godot/gam_codes.gd`
    (verifier and a redeem UI with code entry and license file upload).
    Never embed a private key in a game: toy_ecc and rsa_file exports
    carry public material only. Symmetric secrets DO ship, and toy_ecc
    rides a deliberately small curve. The first two tiers are friction
    against cheating, not security. Only rsa_file holds against a
    motivated forger.

## Task recipes (REST forms; MCP tools in parentheses)

- Explore: `GET /api/tabs` for the tree, `GET /api/subtabs/{id}/assets`
  for rows with `files` + `caps` (`list_tabs`, `get_asset`).
- Create structure: `POST /api/tabs {name, kind}` then
  `POST /api/tabs/{id}/subtabs {name, kind, entry_fields?}`
  (`create_tab`, `create_subtab`). Tabs start empty; define blank entry
  fields at subtab creation in the same call.
- Upload art: multipart `POST /api/assets/{id}/files` with `role=final`
  or `reference` (`upload_file`, base64). Originals archive untouched.
  Replacing a final is never destructive (PLAN §31): the old working copy
  + original survive beside the canonical file as `<name>-vN.*`; the DB,
  mirrors and exports only ever reference the versionless name. Every save
  pushes the same trail, document saves included (a version can hold only a
  document). Read it with `list_versions`, view bytes via
  `get_version_raw_url`, roll back with `restore_version`, remove one with
  `delete_version`. Numbers are max+1, never reused downward; retention
  rules can trim the trail automatically.
- Animate: add `sprite_strip` (frame_count, frame_size, rows...) then
  `animation_clip` instances (start_col/row, frame_count, duration, loop);
  adding a clip auto-creates the strip. Approve both before export
  (`add_capability`, `approve`).
- Generate: `write_godot_script` (or a `python`-runner type); pick a
  library-wide `base_file`/`inputs` via `GET /api/files?q=`; the run reads
  env `GAM_CTX` for resolved paths. Queue with
  `POST /api/capability-values/{id}/run` (`run_script`), poll
  `GET /api/jobs/{id}` (`get_job`), then either `POST /api/files/{id}/adopt`
  (`adopt_preview`, replaces the final) or `POST /api/files/{id}/add_image`
  (`add_image_as_reference`, a new image, final untouched).
- Export: `POST /api/export/preview` then `/api/export/run`
  (`export_preview`, `export_run`), poll the job, read
  `GET /api/export/manifest` (`get_manifest("export")`).
- Map a floorplan: create a `floorplan` subtab, then read/save
  `/api/assets/{id}/floorplan` (`get_floorplan` / `save_floorplan`).
  Reuse the global object library and union a palette's type ids into
  `type_ids` to apply it. Export writes the plan JSON, and every export
  ships the loaders under `godot/` (`gam_floorplan.gd`'s `build()` draws
  exported art by default, factories override). The optional
  `godot-addon/` package wraps them with a `GamMap` node and
  `GamRuntime`.
- Issue codes: create a key type (`create_code_key_type`), add gifts
  (`create_code_gift`) and secrets (`add_code_secrets` or
  `generate_code_secrets`), then `POST /api/codes/key-types/{id}/issue
  {gift_id, count, valid_days?}` (`issue_codes`). Check one with the verify
  route (`verify_code`), read the ledger with `list_issued_codes`, and
  adopt old codes with `import_codes` (plain lines or CSV).
- Consume output: see [manifest-schema.md](manifest-schema.md) for every
  output file, including building Godot `SpriteFrames` from
  `animations.json`.
- Recover / audit: `GET /api/admin/integrity` (`check_integrity`); mirrors
  are rewritten automatically; `POST /api/admin/rebuild
  {confirm: "REBUILD"}` reconstructs the DB from `library/` alone.

## Verification habit

After mutations, `GET /api/tabs` (structure) or the asset's row (content)
to confirm, and `GET /api/subtabs/{id}/manifest` to see the recovery
mirror. Before declaring an export consumed, check its `manifest.json`
`files[]` list for the exact paths you loaded.

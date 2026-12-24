# API protocol

One origin (port 8420 by default) serves the app shell (including this
manual), `/api/*`, the MCP endpoint at `/mcp`, and Swagger UI at
`/api/docs`. Everything is JSON except uploads (multipart) and the raw
image stream at `/api/files/{id}/raw`.

## Authentication

Multi-user accounts with per-account permissions. Accounts live
in the `users` table. Env `GAM_USER` / `GAM_PASSWORD` (default `gam`/`gam`)
only seed the first admin (wildcard `*` permissions) when the table is
empty. The admin creates everyone else under Utilities → Users.

| Client | How |
|---|---|
| Browser | `POST /api/login {"user","password"}` sets the HttpOnly `gam_session` cookie (30 days) |
| API scripts | `Authorization: Basic base64(user:password)` |
| API scripts | `Authorization: Bearer <session token>` (same derived value as the cookie) |

The cookie/bearer value is `sha256("gam-session|<user>|<password>")`. The
raw password never sits in browser storage, and a password change or rename
invalidates that account's live sessions (other accounts keep theirs).

**Permissions.** Every signed-in account may read, with a few GET exceptions:
the account list `GET /api/users` (admin-only), the completion report
`GET /api/reports/completion` (`report.view`), the Keys & codes screen and its reads
(`codes.view`), and raw code secrets (`codes.secrets`). Each mutating
route demands a key from one registry: `library.write/delete`,
`files.write/delete`, `caps.write/delete`, `vocab.write/delete`,
`review.approve`, `report.view`, `run.godot`, `run.python`, `export.run`,
`export.prune`, `settings.write`,
`admin.rebuild`, `admin.backup` (the db-dump export option), `users.manage`,
`codes.write/generate/delete`, plus `*` = all. Unmapped future routes
default to `*` (fail closed).
Denials: `403 {"detail": {"message": "Insufficient permissions.",
"permission": "<key>"}}` (any-of routes list `"a | b"`). The MCP endpoint
wraps these same routes, so a tool call on a limited account reports the
missing key as a tool error. Registry: `GET /api/perms`.

Only `/api/*` is guarded. Public paths: `/api/health`, `/api/login`,
`/api/meta`, and `/api/users/me` (answers `null` when anonymous, so the
shell can render before sign-in). Frontend assets (including this wiki) are
served without auth, and no data flows through them. Network posture: LAN only
(see [Running & ops](ops.md)).

## Conventions

- Errors: `401 {"detail": "Authentication required."}`,
  `409 {"detail": "<message>"}` (conflicts, not-found as message, unsafe
  deletes) and `422 {"detail": {"validation": [{"field","code","message"}]}}`
  per-field. `ApiError.fieldErrors()` in the frontend maps the list.
- Names go through ONE validator: NFC normalize, then store lowercase
  with space runs folded to `_`. It rejects
  `/ \ : * ? " < > |`, control chars, names ending in a dot, all-dot
  names and reserved DOS basenames CON/PRN/AUX/NUL/COM1-9/LPT1-9.
  Limits: max tab/subtab/template 64, asset 120, derived library path
  ≤ 200 chars, case-insensitive uniqueness per scope. `GET /api/meta`
  ships the machine-readable ruleset (`ruleset.forbidden_chars`,
  `reserved_basenames`, `max_length`, `uniqueness_scope`, `db_check`) so
  client-side checks cannot drift.
- Sorting: gap-based `sort_order`. Reorder endpoints take
  `{"ids": [ordered uuids]}` and renumber by `(i+1)*1000`.
- Autosave pattern: single-field PATCH on blur. Mutated images are
  cache-busted as `/api/files/{id}/raw?t=<updated_at|sha256>`.
- DELETE with a JSON body: browsers/fetch are fine. httpx's `.delete()`
  takes no json, so use `.request("DELETE", url, json=...)`.

## Endpoints

### Meta & auth

| Method | Path | Notes |
|---|---|---|
| GET | `/api/health` | `{status, version, db: up\|down}` (503 when db down) |
| GET | `/api/meta` | version, `auth_required`, ruleset, library/output paths, godot info, the `mdns` announcement block `{enabled, service_name, server_host, port, url, role}` (plus `running` only in `role=self`), `instance` `{name, display_name}` for the banner label (the instance name `GAM-<stack>` and the effective display name: the Settings override, falling back to the instance name), and `floorplan` `{max_dim}` (the Settings dimension cap) |
| GET | `/api/revision` | opaque library fingerprint for the SPA's change poll: `{rev}` changes on any create, update or delete in the account's visible tabs (row counts plus newest timestamps, no payloads) |
| POST | `/api/login` | `{user, password}` → sets `gam_session` cookie |
| POST | `/api/logout` | clears the cookie |
| GET | `/api/users/me` | `{username, perms, must_change, prefs}` or `null` when anonymous |
| PUT | `/api/users/me/password` | `{current, new}` self-service. Kills the old session token |
| PATCH | `/api/users/me/prefs` | `{editor?}` per-account preferences (any signed-in account, own row only). `editor` is `prompt`, `piskel` or `pixelorama`, anything else → 422 |
| GET | `/api/perms` | the permission registry `[{key,label,group,hint}]` (UI grid source) |
| GET | `/api/users` | list accounts (`users.manage`) |
| POST | `/api/users` | `{username, password, perms?}` → 201. Bad name, short pw or unknown key → 422, a case-insensitive duplicate → 409 |
| PATCH | `/api/users/{id}` | `{username?, password?, perms?}` (`users.manage`, demoting the last manager → 409) |
| DELETE | `/api/users/{id}` | (`users.manage`, deleting the last manager → 409) |
| GET | `/mcp.json` | public agent connection document: `{name, url, auth, mode, stdio, tools, skill_url, prompt, prompt_offline}`. `url` follows the request origin, `mode` is the live MCP switch (`off` \| `read_only` \| `full`), `tools` is the live MCP registry count, `stdio` is the bridge command. Carries no credentials |
| GET | `/skill/{file}` | public read-only copy of the shipped `skill/` folder: `SKILL.md`, `godot-script-recipes.md`, `manifest-schema.md` |

### Tabs

| Method | Path | Notes |
|---|---|---|
| GET | `/api/tabs` | full tree: tabs with nested `subtabs[]` (id, name, kind, display, sort_order, asset_count) |
| POST | `/api/tabs` | `{name, kind}`. Kind only prefills subtabs. `entry_fields` here → 409. Makes NO subtab and NO folders |
| PATCH | `/api/tabs/{id}` | `{name?, kind?, notes?}`. Renaming moves `library/<tab>/` in the same transaction |
| DELETE | `/api/tabs/{id}` | needs ZERO subtabs (else 409). No confirm body: empty tabs delete outright. A stray JSON body is ignored - except when a spawn pool entry targets the tab: then 409 `needs_confirmation` and the retry needs `{"confirm": "<tab name>"}` (a wrong name is 422) |
| POST | `/api/tabs/reorder` | `{"ids": [...]}` |
| GET | `/api/counts` | per-subtab + global `{total, with_final, done, done_px, total_px}` (pixel-weighted meters, `done` = assets whose done checkbox is on, used by the tab buttons' `x/y (n%)` label) |

### Subtabs

| Method | Path | Notes |
|---|---|---|
| POST | `/api/tabs/{id}/subtabs` | `{name, kind?, entry_fields?, template_id?}`. Creates the library folder tree and the owned entries type when kind=blank (image/text get an owned fields type only when `entry_fields` is supplied). Bad `kind` or template → 409 |
| PATCH | `/api/subtabs/{id}` | `{name?, kind?, display?, config?, entry_fields?}`. `entry_fields` creates/updates the owned type and backfills singleton instances (non-fitting payloads are reported, never rewritten) |
| DELETE | `/api/subtabs/{id}?mode=delete\|reassign&target=<subtab_id>` | content-bearing subtabs: first call returns 409 `needs_confirmation` (its detail carries `confirm_value` = the subtab name), the second needs body `{"confirm": "<exact subtab name>"}`. Empty confirm re-409s, a wrong name is 422. Reassign moves assets but still purges owned entries. A spawn pool entry targeting the subtab joins the same popup and is dropped on confirmation |

(There is no separate subtab reorder endpoint. Subtabs order by
`sort_order` assigned at creation.)

### Assets

| Method | Path | Notes |
|---|---|---|
| GET | `/api/subtabs/{id}/assets` | list. Each row carries the live edit lock `checkout: {username, since}` or null, and - when greying rules are saved - the server-evaluated verdict `rule: {grey, collapse}` |
| GET | `/api/subtabs/{id}/manifest` | the subtab's library mirror as the DB sees it now ([On-disk layout](storage.md)) |
| POST | `/api/subtabs/{id}/assets` | `{name, description?}` |
| PATCH | `/api/assets/{id}` | `{name?, description?, done?, target_w?, target_h?}`. Renaming moves files |
| DELETE | `/api/assets/{id}` | rows cascade, paths → `library/.deleted/`. When a spawn pool entry targets the asset: 409 `needs_confirmation` listing the plans, retry with `{"confirm": "<asset name>"}` (wrong name 422) drops the entries and deletes |
| POST | `/api/assets/move` | `{asset_id, target_subtab_id}`. The name is re-validated in the destination, and files move |
| POST | `/api/subtabs/{id}/assets/reorder` | `{"ids": [...]}` |

### Files

| Method | Path | Notes |
|---|---|---|
| GET | `/api/assets/{id}/files` | rows for an asset |
| GET | `/api/files` | library-wide file search for file_ref pickers: `?q=<name>&role=<r>&limit=<n>` (previews excluded unless `role=preview`). Each row carries `label` = `tab / subtab / asset · role · file` |
| GET | `/api/files/{id}` | one labelled file row (picker re-displays a stored reference), 409 if unknown |
| GET | `/api/assets/{id}` | one asset with its `files` + `caps` (ids included) and the live `checkout` lock |
| POST | `/api/assets/{id}/checkout` | take or renew the advisory edit lock (`files.write` + edit access). 409 names the holder while a fresh lock exists, a stale one (no heartbeat for 2 min) is taken over |
| POST | `/api/assets/{id}/checkout/release` | cancel the lock, whoever holds it (`files.write`; the UI confirms first). POST so a page-close beacon can send it |
| GET | `/api/objects` | search for obj_ref pickers: `?q=<name>&limit=<n>` (1-200) returns tabs, then subtabs, then assets whose name matches, each as `{id, kind: tab\|subtab\|asset, ref: "Tab[/Sub[/asset]]", tab, subtab?, asset?, label}` |
| GET | `/api/objects/{id}` | resolve one `{"obj_id": uuid}` to that same locator (with `tab_id`/`subtab_id` so the UI cascade can re-expand), 409 if no table has the id (a deleted target) |
| GET | `/api/links` | cross-object obj_ref relationship map. Filters: `asset_id` (either side), `source_asset_id`, `target_id`, `tab_id` (either side), `source_tab_id`, `target_tab_id`, `source_type_key`, `source_type_name`, `segment_kind` (`effect`, `requirement`, and so on, or `field` for custom obj_ref fields), `target_kind`, `dangling`, `limit` (1-2000). Returns `{links:[...]}` with source asset/type/value, target object (or `dangling: true`), `target_ref`, and edge provenance (`field_key`, `field_path`, `segment_kind`). Backed by the `object_links` DB view |
| GET | `/api/remote/status` | tailscale sidecar enrollment view for the Settings wizard: `{state: off \| gated \| waiting \| needs-login \| enrolled \| error, url, login_url, hostname, version, age_s, detail, reason, gate: {password, toggle}}`. Built from the sidecar's mirrored files, keys never surface. Needs `users.manage` (the enrollment link is an admin act) |
| GET | `/api/remote/banner` | the narrow tunnel flag every signed-in account may read: `{active, hostname, url}` only, never the login URL. Drives the full-width banner in the shell |
| GET | `/api/remote/enabled` | the remote-enrollment toggle (`{enabled}`), default off |
| POST | `/api/remote/enabled` | flip the toggle, body `{"enabled": bool}`, `users.manage`. The resident sidecar reacts within ~5 s, no restart |
| POST | `/api/assets/{id}/files` | multipart: `file` + `role` (`reference` or `final`) + optional `source` (text Piskel JSON) or `source_file` (binary editor document of any kind GAM knows), final only. ≤ 25 MB for images, per-kind caps for documents, PNG/JPEG/WebP/GIF/ICO/BMP decode-tested, working copy stored as PNG. `file` may be OMITTED when `source_file` is a document: the document is stored untouched as the final's original and flattened to its working PNG (the asset's one content) - a font renders a specimen, audio a waveform, a `.blend`/`.bbmodel` needs the PNG sent with it. A final re-upload is non-destructive: the replaced working copy + original are RENAMED in place to `<name>-vN.*` siblings. The new upload takes the canonical names, and `approved` resets. The response row carries `version` (`vN`) when the save archived a previous one |
| GET | `/api/assets/{id}/source` | the asset's editable document: the final's original when it is a document, else a legacy source row. `x-source-kind` names the format (Piskel JSON, `.pxo`, `.kra`, `.blend`, `.aseprite`, `.bbmodel`, `.ttf`, `.wav`, ...), 409 when there is none |
| GET | `/api/assets/{id}/source.png` | a flattened PNG framesheet of the document, one row of frames, for thumbnails and editors that cannot read the stored format. Headers carry `x-source-kind`, `x-frame-width`, `x-frame-height`, `x-frame-count`. When the document is the final's original, the final's working copy is already the render. 409 without a document, 422 when it cannot be rendered |
| PUT | `/api/assets/{id}/source` | legacy source slot: save a document without touching the final, 422 when it is not a document kind GAM knows (its per-kind cap applies). The previous source is archived as the next version first (identical bytes are a no-op), returns `{ok, path, kind, bytes, version}`. Editors now upload documents as finals instead |
| DELETE | `/api/assets/{id}/source` | clear a legacy source (the file goes to `.deleted/`, the `-vN` trail stays) |
| GET | `/api/assets/{id}/retention` | `{global, override, effective}` version-retention policies (override null = inherit) |
| PUT | `/api/assets/{id}/retention` | `{retention: {...}\|null}` sets or clears this asset's override, then applies it. `files.write` to widen, `files.delete` when the change may purge |
| PATCH | `/api/files/{id}` | `{approved?, ordinal?}` |
| POST | `/api/files/{id}/transform` | `{op: rot90\|rot180\|rot270\|mirrorH\|mirrorV\|reset}` (reset = re-derive from original) |
| POST | `/api/files/{id}/adopt` | preview → final: the same replacement (replaced pair archived as `<name>-vN.*`), returns `archived_previous_to` |
| POST | `/api/files/{id}/add_image` | preview → a NEW `reference` image in the asset list (`refs/<asset>/<nn>-*.png`). The final is untouched, re-adding accumulates slots |
| DELETE | `/api/files/{id}` | unlinks archive too (both go to `.deleted/`, and for a final its `-vN` trail is trashed with it) |
| GET | `/api/files/{id}/raw` | streams bytes, the frontend appends a `?t=` cache-buster |
| GET | `/api/assets/{id}/versions` | the asset's trail `{n, label, path, original_path, source_path, has_final, bytes, mtime}` (disk scan, no DB rows; works with no game art, document-only versions included) |
| GET | `/api/assets/{id}/versions/{label}/raw` | one archived version as an image: its game art, or its document flattened to PNG (`label` = `v1`, `v2`, ..., 422 on bad shape, 409 unknown) |
| GET | `/api/assets/{id}/versions/{label}/source` | the stored document of that version, 409 when none |
| POST | `/api/assets/{id}/versions/{label}/restore` | make vN current again: the current content it replaces is archived as the next `-vN`, the archive is copied back (nothing is moved or destroyed). A document-only version restores the document and leaves the game art |
| DELETE | `/api/assets/{id}/versions/{label}` | trash ONE version (its game art, original and source) to `.deleted/`. No renumbering: the next save is max+1 |
| DELETE | `/api/assets/{id}/versions` | bulk trash: body `{"labels": ["v1", "v3"]}`. One unknown label refuses the whole request (409) before any file moves; duplicates collapse; returns `{ok, labels, trashed}` |
| POST | `/api/assets/{id}/raster` | `{ops: [{op, args?}], save?}` server-side bulk image edits on the asset's current game art, no browser. Ops: `resize {w,h,nearest?}`, `crop {x,y,w,h}`, `scale {factor}` (nearest), `flip {axis: h\|v}`, `rotate90` (clockwise), `recolor {from,to}` (exact RGBA hex), `palette_map {palette: ["#rrggbb", ...]}` (nearest colour, alpha kept, transparent pixels stay), `split_frames {frame_w,frame_h,direction}` and `compose_frames` (sheet to frames and back, `direction` h row-major or v column-major), `add_frame {index}` (blank), `trim {transparent?}`. Strict: unknown ops or args, mistyped values, sizes over 8192 px and empty results are 422. `save=false` returns `{count, frames: [{width,height,bytes,png_base64}], ...}` with the single frame's fields also at top level. `save=true` uploads the one result as the new final (the previous one is version-archived, needs `files.write`) and returns `{ok, asset_id, saved, width, height, bytes, file}`. Preview needs view access |

### Editors

The relay drives a hosted editor page over one WebSocket. Mutations need
`editor.control`, and a save also needs `files.write` because it writes
through the upload pipeline. Reads stay open.

| Method | Path | Notes |
|---|---|---|
| GET | `/api/editor/sessions` | connected editor pages: `[{asset_id, editor, role, user_id, username, ops, pending, connected_s}]` |
| POST | `/api/editor/{asset_id}/open` | focus the asset's page (sends it `{"t":"open","asset"}`). Body `{editor?}` names the expected editor, 409 when another one is connected. 409 with the session list when nothing is connected |
| POST | `/api/editor/{asset_id}/edit` | `{ops: [{op, args?}], mode?}` sends one op batch. `mode`: `auto` (live page first), `live` or `headless` (a worker page). Returns `{ok, asset_id, editor, role, result}`. 409 without a session or for an op the page does not advertise, 504 when the page stays silent for 30 s (`GAM_EDITOR_TIMEOUT`), 502 when the editor fails the op |
| GET | `/api/editor/{asset_id}/png` | asks the page for `export_png`, returns JSON `{asset_id, editor, png_base64, bytes}` (never a binary body). 409 without a session |
| POST | `/api/editor/{asset_id}/save` | asks the page to save, then uploads the bytes like `POST /api/assets/{id}/files`: a PNG signature becomes the game art, a document the final's original. Returns `{ok, asset_id, kind: png\|document, file}` |

`/ws/editor` is the page side of the same relay. The GAM session cookie
authenticates it and the first frame is
`{"t":"hello","editor","asset","ops","role"}` (`role`: `live` or
`worker`), answered by `{"t":"ready",...}`. GAM sends
`{"t":"op","id","ops"}` and the page answers
`{"t":"result","id","ok","result"|"error"}` or, for `export_png`,
`{"t":"png","id","data"}`. A `{"t":"ping"}` heartbeat goes out after 15 s
of silence and three unanswered pings close the socket. Close codes:
4401 anonymous, 4400 bad hello or non-JSON frame, 4403 no access to the
asset's tab, 4408 heartbeat lost. The full protocol is in
[MCP protocol](mcp.md).

A headless worker authenticates with the shared secret in
`GAM_EDITOR_WORKER_TOKEN` instead of a cookie, sent as
`Authorization: Bearer <token>` or `?token=<token>`. A token connection
may only register `role: worker`, and its hello must name the account it
acts for, `"user_id": "<uuid>"`. The session belongs to that user, so tab
scopes are checked for them. An empty `asset` is allowed for a pool
controller: it advertises editor names in `ops` and receives `open`
frames. An invalid token closes 4401 even when a cookie rides along, and
an empty or unset variable disables the path.

### Search

| Method | Path | Notes |
|---|---|---|
| GET | `/api/search/fields` | the searchable-field catalog driving the UI's target and + filter selects: `[{key, label, group, default, applies_to}]`. `key` is the stable dotted contract (`asset.description`, `capability.payload`, ...), `default` = covered by the plain q box, `applies_to` = the result kinds a filter on it narrows |
| GET | `/api/search` | global search: `?q=<text>&target=<level>&f=<field>:<value>&f=...&limit=<n>` (limit 1-100, default 20). q matches names, labels, paths, descriptions and notes case-insensitively; `*` is a wildcard (`idon*.png`; `%` and `_` stay literal). `f` rows AND together and narrow to the kinds the field applies to (at most 8), any catalog field works including capability payload JSON. `target` scopes q to one level: `everything` (default) or `tab`, `subtab`, `asset`, `file`, `capability`, `capability_type`, `template`, `vocab`, `floorplan_object_type`, `floorplan_palette`, `portal`; child levels return the owning asset. Rows: `{kind, id, label, path, tab_id?, subtab_id?, asset_id?, vocab?}` |

### Capabilities

| Method | Path | Notes |
|---|---|---|
| GET | `/api/capability-types` | global (built-in + user) types with instance counts. `?include_owned=true` also lists subtab-owned entry/fields types (owned ids are otherwise unlisted, and you need them to POST entry instances) |
| POST | `/api/capability-types` | `{name, field_schema, cardinality?, output_kind?, runner?, shows_on?}` (`field_schema` required, the lazy flow posts `[]`) |
| PATCH | `/api/capability-types/{id}` | same fields. PATCH semantics: absent keeps, an empty string clears runner/output_kind. The response reports `invalid_instances`, existing payloads that stopped fitting the new schema (reported, never rewritten). `mode: "copy"` instead saves the edits as a new type in the same scope (derived unique name, no instances moved, response carries `copied_from`). This is the propagate-vs-split choice |
| DELETE | `/api/capability-types/{id}` | 409 naming N in-use assets when instances exist. Built-ins are refused. For owned types, delete the subtab instead |
| GET | `/api/capability-types.xml` | bulk XML portability download, all global types (see [JSON structures](json-outputs.md)) |
| GET | `/api/capability-types/{id}/xml` | single-type XML file (owned types included, importing it creates the global copy) |
| POST | `/api/capability-types/import` | `{xml, on_conflict?}` → `{mode, created, updated, renamed, skipped, errors, invalid_instances}`. The root tag picks types vs templates. 409 + `conflict_names` while a replace-or-rename choice is pending |
| POST | `/api/assets/{id}/capabilities/{type_id}` | `{label?, payload?}`. Quick-add posts `{}` (defaults make it valid). `many` needs a label, max 64 chars (422 `max_length`). A second instance of a `one`-cardinality type → 409. Foreign owned types are rejected (409). An `animation_clip` on a strip-less asset also seeds a sprite strip. The payload runs `capschema`, then the game-var type hook (`var_type`) |
| PATCH | `/api/capability-values/{id}` | `{label?, payload?, approved?, sort_order?}`. Payload revalidated per field: shape by `capschema`, then an Event flow `amount` must match its registered var's kind. A string on an `int` var rejects 422 `var_type` at `segments[0].amount`-style nested paths |
| DELETE | `/api/capability-values/{id}` | remove one instance |
| POST | `/api/capability-values/{id}/run` | queue a runner job (godot\|python types only). One open job per value, duplicates return the existing `job_id` with `deduped: true` |
| GET | `/api/vocab` | the game-side value registry: per namespace `{vocab, description, values: [{id, value, is_builtin, kind, note, uses, occurrences}], declared_by: [{kind, name, builtin_key}], instances}`. `description` is the namespace's human comment and `note` a value's comment ("" when unset), and a non-empty description keeps a namespace listed even before its first value exists. A value's `kind` is the registered variable type (`int` \| `string` \| `bool`, NULL = untyped, and an untyped `game_var` amount reads as `int`). `declared_by` lists each declaring capability type / template once. `?manageable=1` (the Values screen view) hides the built-in rows of the structural namespaces `event_segment_kind` / `play_direction` / `text_format` and drops their cards when nothing user-minted remains. The default listing stays complete (MCP `list_vocab` uses it), and `GET /api/vocab/{name}` is never filtered (form dropdowns + inline minting) |
| GET | `/api/vocab/{name}` | values of one namespace: `[{id, value, is_builtin, note, kind}]` (no usage counts or namespace description, those are on `GET /api/vocab`) |
| POST | `/api/vocab` | `{vocab, value, kind?, note?, description?}`. The first value creates the namespace. `kind` types the value at mint, anything but `int`/`string`/`bool` → 422 `bad_kind`. `note` comments the value and `description` the namespace, ≤200 chars else 422 `too_long`. Value 1-64 chars, duplicate → 409 (uniqueness is case-insensitive per namespace, checked in the API layer, the DB `UNIQUE (vocab, value)` is byte-exact). Namespace 1-64 chars containing none of `/ " % '` (it must stay routable via `GET /api/vocab/{name}`) |
| PUT | `/api/vocab/{id}` | `{value?, note?}` (at least one, else 422). `value` renames a registered value: schema-guided cascade into every referencing payload (tags lists included) in one transaction, touched subtab mirrors re-synced. Response `{vocab, old, value, instances, occurrences, subtabs}`. A case-insensitive duplicate → 409. `note` sets or clears (empty string) the value's comment |
| PUT | `/api/vocab/description/{vocab}` | set or clear (empty string) the namespace description: `{description}` ≤200 chars else 422 `too_long`. Upsert by name with the same namespace-name rules as `POST /api/vocab` (422 `name`). Returns `{ok, vocab, description}`. Name is a path segment, so it is routed by prefix, not by uuid |
| PUT | `/api/vocab/{id}/type` | re-type a registered value: `{kind}` (`int` \| `string` \| `bool`, else 422 `bad_kind`). 409 naming the occurrence count while payloads still reference it (stored amounts could contradict the new type). No manifest re-sync, the type row lives in `vocab_entry_types`, not in payloads |
| DELETE | `/api/vocab/{id}` | refuses built-ins and in-use values (409 + occurrence count, rename instead) |

### Floorplans

| Method | Path | Notes |
|---|---|---|
| GET | `/api/floorplan/object-types?category=&q=` | the global object library: `{id, category, name, color, symbol, auto_wall, passable, blocks_movement, blocks_sight, is_door, default_edge_type_id, linked_asset?, is_builtin, sort_order}` (`linked_asset` nests `{id, name, subtab, tab}`) |
| POST | `/api/floorplan/object-types` | `{category: cell\|edge\|overlay, name, color?, symbol?, auto_wall?, default_edge_type_id?, linked_asset_id?, passable?, blocks_movement?, blocks_sight?, is_door?}`. An overlay needs a glyph. Movement fields are per category: a cell type keeps `passable`, an edge type keeps the three blocking flags, an in-cell type keeps none (the rest are pinned to defaults, and the DB CHECK repeats the rule). 409 on a duplicate name per category or a taken glyph |
| PATCH | `/api/floorplan/object-types/{id}` | partial. `default_edge_type_id` / `linked_asset_id` accept null to clear. Movement fields follow the same category pinning. A rename or link edit re-syncs every affected subtab mirror. `mode: "split"` + `asset_id` forks a copy with the edits under a new unique key and repoints only that asset's cells/edges/placements (response carries `forked_from` + `replaced` counts). The editor asks propagate-vs-split whenever other floorplans use the type |
| DELETE | `/api/floorplan/object-types/{id}` | 409 naming the floorplans whose content uses it |
| GET | `/api/floorplan/palettes` | named groupings with their member types (a saved selection, never an owner) |
| POST | `/api/floorplan/palettes` | `{name, description?, type_ids?}` |
| PATCH | `/api/floorplan/palettes/{id}` | `{name?, description?}` |
| PUT | `/api/floorplan/palettes/{id}/types` | `{type_ids}` full replacement |
| DELETE | `/api/floorplan/palettes/{id}` | grouping only: member rows cascade, the object types stay |
| GET | `/api/assets/{id}/floorplan` | aggregate `{revision, width, height, default_edge_type_id, max_dim, types[], cells[[x,y,type]], edges[[x1,y1,x2,y2,type]], placements[], portals[], spawns[]}`. Portals carry their 1:1 partner and shared colour. Spawns carry `{id, tag, x, y, trigger:{kind,key}, count, max_active, cooldown, mechanism, entries[{target:{kind,id,tab,subtab?,asset?}, weight}]}` |
| PUT | `/api/assets/{id}/floorplan` | the same aggregate with the read `revision` (portals and spawns are upserted by id, pool entries are replaced). A pre-033 body with `spawn_x` / `spawn_y` maps to the `player` spawn. 409 on a stale revision. 422 for out-of-bounds content, non-adjacent edges, a type outside the plan's selection, a fifth in-cell object on one cell, a duplicate portal name or cell, a spawn outside the plan, a duplicate spawn tag, a bad pool weight or target, a mechanism that fails the Event schema (including an unregistered `game_var`), or a dimension over the Settings cap |
| GET | `/api/floorplan/portals?q=&unlinked=&exclude_id=&limit=` | every portal in the library with its plan path and link state (the partner picker) |
| POST | `/api/floorplan/portals/{id}/link` | `{target_id, color?}` pairs two portals 1:1 across plans. 409 while either end is already linked |
| PATCH | `/api/floorplan/portals/{id}/link` | `{color}`. The pair colour is one row, so both ends change |
| DELETE | `/api/floorplan/portals/{id}/link` | unpairs, both portals stay |

### Reports

| Method | Path | Notes |
|---|---|---|
| GET | `/api/reports/completion` | completion aggregates over the three review layers. Query: `group_by` (`tab,subtab,type,person`, default `tab,subtab,type`), `measure` (`asset,file,capability`, all by default), `tab_id`, `subtab_id`, `kind`, `type_id`, `role`, `person`, `since`, `until` (`YYYY-MM-DD`), `backfill` (`include`/`exclude`/`only`), `bucket` (`day`/`week`/`month`), `limit` (default 500, max 2000). Rows are the dimensions + `measure` + `total`/`done`/`pct`, and with a date range also `gained`/`lost`/`net`/`rate`. A range adds `series` (bucketed net + cumulative) and `as_of` (latest decision per entity up to the end date). Needs `report.view`, and only tabs the account can view are counted |

### Codes

Key types own gifts, secrets and the issuance ledger (manual:
[Redeemable codes](codes.md)). Reads need `codes.view`, and raw secret
reads need `codes.secrets`.

The tiers are honest. `symmetric` and `toy_ecc` are friction against
cheating, since the first ships its shared secret and the second a public
point over a deliberately small curve. `rsa_file` is the only tier that
keeps a private key in GAM.

| Method | Path | Notes |
|---|---|---|
| GET | `/api/codes/key-types` | families with `gifts`/`secrets`/`issues` counts |
| POST | `/api/codes/key-types` | `{name, scheme, epoch?, note?}`. `scheme`: `symmetric` (10-char typed codes, HMAC secret ships), `toy_ecc` (36-char pasted codes, public point ships) or `rsa_file` (signed JSON license files). `epoch?` is the day zero for expiry bits (default `2026-01-01`). 409 on a duplicate name |
| GET | `/api/codes/key-types/{id}` | `{key_type, gifts, secrets (metadata only), stats}` |
| PATCH | `/api/codes/key-types/{id}` | `{name?, note?}`. Scheme and epoch are fixed after creation |
| DELETE | `/api/codes/key-types/{id}` | needs `{"confirm": "<exact name>"}`: first call 409 with the reason, a wrong name 422, the exact name deletes gifts, secrets and codes with it |
| POST | `/api/codes/key-types/{id}/gifts` | `{label, kind?, value?}`. The index is allocated from the key type's counter and never reused |
| PATCH | `/api/codes/gifts/{id}` | `{label?, kind?, value?, retired?}`. Retire instead of deleting once codes point at it |
| DELETE | `/api/codes/gifts/{id}` | 409 while codes reference it |
| GET | `/api/codes/key-types/{id}/secrets` | metadata: fingerprint, public key, active flag, default marker, note, `default_valid_days` (the issue default when this secret signs), signed-code count. Never the material |
| POST | `/api/codes/key-types/{id}/secrets` | `{secrets, note?}`: hex lines (`note: hex` allowed), PEM private keys (rsa_file) or a JSON backup. Duplicates are skipped, not errors. 422 on unparseable text |
| POST | `/api/codes/key-types/{id}/secrets/generate` | `{count?, note?}` fresh material matching the scheme (needs `codes.generate`) |
| PATCH | `/api/codes/secrets/{id}` | `{note?, active?, is_default?, default_valid_days?}`. Setting `is_default` moves the marker off the previous default |
| DELETE | `/api/codes/secrets/{id}` | 409 while codes were signed by it; deactivate instead |
| GET | `/api/codes/secrets/{id}/material` | `{material, public_key, fingerprint}` (needs `codes.secrets`) |
| GET | `/api/codes/key-types/{id}/secrets/export` | re-importable backup of every secret with material, note and the default marker (needs `codes.secrets`) |
| POST | `/api/codes/key-types/{id}/issue` | `{gift_id, count?, valid_days?, expires_on?, note?, secret_id?, claims?}` → `{batch_id, codes[]}`. `expires_on` wins over `valid_days`, which wins over the signing secret's `default_valid_days`. `claims` is extra data inside rsa_file license payloads. `secret_id` defaults to the key type's default secret. 409 without an active secret, 422 past the key type's epoch horizon |
| POST | `/api/codes/key-types/{id}/verify` | `{code}` → `{ok, scheme, gift_index, gift_label, expires_on, serial, secret_id, issued, expired, reason}` |
| POST | `/api/codes/key-types/{id}/import` | `{text, gift_id?, expires_on?, valid_days?, note?}`. Plain code lines or CSV (`serial,code,gift,issued_at,expires_at,note,burned`), duplicates skipped, returns `{imported, skipped, errors[]}` |
| GET | `/api/codes/issues?key_type_id=&gift_id=&burned=&imported=&q=&limit=` | the ledger |
| GET | `/api/codes/key-types/{id}/issues.csv` | the ledger as CSV (re-importable) |
| PATCH | `/api/codes/issues/{id}` | `{burned?, note?}` (burn is bookkeeping; the game cannot see it) |
| DELETE | `/api/codes/issues/{id}` | removes the ledger row; the code keeps working in the game |
| DELETE | `/api/codes/batches/{id}` | removes every code of one generation batch |

### Settings & bulk

| Method | Path | Notes |
|---|---|---|
| GET/PUT | `/api/settings/{key}` | whitelist: `greying_rules` (rules validated against the predicate registry), `ui_prefs` (stored but unused, no client keys off it yet), `instance_display` (`{"display_name": "..."}` banner override: trimmed, max 80 chars, no control characters, empty clears back to the instance name), `floorplan_max_dim` (integer 1..1000, default 250: the floorplan grid cap per dimension), `mcp_mode` (`off` \| `read_only` \| `full`, default `full`: the MCP switch, see [MCP](mcp.md)) and `version_retention` (`{enabled, logic: any|all, rules: [{kind: count\|age, keep\|days, types: [final, source]}], max_mb}`, default keeps everything; saving an active policy queues a sweep job). Unknown key → 409. Writes need `settings.write`; a retention change that may purge more also needs `files.delete` |
| POST | `/api/settings/greying-rules/preview` | `{rules}` → `{total, greyed, collapse}` live counts |
| POST | `/api/bulk/reset-approved` | `{scope?, reset_files?, reset_caps?, confirm: "UNVERIFY"}` → 202 `{job_id, preview:{approved_files, approved_capabilities}}`, wrong confirm → 422 |

### Jobs

| Method | Path | Notes |
|---|---|---|
| GET | `/api/jobs?limit=N&status=<s>` | queue + recent work (list view truncates `log`) |
| GET | `/api/jobs/{id}` | full row incl. `log`, `result` |
| POST | `/api/jobs/render` | `{asset_ids?\|subtab_ids?\|tab_ids?}` → queues every runner-script instance in scope whose script is non-empty |
| POST | `/api/jobs/{id}/cancel` | queued jobs go straight to `cancelled`. Running work sees `cancel_requested` (cooperative). Terminal jobs answer `{already: <status>}` |

### Export

| Method | Path | Notes |
|---|---|---|
| POST | `/api/export/preview` | `{scope, options}` → `{counts, errors, warnings, diff{added, changed, removed, added_n, changed_n, removed_n}, plan, options}`. Strict options (unknown key/bad value → 422 `unknown_option`/`bad_option`). Writes nothing |
| POST | `/api/export/run` | same body. Preflight errors → 422. Queues the export job, 202 `{job_id, run_id, warnings}`. `options.prune` needs `export.prune`, `options.emit_db_dump` needs `admin.backup` |
| GET | `/api/export/runs?limit=N` | history with summaries |
| GET | `/api/export/manifest` | record of the last completed export (`output/manifest.json`), `{}` before the first run |
| GET | `/api/export/archive` | the current package (the whole `output/` tree, dot folders excluded) as one `.zip` download. 409 before the first export. Needs `export.run`, plus `admin.backup` when a `db-dump.json` is present |
| GET | `/api/export/packages` | saved per-run package zips (`keep_package` runs), newest first: `{run_id, name, bytes, created_at}` |
| GET | `/api/export/packages/{run_id}` | download one saved package (404 when unknown; the db-dump gate applies) |
| DELETE | `/api/export/packages/{run_id}` | delete one saved package (needs `export.prune`) |

### Templates

| Method | Path | Notes |
|---|---|---|
| GET | `/api/templates` | list |
| GET | `/api/templates/{id}/xml` | single-template XML portability file (import via `/api/capability-types/import`) |
| POST | `/api/templates` | `{name, kind?, field_schema?}` |
| POST | `/api/templates/from-subtab` | `{name, subtab_id}` snapshots the owned schema |
| PATCH | `/api/templates/{id}` | any of the three |
| DELETE | `/api/templates/{id}` | templates are referenced only at creation time |

### Admin

| Method | Path | Notes |
|---|---|---|
| POST | `/api/admin/godot-canary` | M0 debug render proving headless Godot works in-container (`admin.rebuild`) |
| GET | `/api/admin/integrity` | read-only two-way DB ↔ `library/` audit (dead links, strays, path drift, size/sha, mirror missing/invalid/stale, dangling `file_ref` and `obj_ref` targets). `?deep=1` hashes every file |
| POST | `/api/admin/manifests/sync-all` | re-write every subtab mirror from the DB (adopts pre-M6 libraries) → `{subtabs, synced, failed}`, needs `admin.rebuild` |
| POST | `/api/admin/rebuild` | `{confirm: "REBUILD", purge_orphans?}` → 202 `rebuild` job. DB ← library adoption from the mirrors, offenders quarantined to `library/_invalid/`, report in `jobs.result` ([On-disk layout](storage.md)). Needs `admin.rebuild` |

MCP: `POST/GET/DELETE /mcp` (streamable-HTTP) speaks the MCP protocol with
the same accounts and permission checks. See
[MCP protocol](mcp.md).

## Example session (curl)

```bash
curl -s -u gam:gam http://localhost:8420/api/tabs | head -c 400

curl -s -u gam:gam -X POST http://localhost:8420/api/tabs \
  -H 'content-type: application/json' \
  -d '{"name": "sprites", "kind": "image"}'
```

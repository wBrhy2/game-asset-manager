# Database schema

Postgres 16. The core schema is fixed: user-created structure (tabs,
subtabs, capability types, dropdown values) is always rows, never tables.
All catalog tables carry `id uuid PK default gen_random_uuid()` plus
`created_at`/`updated_at timestamptz`. Name columns have a DB CHECK
regex as the hand-SQL backstop. The application validator is the real
gate (see [API protocol](api.md)).

This page mirrors reality as shipped. `docs/SCHEMA.md` in the repo is the
ER diagram.

## Catalog

### tabs

| Column | Notes |
|---|---|
| `id` | uuid PK |
| `name` | unique `lower(name)` **globally**, filename-safe, ≤ 64 chars, stored lowercase_underscore |
| `kind` | `image` \| `text` \| `blank`. Only prefills subtab creation |
| `sort_order` | gap-based (reorder assigns `(i+1)*1000`) |
| `notes` | free text |

### subtabs

| Column | Notes |
|---|---|
| `tab_id` | FK → tabs **ON DELETE CASCADE** |
| `name` | unique `lower(name)` **within the tab**, ≤ 64, stored lowercase_underscore |
| `kind` | `image` \| `text` \| `blank` (CHECK) |
| `display` | `list` \| `gallery` |
| `config` | jsonb `{}`: free-form per-kind settings. `process_policy` (`quantize`, `colors`, `dither`) is the key the upload pipeline honors |
| `sort_order` | gap-based within the tab |

### assets

| Column | Notes |
|---|---|
| `subtab_id` | FK → subtabs **ON DELETE CASCADE** |
| `name` | unique `lower(name)` **within the subtab**, ≤ 120, IS the export filename, stored lowercase_underscore |
| `description` | shown in the collapsed row |
| `target_w` / `target_h` | `0 < n ≤ 16384` or NULL (native) |
| `done` | review checkbox |
| `sort_order` | gap-based within the subtab |
| `source_path` | legacy editable source (library-relative path) or NULL. New documents are stored as the final's own original, so only old rows and the legacy API slot use this column |
| `version_retention` | per-asset retention override as JSON, NULL inherits the global policy (shape and semantics in `retention.py`) |

Row status is computed from files, capabilities, and greying rules, never
stored.

## Files

### files

| Column | Notes |
|---|---|
| `asset_id` | FK → assets **ON DELETE CASCADE** |
| `role` | `reference` \| `final` \| `preview` (CHECK) |
| `ordinal` | refs: N per asset, final: always 1, `UNIQUE (asset_id, role, ordinal)` |
| `path` | library-relative, **globally UNIQUE**, derived from names |
| `original_path` | archived untouched twin of a final |
| `ext` | `width`, `height`, `bytes`, `sha256` |
| `approved` | feeds export selection + meters |
| `source_value_id` | FK → capability_values, preview provenance (which script produced it) |

## Capability engine

### capability_types

| Column | Notes |
|---|---|
| `name` | unique `lower(name)` globally, owned types included (they additionally carry a per-subtab index, and the creation hook appends an id suffix on collision) |
| `is_builtin` | API delete-protected, fully editable |
| `builtin_key` | unique seeded identity (`text_body`, `godot_script`, `sprite_strip`, `animation_clip`, `palette`, `tags`, `event`), never touched by imports |
| `owner_subtab_id` | FK → subtabs **ON DELETE CASCADE**, NULL = global type |
| `cardinality` | `one` \| `many` |
| `field_schema` | jsonb ordered field defs. It generates forms and DB trigger validation (see [JSON structures](json-outputs.md)) |
| `output_kind` | NULL \| `image` \| `json` |
| `runner` | NULL \| `godot` \| `python` \| `pil` (reserved-dead), CHECK since 011 |
| `shows_on` | jsonb array of subtab kinds this type appears on (default all three) |

### capability_values (instances)

| Column | Notes |
|---|---|
| `asset_id` | FK → assets **ON DELETE CASCADE** |
| `type_id` | FK → capability_types **ON DELETE RESTRICT** (in-use types undeletable) |
| `label` | instance name ("clip 2"), `''` when cardinality one, `UNIQUE (asset_id, type_id, label)` |
| `payload` | jsonb, validated against the type schema by a DB trigger + `capschema` |
| `approved` | gates `animations.json` emission and the integration meter |
| `sort_order` | entry order for blank rows |

### vocab_entries

`(vocab, value)` unique (byte-exact, the case-insensitive constitution
rule is enforced in the API layer on both mint and rename). This small
key+value table IS the game-side
value registry: every dropdown field reads it, and a
namespace is auto-created by its first value. Current namespaces:
`game_var` (Event effect/gate `param` vars, seeded by 019),
`event_segment_kind`, `tags`, `play_direction`, `text_format`.
`is_builtin` rows are API-protected from deletion. Values still
referenced by payloads cannot be deleted either (409 + occurrence count).
Renaming cascades through every referencing payload, schema-guided
(`app/gam/vocabs.py`), and membership is enforced by the one validation
path (422 `vocab_unknown`). Three namespaces are app machinery
(`vocabs.STRUCTURAL_VOCABS`: `event_segment_kind`, `play_direction`,
`text_format`). The Values screen's curated view
(`GET /api/vocab?manageable=1`) hides their built-in rows. The table and
the unfiltered listing keep everything. Since 020 a value may carry a
registered type (see `vocab_entry_types`), and since 021 an optional
human `note` ("coins = player money, spent in shops"), shown on the
Values screen and as dropdown tooltips.

### vocab_descriptions

| Column | Notes |
|---|---|
| `id` | uuid PK |
| `vocab` | text, UNIQUE, the namespace name (no FK: namespaces are text keys, like `vocab_entries.vocab`) |
| `description` | text NOT NULL DEFAULT '', the human comment on what the table is for |

One optional row per namespace. `GET
/api/vocab` merges it into each card. A non-empty description keeps an
otherwise-empty namespace listed (the manual "+ new namespace" flow).
Writing is `PUT /api/vocab/description/{vocab}` (empty string deletes
the row). Never referenced from payloads, mirrors, or export trees, so
no cascade concerns. 021 seeds the five built-in namespaces.

### vocab_entry_types

| Column | Notes |
|---|---|
| `entry_id` | uuid PK, FK → vocab_entries **ON DELETE CASCADE** |
| `kind` | `int` \| `string` \| `bool` (CHECK) |

Registered value types: one optional row per typed value, so
`vocab_entries` keeps its small shape and untyped namespaces carry no
rows. Absence reads as `int` (the behaviour before 020, which backfills
every existing `game_var` value). The typed-var payload hook
(`vocabs.check_var_payloads`, run after `capschema` on capability
create/PATCH) enforces Event flow amounts against the kind, mismatch
422 `var_type`. `vocab.rename` carries the kind row along untouched.
Re-typing is `PUT /api/vocab/{id}/type`, refused 409 while the value is
in use.

## Review history

### approval_events

| Column | Notes |
|---|---|
| `id` | uuid PK |
| `at` | timestamptz, the decision time (indexed, also with tab/subtab/type/actor) |
| `measure` | `asset` \| `file` \| `capability` (CHECK): which review flag |
| `entity_id` | uuid of the asset, file or capability value. Deliberately no FK: the event outlives the row |
| `approved` | the NEW state (`true` approved, `false` revoked) |
| `actor` | username that made the decision, NULL on system paths (bulk un-verify, content replacement) |
| `tab_id` / `subtab_id` / `asset_id` | grouping context, **ON DELETE SET NULL** |
| `cap_type_id` | capability type for capability events, **ON DELETE SET NULL** |
| `file_role` | file role for file events (`final`/`preview`/`reference`) |
| `backfilled` | true for the one synthetic event migration 031 wrote per already-approved row |

Append-only. Every approval flip inserts one row inside the same
transaction as the flag change, through `app/gam/approvals.py`. Content
paths that invalidate an approval (a final re-upload, a version restore,
adopting a preview) log the revoke with a NULL actor. Rebuild repairs are
not decisions and log nothing. Rows are never rewritten. 031 backfilled
the current approved state from `updated_at`/`approved_by`, flagged so the
report can include, exclude or isolate it. Never exported to the library,
mirrors or export trees. It does ride `db-dump.json`.

## Floorplans

The global object library and the per-asset maps.

### floorplan_object_types

`id uuid PK`, `category` (`cell` | `edge` | `overlay`), `name` (the tag),
`color` (`#rrggbb[aa]`), `symbol` (the in-cell glyph, unique among
overlays), `auto_wall`, `default_edge_type_id` (self FK, SET NULL),
`linked_asset_id` (assets, RESTRICT), `passable`, `blocks_movement`,
`blocks_sight`, `is_door`, `is_builtin`, `sort_order`, timestamps.
`UNIQUE (category, lower(name))`. A CHECK pins movement fields by
category: cell keeps `passable`, edge keeps the three blocking flags,
overlay keeps none.

### floorplan_palettes / floorplan_palette_types

A palette is a named grouping, not an owner. `palette_types` is
`(palette_id CASCADE, type_id CASCADE, sort_order)` with a composite PK,
so one library object belongs to any number of palettes.

### floorplan_asset_types

`(asset_id CASCADE, type_id CASCADE)`, the object types one plan's editor
offers. Applying a palette unions into this set.

### floorplans

`asset_id uuid PK` (assets CASCADE), `width` / `height` (positive, the cap is
the `floorplan_max_dim` setting, not a CHECK), `default_edge_type_id`
(SET NULL), `revision int` (optimistic save guard).

### floorplan_spawns / floorplan_spawn_entries

- `floorplan_spawns`: `id PK`, asset CASCADE, `tag` (1..64, unique per plan
  case-insensitively, the plan-local state-variable key), `x/y`, `trigger_kind`
  / `trigger_key`, `spawn_count` (> 0), `max_active` (0 = no cap),
  `cooldown_sec`, `mechanism jsonb` (an Event payload, object by CHECK),
  `sort_order`. Bounds against the plan size live in the API, since they span
  two tables.
- `floorplan_spawn_entries`: `id PK`, spawn CASCADE, exactly one of `tab_id` /
  `subtab_id` / `asset_id` (CHECK `num_nonnulls(...) = 1`), `weight` (> 0),
  `sort_order`. The target FKs are NO ACTION and DEFERRABLE: deleting a
  plan's own tab still cascades through, while deleting a referenced target
  fails at commit unless the API's typed-confirm popup removed the entries
  first.

### floorplan_cells / floorplan_edges / floorplan_placements

- `floorplan_cells`: `(asset_id, x, y)` PK, `type_id` RESTRICT. One cell
  type per cell. Absence means void.
- `floorplan_edges`: `(asset_id, x1, y1, x2, y2)` PK, `type_id` RESTRICT,
  CHECKs for canonical endpoint order and orthogonal adjacency.
- `floorplan_placements`: `id PK`, asset CASCADE, `type_id` RESTRICT,
  `x/y/w/h`, `mode` (`single` | `many` | `large`), `sort_order`. The
  four-per-cell cap is cross-row and lives in `app/gam/floorplans.py`.

### floorplan_portals / floorplan_portal_links

- `floorplan_portals`: `id PK`, asset CASCADE, `name` (library-wide unique,
  case-insensitive), `label`, `x/y`, `UNIQUE(asset_id, x, y)`.
- `floorplan_portal_links`: `(a_id, b_id)` PK with `a_id < b_id`,
  `UNIQUE(b_id)`, both FKs CASCADE, and `color`. The pair is canonical and
  each portal can appear at most once across both columns, so links are 1:1
  by construction. The colour is stored ONCE here, so both ends always
  render the same value.

## Codes

The redeemable code generator. Nothing here touches the asset library, so
no manifest mirroring is involved.

### code_key_types

`id uuid PK`, `name`, `scheme` (`symmetric` | `toy_ecc` | `rsa_file`),
`epoch date` (day zero for expiry bits),
`next_gift_index` (allocated once, never reused), `note`, timestamps.
`UNIQUE (lower(name))`.

### code_gifts

`id PK`, `key_type_id` CASCADE, `index` (1..1048575, unique per type),
`label`, `kind`, `value jsonb`, `retired`, `created_at`. A code carries the
index only.

### code_secrets

`id PK`, `key_type_id` CASCADE, `note` (why the secret exists), `material`
(hex secret, ECC scalar or PEM private key), `public_key` (derived, empty
for symmetric), `active`, `is_default`, `default_valid_days` (the issue
default when this secret signs), `created_at`,
`UNIQUE (key_type_id, material)`. Several active secrets per type are the
rotation story. A partial unique index keeps one default per type.

### code_batches / code_issues

- `code_batches`: one generation run. `gift_id` (NO ACTION), `count`,
  `valid_days`, `note`, `created_by` (users SET NULL).
- `code_issues`: the ledger. `batch_id` SET NULL, `gift_id` / `secret_id`
  NO ACTION, `serial bigint` (nullable for imports, unique per type when
  set), `code` (unique per type), `issued_at`, `expires_on date`, `note`,
  `burned`, `imported`.

## Workflow tables

### jobs

| Column | Notes |
|---|---|
| `kind` | `godot_render` \| `python_render` \| `pil_process` \| `export` \| `rebuild` \| `bulk_reset` \| `import` (CHECK) |
| `scope` / `payload` | jsonb (tab/subtab/asset ids, job arguments) |
| `status` | `queued` → `claimed` → `running` → `succeeded` \| `failed` \| `cancelled` |
| `claimed_by`, `claimed_at`, `heartbeat_at` | `FOR UPDATE SKIP LOCKED` claim, 5-minute stale-claim expiry |
| `attempts`, `exit_code`, `log`, `result` | work log. Subprocess stdout/stderr tail in `log`. `attempts` caps at 3 re-claims |
| `cancel_requested` | cooperative cancel flag checked by the worker |

An in-process asyncio worker claims jobs. One code path serves UI-triggered
and batch work.

### export_runs

`id`, `scope` jsonb, `options` jsonb, `status`, `job_id` FK → jobs
(ON DELETE SET NULL), `summary` jsonb (`written`/`added`/`changed` counts,
`conflicts`/`archived`/`pruned` path lists, `warnings`, `output`),
timestamps. Written by the export pipeline only.

## Bedrock

### app_settings

`key text PK, value jsonb, updated_at`. The API whitelists keys:
`greying_rules` (default `[]`), `ui_prefs` (default `{}`) and
`instance_display` (default `{}`, shape `{"display_name": "..."}`). The
last one overrides the site-banner label. Absent or empty means the
instance name `GAM-<stack>` shows.

### subtab_templates

`name` (unique `lower(name)` globally, ≤ 64), `kind`, `field_schema`
jsonb. Names are not export filenames (no library path derived).

### users

`username` (unique `lower(username)`, ≤ 64, `[A-Za-z0-9][A-Za-z0-9_.@-]*`),
`pass_hash` (salted PBKDF2-SHA256), `perms text[]` (keys from the
`gam/perms.py` registry, validated server-side, `*` = all),
`must_change` (true on the env-seeded bootstrap row until a password
change), `sess` (the live session token derivation, NULL for renamed or
re-passworded users, which ends those sessions). `all_tabs`: true means
the account sees every tab, including tabs created later. `*` implies
this. New accounts default to false. `id` is the usual
immutable uuid. Seeded once from `GAM_USER`/`GAM_PASSWORD` when the table
is empty. Carried by db-dump (minus `sess`) so accounts survive a rebuilt
database.

### user_tab_access

Per-user tab scope. `user_id` FK users, `tab_id` FK tabs (both
`ON DELETE CASCADE`), `access` in (`view`, `edit`), PK `(user_id, tab_id)`.
Only consulted when `users.all_tabs` is false. Carried by db-dump.

### schema_version

`name text PK` (migration filename), `checksum`, `applied_at`. The
runner applies `app/migrations/NNN_*.sql` in order, one transaction per
file, and **hard-fails startup on checksum drift** for a released file.
Migrations are append-only.

## Migration history (as shipped)

| # | What it added |
|---|---|
| 001 | `app_settings` (the `schema_version` table itself is ensured by the runner code) |
| 002 | `tabs`, `subtabs`, `assets` (catalog core) |
| 003 | corrected name CHECK regexes (released files stay frozen) |
| 004 | `files` (roles, ordinals, path uniqueness) |
| 005 | `capability_types`, `capability_values`, `vocab_entries`, payload trigger, seeded built-ins |
| 006 | `jobs` + preview provenance (`files.source_value_id`) |
| 007 | `export_runs` |
| 008 | `subtab_templates` |
| 009 | quick-add starter defaults on built-in schemas |
| 010 | `shows_on`, `group` field type, seeded Event, deletion-safety rules |
| 011 | `python` runner + `python_render` job kind |
| 012 | kind rename `structured` → `blank` (rows, CHECKs, shows_on arrays) |
| 013 | Event v2 flow segments + `event_segment_kind` vocab, legacy payload conversion |
| 014 | Event flow schema repair: rebuild the nesting loop (wrap per level instead of appending a second `children` field) |
| 015 | segment kind `consequence` → `effect` (vocab + recursive payload rewrite + converter redefinition) |
| 016 | sprite strip `rows` + `loop` fields (animation viewer grid) |
| 017 | `godot_script` named `inputs` group + GAM_CTX-aware starter script |
| 018 | optional `image` file_ref at every Event flow nesting level |
| 019 | `game_var` registry: seed from every used param, Event `param` becomes a registered Variable, `weight` default (100) restored |
| 020 | typed vars: `vocab_entry_types` table + `game_var` backfill (`int`), Event `amount` -> new `scalar` field type, `gam_validate_fields` trigger function replaced to gain the scalar branch |
| 021 | vocab annotations: `vocab_descriptions` table (+ seeded comments for the five shipped namespaces) and `vocab_entries.note` column |
| 022 | object targets: `target` obj_ref at every Event flow nesting level + `gam_validate_fields` object branch (ids: any tab/subtab/asset, export/mirror carry the name path) |
| 023 | `users` table: multi-user accounts, per-account permission keys, bootstrap seed moves from env to the table |
| 024 | per-tab access + review attribution: `users.all_tabs`, `user_tab_access`, `assets.done_by`, `files.approved_by`, `capability_values.approved_by` |
| 025 | cross-object relationship map: `gam_extract_obj_refs(jsonb)` + the derived `object_links` view |
| 026 | `object_links` edge provenance: recursive `gam_walk_obj_refs` carrying `field_key` / `field_path` / `segment_kind`, view recreated |
| 027 | floorplans: the fourth subtab kind (CHECKs on tabs/subtabs/templates, `shows_on` default), the global object library, palettes, per-asset type selection, plan heads, cells, edges and placements, plus the `object_links` UNION for linked assets |
| 028 | floorplan starter seeds: `Void` / `Wall` / `Doorway` object types and the `Starter` palette (027 was already applied to a verification DB, so the seeds are a follow-up file) |
| 029 | floorplan portals: `floorplan_portals` (library-wide unique name, one marker per cell) and `floorplan_portal_links` (canonical 1:1 pair, shared colour stored once) |
| 030 | Piskel editing: `assets.source_path` (the `.piskel` source lives under `sources/`) |
| 031 | approval history: append-only `approval_events` log, backfilled from the current review flags |
| 032 | playable map data: `floorplan_object_types` movement flags (category CHECK), `floorplans.spawn_x` / `spawn_y` (pair + bounds CHECK), and the `Wall` / `Doorway` seed updates |
| 033 | spawn points: `floorplan_spawns` (tag, cell, trigger, envelope, Event mechanism) and `floorplan_spawn_entries` (weighted tab/subtab/asset pool), the old `spawn_x` / `spawn_y` folded in as the `player` spawn, `spawn_trigger` seeds, and the `object_links` UNION for pool entries and mechanisms |
| 034 | redeemable codes: `code_key_types` (scheme, epoch, gift counter), `code_gifts`, `code_secrets`, `code_batches` and `code_issues` (the ledger) |
| 035 | code secret notes: `label` renamed to `note`, `is_default` (partial unique index: one default per key type, backfilled to the first active secret; issue signs with it unless `secret_id` picks another active secret) |
| 036 | per-secret expiry epoch: `code_secrets.epoch` (null reads the key type epoch, so old rows decode as before) |
| 037 | one epoch per key type again: drops `code_secrets.epoch` (the 10-character layout spans 718 years, so a per-secret horizon has no purpose) |
| 038 | per-secret default expiry: `code_secrets.default_valid_days` (backfilled from its key type), drops `code_key_types.default_valid_days` |
| 039 | per-account preferences: `users.prefs` jsonb (the image editor default today, validated in the API) |
| 040 | asset checkouts: `asset_checkouts` (advisory edit lock, heartbeat TTL) |
| 041 | version retention: `assets.version_retention` jsonb override (the global policy lives in `app_settings`) and the `retention_sweep` job kind |

## Uniqueness & FK summary

| Entity | Identity | Unique scope | Delete behavior |
|---|---|---|---|
| tab | uuid + name | name global, case-insensitive | subtabs cascade. API refuses non-empty tabs, empty ones delete without a confirm |
| subtab | uuid + name | name per tab | assets cascade, owned type cascades |
| asset | uuid + name | name per subtab | files + values cascade, paths to `.deleted/` |
| file | uuid + path | path global, (asset, role, ordinal) | cascade from asset |
| capability_type | uuid + name | name global (owned types too) | RESTRICT while instances exist, built-ins protected |
| capability_value | uuid + (asset, type, label) | per asset-type | cascade from asset |
| vocab_entry | (vocab, value) | unique pair | builtin rows API-protected, in-use values refused (409), rename cascades |
| vocab_entry_type | entry_id | one row per value | cascade from vocab_entry, absence reads `int` |
| vocab_description | vocab | one row per namespace | no FK (text key), empty description = row deleted |
| user | uuid + username | username global, case-insensitive | no FK (edits are not attributed), last `users.manage` holder undeletable/undemotable |
| floorplan_object_type | uuid + name | name per category global, glyph among overlays | content RESTRICT names the plans, linked asset RESTRICT, palette members cascade |
| floorplan_palette | uuid + name | name global | member rows cascade, object types stay |
| floorplan | asset_id | one plan per asset | cascades from asset, cells/edges/placements/portals cascade with it |
| floorplan_portal | uuid + name | name library-wide, case-insensitive, one per cell | link row cascades, partner stays unlinked |
| code_key_type | uuid + name | name global, case-insensitive | gifts, secrets, batches and issues cascade |
| code_gift | (key_type, index) | index per type, never reused | NO ACTION while codes reference it, retire instead |
| code_secret | (key_type, material) | material per type | NO ACTION while codes were signed by it, deactivate instead |
| code_issue | (key_type, code) | code per type, serial per type when set | batch delete sets `batch_id` null |

# JSON structures

Every JSON shape GAM produces or consumes, from the shipped code.

## 1. `field_schema`: the JSON that generates forms

A capability type's `field_schema` is an ordered list of field objects.
The form renderer, the `capschema` validator, and the DB trigger all
agree on these types.

```json
[
  {"key": "weight", "label": "Weight %", "type": "int",
   "min": 0, "max": 100, "required": true, "default": 50},
  {"key": "outcome", "label": "Outcome", "type": "vocab",
   "vocab": "outcome_type", "required": true},
  {"key": "flavor", "label": "Flavor text", "type": "long",
   "format_hint": "2nd person, 2-4 sentences"},
  {"key": "icon", "label": "Icon", "type": "file_ref", "role": "final"}
]
```

Field attributes: `key` (payload key), `label`, `type`, `required`,
`default`, `min`/`max`, `options`, `vocab`, `format_hint`, `fields`
(group), `item_label` (group row label).

| Type | Payload value |
|---|---|
| `text` | string (single line) |
| `long` | string (markdown body) |
| `int` | integer (honors `min`/`max`) |
| `num` | number |
| `bool` | boolean |
| `scalar` | number, string, or boolean (shape only, the typed-var hook decides which for `game_var` amounts, see the Event payload below) |
| `color` | array `[r,g,b,a]`, each 0..1 |
| `size` | object `{"w": int, "h": int}` |
| `range` | number or `[min, max]` |
| `file_ref` | object `{"file_id": uuid}` (DB form, searchable library picker, export/manifest swap it, see section 5) |
| `obj_ref` | object `{"obj_id": uuid}` naming a tab, subtab or asset (export/manifest swap to the name path, see section 5) |
| `vocab` | string, must exist in the named vocab namespace |
| `tags` | array of strings (vocab-backed multi-select) |
| `group` | array of objects, validated against nested `fields` recursively |

Unknown payload keys are rejected. Payload errors come back per-field
with flow-shaped paths like `segments[1].children[0].children[0].amount`.
The designer nests groups to depth 4, the same ceiling
`validate_schema` enforces server-side (deeper groups reject). The seeded
Event flow schema nests 4 (as rebuilt by 014/019/020).

### Starter defaults (quick-add)

Quick-add buttons POST empty payloads made valid by seeded defaults
(migration 009): palette `""`, sprite strip 1 x 64 x 64, script a minimal
working renderer (rewritten by 017 to read `GAM_CTX` and derive from
`ctx["base"]`), tags `[]`. Fill them in later, inline.
`apply_defaults` fills declared defaults for absent keys on create,
recursing into group items at every depth: REST/MCP-authored
payloads get the same defaults the UI seeds (e.g. outcome `weight` 100).

### Event payload (built-in `event`, migrations 013/015/018/019/020)

```json
{"segments": [
  {"kind": "text", "text": "A trader waves from the dock."},
  {"kind": "choice", "text": "Buy cargo", "weight": 3,
   "children": [
     {"kind": "requirement", "param": "credits", "amount": 40,
      "image": {"file_id": "…"}},
     {"kind": "outcome", "text": "Hold cleared.", "weight": 60,
      "children": [
        {"kind": "effect", "param": "rep", "amount": 1},
        {"kind": "effect", "param": "cargo", "amount": "scrap"},
        {"kind": "effect", "param": "alarm", "amount": false}
      ]}
   ]}
]}
```

Each segment may carry an optional `image` (a file_ref, added in
migration 018): a library picker for art that illustrates that line or
effect. It resolves to `{ref, role, file}` in the export tree (see
section 5). And an optional `target` (an obj_ref, migration 022): the
tab, subtab or asset whose variables the row acts on, resolved to a
name locator in the export (see section 5).

`kind` values come from the `event_segment_kind` vocab (text,
requirement, choice, outcome, effect). Add a vocab value and the editor
offers a button for it. Nesting is `children`, 4 levels deep. The slots
carry one meaning each: outcomes roll (`weight`, default 100, shown as
% chance), and **effect** rows are where variables change: `param`
names the game variable, `amount` is its **value slot**. Requirements
gate on the same slot (since migration 020 `amount` is a `scalar` field
type): the variable's registered kind decides the JSON type. `int` var:
effect = delta, gate = threshold comparison. `string` var: effect =
assignment, gate = equality. `bool` var: effect = set-to, gate =
equality. A kind-contradicting amount rejects 422 `var_type`. An empty
amount stays valid. Since migration 019 `param` is
a vocab field on the `game_var` namespace: exports still carry a plain
string, but it is a guaranteed-registered value (unregistered names
reject 422, an empty param stays valid) and renaming it in the registry
cascades into stored payloads. GAM stores and type-checks them. Your
game runtime interprets the variable names. Flow amounts ship verbatim
in `text/*.json`: falsy values (`0`, `""`, `false`) survive. The
falsy-drop compactor only ever touches the `animations.json` clip
records.

## 2. Export options

`POST /api/export/preview` and `/api/export/run` take
`{"scope": {"tab_ids": [...], "subtab_ids": [...]}, "options": {...}}`.
Empty scope = everything. Defaults:

```json
{"resize": true, "resample": "nearest",
 "include_refs": false, "include_previews": false,
 "emit_text": true, "emit_animations": true, "emit_floorplans": true,
 "emit_godot_animations": true, "emit_godot_text": true,
 "emit_godot_events": true, "emit_godot_floorplan": true,
 "emit_codes": true, "emit_godot_codes": true,
 "emit_db_dump": false,
 "strict_finals": false, "prune": false, "respect_hand_edits": true,
 "keep_package": false}
```

- `resample`: `nearest` | `lanczos` | `bilinear`.
- `strict_finals`: image assets with no game art become errors instead of warnings.
- `prune`: files no longer in the plan move from `output/` to `.archive/`.
- `respect_hand_edits`: the divergence guard. Files in `output/` whose
  current sha256 differs from the last manifest's `output_sha` are left
  alone and reported as `conflicts`.
- `emit_floorplans`: write each floorplan asset's JSON. On by default,
  harmless when no floorplans exist.
- `emit_codes`: write each usable key type's `codes/<key_type>.json`.
  On by default, harmless when no key type exists.
- `emit_godot_*`: ship the matching Godot helper under `godot/` (the four
  loaders in Reading exports from Godot, plus the code verifier in
  Redeemable codes). All five are on by default. Each checkbox
  on the Export screen keeps its value between visits.
- `keep_package`: after the swap, save the whole package as
  `output/.packages/run-<run_id>.zip`. The checkbox lives in the Saved
  packages card, which lists saved packages for download or deletion.
  Off by default. Independently, the current package is always
  downloadable as one zip (`GET /api/export/archive`).

![Export screen with scope tree and options](img/r07-export-preview.png)

![Export options card with resample and emit toggles](img/m25-export-options.png)

![Clean preflight summary with the planned file count](img/m26-export-result.png)

## 3. `output/manifest.json` (MANIFEST_VERSION = 1)

The record of exactly what the last run wrote.

```json
{
  "export": {"version": 1, "stamp": 1764864000,
             "created_at": "2026-12-04T17:00:00", "options": { ... }},
  "files": [
    {"path": "assets/icons/hud/crosshair.png", "kind": "asset",
     "source_sha": "...", "output_sha": "...",
     "target": [32, 32], "approved": true, "native": [64, 64]}
  ],
  "tabs": [ { "name": "...", "subtabs": { "...": { "assets": [ ... ] } } } ]
}
```

`files[].kind` is `asset` (resized final), `reference`, `preview`, or
`registry`. `target` is null when exported at native size. Approval does
NOT gate `assets/`: every asset with content exports (the `approved`
field is informational). An asset whose content is a document exports its
flattened PNG, recorded as `approved: true` because a document has no
separate review flag. Approval only gates the `animations.json`
registry. Only current working copies ever ship: the library's `-vN`
replacement archives have no DB rows and stay out of every
output tree. The `tabs`
block is the full scoped tree: subtab `kind`/`display`/`config`, then per
asset `name`, `description`, `done`, target sizes, internal `id`, `files`
(role, ordinal, path, ext, width/height, sha256, approved) and `caps`
(builtin_key, type name, label, payload, approved, cardinality).

## 4. `output/animations.json`

Approved-only sprite animation registry, keyed `tab/subtab/name`. An
asset appears only when it has an **approved** `sprite_strip` and a
final file. Defaults are omitted: `null`, `0`, `false` and `""` values
drop out of the strip record and each clip payload (vocab **strings**
are not falsy, so a default like `"direction": "none"` still appears.
Compare against the strip record, not the UI labels).

```json
{
  "sprites/enemies/drone": {
    "src": "assets/sprites/enemies/drone.png",
    "frames": 6, "frame_w": 64, "frame_h": 64,
    "frames_per_row": 3, "rows": 2, "play_direction": "none",
    "clips": {
      "fly":   {"frame_count": 3, "duration": 0.4, "direction": "none"},
      "hit":   {"start_row": 1, "frame_count": 2, "duration": 0.2, "loop": false,
                "direction": "none"}
    }
  }
}
```

Only approved `animation_clip` instances appear as `clips`. Keys with
`null`, `0`, `false`, or `""` values are dropped. Strip-level grid
overrides appear renamed to consumer keys: `offset_x/y` →
`sheet_offset_x/sheet_offset_y`, `pad_x/y` → `frame_padding_x/frame_padding_y`,
`standby_frame` → `standby`
(each only when non-zero, and only on the strip record. Clips carry
`start_col/start_row/frame_count/duration/direction/loop` and nothing else).
`loop` is the
exception: a strip's or clip's `"loop": false` is **kept** (looping is
the consumer default, so `true` is what gets omitted), and strip `rows`
appears only when explicitly set. Otherwise consumers compute `ceil(frames /
frames_per_row)` (with a single row when `frames_per_row` is absent).

**Frame traversal**: build the scan list of grid cells below
`frames` in order, row-major for `horizontal`/`none`, column-major (down
each column, then the next) for `vertical`. The full strip plays that list
from its start. A clip starts at its `start_row`/`start_col` cell's
position in the list and takes `frame_count` entries cyclically. So a run
off a row edge continues at the next row, off a column edge at the next
column's top, and past the sheet's last cell wraps back to cell (0,0).
The UI viewer in the strip/clip blocks (`▶ view`) is the interactive
preview of exactly this math, and its info line states the traversal
(`→ horizontal` / `↓ vertical`).

## 5. `output/text/<tab>/<subtab>/<name>.json`

One record per asset carrying text bodies, blank-subtab entries, and
owned field payloads (any kind).

```json
{
  "name": "first-contact",
  "description": "opening encounter",
  "done": false,
  "capabilities": {
    "text_body": {"body": "# First contact\n...", "format": "markdown"},
    "event": {"segments": [ ... ]},
    "tags": {"values": ["prologue", "tense"]},
    "animation_clip": {"clip 1": {"start_col": 0, "duration": 0.5}}
  }
}
```

Key rules: a capability is keyed by `builtin_key` when it has one, else
by the type name. `many`-cardinality types produce a
`label -> payload` map (label-less instances fall back to `"entry"`),
`one`-cardinality types hold the payload directly. Empty tag lists are
skipped (noise, not data). Image-kind assets join the text tree only when
they carry real capability data.

**file_ref values are resolved for the game**: every
`{"file_id": uuid}` anywhere in a payload (including nested group items
like Event segment `image` fields and script `base_file`) ships as

```json
{"ref": "<tab>/<subtab>/<asset>", "role": "final",
 "file": "assets/<tab>/<subtab>/<asset>.png"}
```

`file` is the path inside the export tree. The final is always exported.
A reference appears only with `include_refs`, a preview only with
`include_previews`. Art outside the export scope gets `file: null` with
the names locator intact. A reference whose file row was deleted becomes
`{"ref": null}` (check Settings → Library integrity for `dangling_ref`).
The library `manifest.json` mirrors use the sibling rule: refs are stored
as uuid-free `{"file_path": "<library relative path>"}` so a rebuild
regains them, and `output/db-dump.json` keeps raw DB payloads (ids
included) since it is the full relational backup.

**obj_ref values are resolved the same way**: every
`{"obj_id": uuid}` naming a tab, subtab or asset ships in `text/*.json`
as a name locator whose depth says what it is:

```json
{"ref": "Characters/NPCs/npc1", "kind": "asset",
 "tab": "Characters", "subtab": "NPCs", "asset": "npc1"}
```

(a tab target gets `{"ref": "Characters", "kind": "tab", "tab": ...}`, a
subtab target `{"ref": "Characters/NPCs", "kind": "subtab", ...}`.) A
deleted target becomes `{"ref": null, "kind": null}`. Integrity reports
`dangling_obj_ref`. Mirrors store the sibling form
`{"obj_path": "Characters/NPCs/npc1"}` (uuid-free, depth = kind, rebuild
maps it back to the adopted id). db-dump keeps the raw `{"obj_id"}`.
Because names are paths, a rename needs no cascade: the next export and
every mirror re-sync already speak the new name.

## 6. `output/db-dump.json`

Optional full relational dump: `_dumped_at` plus all rows of `tabs`,
`subtabs`, `assets`, `files`, `capability_types`, `capability_values`,
`approval_events`, `vocab_entries` (with per-value notes),
`vocab_entry_types`, `vocab_descriptions`, `subtab_templates`,
`app_settings`, `users`. Per-row
`created_at`/`updated_at` are stripped (an approval event keeps its own
`at` timestamp). It includes the kind value
`blank`. Dumps written before the 012 rename carry `structured` and are
not re-importable (nothing consumes dumps yet). The users rows make the
dump the one place account data appears, which is why the `emit_db_dump`
export option demands the `admin.backup` permission.

## 7. Portability XML (capability types & subtab templates)

Two file formats feed one import endpoint. The root tag decides what a file
touches. `GET /api/capability-types.xml` exports global types only
(built-ins included, subtab-owned types excluded, never instances), and
`GET /api/capability-types/{id}/xml` exports ONE type. Owned types work
too, and importing such a file creates the global copy (promotion path):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<gam-capability-types version="1" generated="2026-12-04T17:00:00+00:00">
  <type name="Palette" cardinality="one" output_kind="json"
        shows_on="image" builtin_key="palette">
    <field key="colors" label="Colors" type="text" default='""'/>
    <field key="choices" type="group" item_label="stop">
      <field key="text" type="text"/>
    </field>
    <field key="moods" type="vocab" vocab="moods">
      <options><option value="calm"/></options>
    </field>
  </type>
</gam-capability-types>
```

Templates use a sibling root: `GET /api/templates/{id}/xml` wraps ONE
`<template>` with the same recursive `<field>` children:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<gam-subtab-templates version="1" generated="2026-12-05T12:00:00+00:00">
  <template name="Dialog events" kind="blank">
    <field key="choices" type="group">
      <field key="text" type="text"/>
    </field>
  </template>
</gam-subtab-templates>
```

Attributes `min`, `max`, `default` are JSON-encoded so numbers, booleans
and objects round-trip exactly. `required` appears only when true. Group
`fields` nest as child `<field>` elements.

`POST /api/capability-types/import {"xml": "...", "on_conflict"?}` applies
it: missing rows are created. Existing names are **not** touched while a
choice is pending. An overwrite attempt answers
409 `{import_mode, conflict_names}` and the UI pops a replace-or-rename
dialog. `on_conflict: "replace"` fully redefines by name (built-ins
included, since they are editable by design, and `builtin_key`/
`is_builtin` are never changed). `on_conflict: "rename"` imports the collisions as
`"Name (2)"` copies (renamed types lose their `builtin_key`). Owned names
are skipped with a reason either way, and nothing is ever deleted.
Response: `{mode, created, updated, renamed, skipped, errors,
invalid_instances}`. Instances that stop fitting the new schema are
reported, never rewritten. Templates never rewrite existing subtabs.
Pre-012 files with kind token `structured` import as `blank` (type
`shows_on` and template `kind`).

## 8. `library/<tab>/<sub>/manifest.json` (mirror, version 1)

The recovery record: one per subtab, rewritten atomically after every
mutation (see [On-disk layout](storage.md)). Unlike the export manifest it
is **uuid-free**: names are the identity, so a wipe + rebuild restores
byte-identical mirrors (`synced_at` aside).

```json
{
  "manifest_version": 1,
  "synced_at": "2026-12-04T19:55:04",
  "tab": "icons", "subtab": "hud", "kind": "image",
  "display": "list", "config": {},
  "assets": [
    {"name": "crosshair", "description": "", "done": true,
     "target_w": 32, "target_h": 32, "sort_order": 1000,
     "files": [
       {"role": "final", "ordinal": 1, "path": "icons/hud/finals/crosshair.png",
        "original_path": "icons/hud/originals/crosshair.png", "ext": "png",
        "width": 64, "height": 64, "bytes": 1873, "sha256": "...",
        "approved": true}
     ],
     "capabilities": [
       {"type_name": "Tags", "builtin_key": "tags", "label": "",
        "payload": {"values": ["ui"]}, "approved": false, "sort_order": 1000}
     ]}
  ],
  "types": [
    {"name": "icons/hud fields", "builtin_key": null, "cardinality": "one",
     "field_schema": [{"key": "slot", "type": "text"}], "output_kind": null,
     "runner": null, "shows_on": ["image", "text", "blank"], "owned": true}
  ]
}
```

Rules: `files[].path` is library-root-relative and always lives under the
role folder for this asset. `capabilities[].type_name` resolves to a
built-in (via `builtin_key`, reseeded by migrations) or to a `types[]`
entry (custom type definitions embedded so rebuild can recreate them).
`owned: true` marks the subtab's own entry/fields type. Text bodies and
blank-subtab entries exist ONLY here plus the DB. This file is their
archive.

Floorplan assets carry a `floorplan` object per asset:
`{width, height, default_edge, types[], cells[[x,y,type]], edges[[x1,y1,
x2,y2,type]], placements[{type,x,y,w,h,mode,sort_order}]}`. `types` entries
are `{category, name, color, symbol, auto_wall, default_edge,
linked_asset, is_builtin}` where `linked_asset` is a `Tab/Sub/Asset` name
path, so the mirror stays uuid-free and rebuild can re-resolve it.

## 9. Reading exports from Godot

The semantics are described in the sections above. The game-facing
reading code is no longer copied from this page: every export ships it.
Four loader scripts land under `godot/`, and the app repo keeps the same
bytes as its canonical `app/gam/gam_*.gd` sources, so one version exists.

```
godot/gam_animations.gd    GamAnimations: animations.json -> SpriteFrames
godot/gam_text.gd          GamText: text/*.json records + locators
godot/gam_events.gd        GamEvents: event flow helpers (examples)
godot/gam_floorplan.gd     GamFloorplan: plan data, movement helpers + default art (section 10)
```

Each script is a `RefCounted` class with static functions only and no
project state. Each carries `ROOT` at the top (`res://gam` by default, a
static var so it can be set once at startup): the JSON stores
export-relative paths, and `ROOT` maps them onto whatever you named the
copied folder. Bad input never crashes. A missing key, file or malformed
JSON warns. The return is an empty Dictionary, a result with no entries,
or null.

### 9.1 Getting `output/` into the project

Copy the game-data part of the export into one fixed folder, e.g.
`res://gam/`:

- Copy in: `assets/`, `animations.json`, `text/`, `godot/` (plus
  `floorplans/`, `refs/` and `previews/` only if you exported them and
  the game uses them, and `manifest.json` only if you want its full tree
  as a content index).
- Leave out: `db-dump.json` (a DB record, ids included),
  `.staging/` and `.archive/` (pipeline internals).
- Re-exporting means replacing that folder's contents and letting the
  editor reimport. Names are the identity, so code keyed by
  `tab/subtab/name` never needs edits after a rename-only change.

A different folder layout means setting `ROOT` once at startup
(`GamRuntime.configure`, section 9.5, does it for every loader) or
editing the line per script you use. The loaders are plain scripts.
Vendor or edit them as needed.

### 9.2 `GamAnimations`

Reads `animations.json` and builds one `SpriteFrames` per registry key
(`Tab/Subtab/Asset`). It implements exactly: the grid fallbacks
(`frames_per_row` absent = one row, `rows` absent =
`ceil(frames / frames_per_row)`), the scan with edge wrap and cyclic
clip slicing, `sheet_offset_*` as the grid origin and `frame_padding_*`
as the gutter between cells (each frame stays `frame_w x frame_h`), the
loop default, and `duration` as seconds per frame (animation speed is
pinned to 1.0 so frame durations are literal seconds. Absent duration
plays at the viewer default 0.25 s). This mirrors the in-app strip and
clip viewers.

| Function | Returns |
| --- | --- |
| `GamAnimations.registry()` | the parsed registry Dictionary |
| `GamAnimations.keys()` | registry keys, sorted |
| `GamAnimations.has_key(key)` | bool |
| `GamAnimations.build_sprite_frames(key)` | one animation per clip, plus `strip` (the full scan) unless a clip owns that name. Empty frames and a warning for a bad key or sheet |
| `GamAnimations.standby_texture(key)` | the standby frame as a texture, or null |

Usage:

```gdscript
$AnimatedSprite2D.frames = GamAnimations.build_sprite_frames(
	"sprites/enemies/drone")
$AnimatedSprite2D.play("fly")        # or "hit", or "strip"
```

### 9.3 `GamText`

Reads the `text/` tree. Records stay plain dictionaries.

| Function | Returns |
| --- | --- |
| `GamText.record_path(tab, subtab, name)` | that record's path under `ROOT` |
| `GamText.load_record(path)` | Dictionary, `{}` when missing or malformed |
| `GamText.load_record_by_ref(tab, subtab, name)` | the same, via `record_path` |
| `GamText.all_records()` | every record under `ROOT + "/text"`, dot-dirs skipped (an optional `dir` argument overrides) |
| `GamText.capability(record, cap_name, label)` | one payload Dictionary. Pass `label` for a many-cardinality type. `{}` when absent |
| `GamText.locator_texture(loc)` | the `{"ref", "role", "file"}` locator's texture. null when `file` is null (art outside the export) or missing |

Usage:

```gdscript
for rec in GamText.all_records():
    var body := GamText.capability(rec, "text_body").get("body", "")
```

### 9.4 `GamEvents`

Reads Event flow rows so your conversation UI can drive them.
GAM ships the flow. Your game owns the meaning of the row kinds, the
variable names and the object targets. The helpers implement the shipped
slot convention: numbers act as deltas or thresholds, strings and bools
as assignments or equality gates, weights roll outcomes. That is an
example, not a mandate. Extend or replace the helpers as needed. The
records are plain dictionaries either way.

| Function | Role |
| --- | --- |
| `GamEvents.segments(record)` | the flow rows of a text record, `{}`-safe |
| `GamEvents.walk(segments, vars, show, choose)` | requirement rows gate their subtree, choice rows delegate to `choose(children)` (which returns the taken outcome row), effect rows mutate your game-variable Dictionary, and `show(seg)` receives every segment with text or an image |
| `GamEvents.roll_outcome(outcomes)` | weighted pick (`weight` default 100), ready-made `choose` |
| `GamEvents.gate_opens(vars, seg)` | requirement example: threshold on numbers, equality on strings and bools |
| `GamEvents.apply_effect(vars, seg)` | effect example: delta on numbers, assignment on strings and bools |
| `GamEvents.target_ref(seg)` | the row's target locator Dictionary or `{}` |
| `GamEvents.image_ref(seg)` | the row's image locator Dictionary or `{}`. Resolve it with `GamText.locator_texture` |

Usage:

```gdscript
var vars := {"credits": 50}
GamEvents.walk(GamEvents.segments(record), vars,
	func(seg): show_line(seg, GamEvents.image_ref(seg)),
	GamEvents.roll_outcome)
```

Note the walk passes whole `seg` dictionaries to `show`: an
image-carrying segment, a `choice` label, and the `{ref, role, file}`
locator all live on the same row, so presentation stays in your
runtime's hands.

If your events also carry `target` locators, read `GamEvents.target_ref`
where you call `apply_effect`. With `target.kind == "asset"` the usual
reading is per-object variables. Resolve `target.ref`
(`"Characters/NPCs/npc1"`) to your game's NPC record and apply the
amount to *its* variable Dictionary. Fall back to the global pool when
`ref` is null (untargeted or deleted target, reported as
`dangling_obj_ref` by the integrity audit). The helper only edits the
Dictionary you hand it.

### 9.5 Optional Godot addon

The repo's `godot-addon/` folder packages the wiring as an addon. It is
convenience, not a requirement, and it ships no loader copies: install
it after copying an export (section 9.1).

1. Copy `godot-addon/addons/gam/` into your project's `addons/`.
2. Enable **GAM** in Project > Project Settings > Plugins. The plugin is
   minimal: it only warns when the exported loaders are missing.
3. Add a `GamMap` node (Node2D) to a scene and set `plan_path`,
   `root_path` and `cell_size` in the inspector.

`GamMap` builds the plan with `GamFloorplan.build`. Generated nodes carry
no owner, so nothing is baked into the `.tscn`. `factories` maps type
names to `PackedScene`s, `preview_in_editor` draws the plan in the 2D
editor too, and `warnings()` returns the loader's `gam_warnings` entries.

From code:

| Function | Role |
| --- | --- |
| `GamRuntime.configure(root)` | points `ROOT` of every loader at one folder |
| `GamRuntime.resolve(path)` | a relative path joined onto `root` (res:// and user:// pass through) |
| `GamRuntime.plan(path)` | `GamFloorplan.load_plan` through `root` |
| `GamRuntime.record(tab, subtab, name)` | one text record |
| `GamRuntime.frames(key)` | `GamAnimations.build_sprite_frames` |
| `GamRuntime.segments(record)` | `GamEvents.segments` |
| `GamRuntime.loaders_present()` | whether `godot/gam_floorplan.gd` exists under `root` |


## 10. `output/floorplans/` and `GamFloorplan`

Floorplan subtabs export one JSON per asset, never a generated static
layout. Reading them is the shipped `godot/gam_floorplan.gd` loader
(section 9), not a copy-paste script:

```
floorplans/<tab>/<subtab>/<name>.json
godot/gam_floorplan.gd                     the loader (registers GamFloorplan)
floorplans/gam_floorplan.gd                compatibility copy (this release only)
```

Exports keep writing the legacy copy under `floorplans/` for one release
cycle so existing `preload` paths keep working. That copy is the same
code minus its `class_name` line: the global class always registers from
`godot/gam_floorplan.gd`. The next release drops it.

```json
{
  "format": "gam-floorplan/3",
  "name": "dungeon", "width": 8, "height": 6,
  "default_edge": "wall",
  "spawn": [1, 2],
  "types": {
    "cell":    {"stone": {"color": "#884444", "auto_wall": true,
                          "default_edge": "wall", "passable": true,
                          "asset": {"ref": "Ships/Tiles/stone",
                                    "file": "assets/Ships/Tiles/stone.png"}}},
    "edge":    {"wall":  {"color": "#aa3333", "blocks_movement": true,
                          "blocks_sight": true, "is_door": false,
                          "asset": null},
                "door":  {"color": "#33aacc", "blocks_movement": false,
                          "blocks_sight": false, "is_door": true,
                          "asset": null}},
    "overlay": {"plant": {"color": "#22aa44", "symbol": "1", "asset": null}}
  },
  "rows": [{"y": 0, "runs": [[0, 3, "stone"], [3, 2, "grass"]]}],
  "edges": [[0, 0, 0, 1, "wall"]],
  "placements": [{"type": "plant", "x": 2, "y": 1, "w": 2, "h": 2,
                  "mode": "large"}],
  "portals": [{"name": "dungeon-entry", "label": "Entrance", "x": 0, "y": 0,
               "link": {"name": "dungeon-exit", "tab": "Ships",
                        "subtab": "maps", "asset": "dungeon2",
                        "color": "#c58af9"}}],
  "spawns": [
    {"tag": "enemies", "cell": [1, 2],
     "trigger": {"kind": "on_enter", "key": "door_open"},
     "count": 2, "max_active": 3, "cooldown": 10,
     "mechanism": {"segments": [...]},
     "entries": [
       {"target": {"ref": "Ships/Enemies/drone", "kind": "asset",
                   "tab": "Ships", "subtab": "Enemies", "asset": "drone"},
        "weight": 70, "chance": 70.0},
       {"target": {"ref": "Ships/Props", "kind": "subtab",
                   "tab": "Ships", "subtab": "Props"},
        "weight": 30, "chance": 30.0,
        "members": [{"ref": "Ships/Props/crate",
                     "file": "assets/Ships/Props/crate.png"}]}]}
  ]
}
```

- Cells are run-length encoded per row, so a full 250x250 map stays small.
- Edges are canonical and adjacent (`(x1,y1) < (x2,y2)`).
- `placements` are whole objects: `many` is stored as one independent
  single-cell copy per covered cell, `large` as one spanning object whose
  cells render `symbol` plus a row-major letter.
- `portals` are named markers with at most one partner. The partner can be
  in the same plan or another one, and the pair colour lives on the link
  (both ends read the same value). A `link` of `null` means unlinked.
- A type's `asset` locator names the linked library asset. `file` is the
  export-tree path only when that asset is in this export and has a final.
- `spawns` are tagged spawn points. The `tag` is unique inside the plan and
  doubles as its state-variable key in the game. `cell` is the marker.
  `trigger` is `{kind, key}`. The kind comes from the `spawn_trigger`
  namespace: on_load, on_enter, on_timer, on_var, on_event, or any value a
  game invents. The key is its parameter, such as a variable name, seconds
  or an event tag.
- `entries` is the weighted pool. `chance` is the normalized percentage of
  the weights. One entry at 100% is a fixed sprite. Several entries are a
  pool. A target can name a whole tab, a subtab or one asset. Group targets
  also carry `members`: the assets they resolve to. A game can pick one
  without walking the export tree.
- `mechanism` is the same segment tree as an Event capability value
  (requirements, choices, outcomes, effects). Read it with `GamEvents`.
  `count`, `max_active` (0 = no cap) and `cooldown` bound the runtime.
- `spawn` is the v2 compatibility field: `[x, y]` of the spawn tagged
  `player`, or `null`. New code reads `spawns`.
- Movement data lives on the TYPE, not on each painted cell. A cell type
  carries `passable`. An edge type carries `blocks_movement`,
  `blocks_sight` and `is_door`. An in-cell type carries none of them.
  Every wall of one type blocks the same way.
- `is_door` is a marker, not runtime state. A doorway can be walkable and
  still be a door. The game decides when it opens or closes.
- Every version only ADDS fields. A v1 plan still loads: every flag
  defaults to passable/open and there are no spawns. A v2 plan's one spawn
  reads as a `player` record.

![Floorplan editor JSON view of the exported plan shape](img/m45-floorplan-json.png)

Copy `godot/` and `floorplans/` into your project and read plans at runtime:

```gdscript
const GamFloorplan = preload("res://gam/godot/gam_floorplan.gd")

var plan := GamFloorplan.load_plan("res://gam/floorplans/Ships/maps/dungeon.json")
var cells := GamFloorplan.cells(plan)            # Vector2i -> type name
var edges := GamFloorplan.edges(plan)            # [{type, a, b, center}]
var glyphs := GamFloorplan.placement_glyphs(plan)  # [{type, glyph, cell}]
var portals := GamFloorplan.portals(plan)        # [{name, label, cell, link}]
var overlay_types := GamFloorplan.types_of(plan, "overlay")
var spawn = GamFloorplan.spawn_point(plan)       # v2 compat Vector2i or null
var spawns := GamFloorplan.spawns(plan)          # [{tag, cell, trigger, entries, ...}]
var enemies := GamFloorplan.spawn_by_tag(plan, "enemies")
var rng := RandomNumberGenerator.new()
var pick := GamFloorplan.roll_spawn(enemies, rng)  # weighted entry or {}
var blocked := GamFloorplan.blocked_cells(plan)  # [{cell, type}]
var walls := GamFloorplan.blocked_edges(plan)    # edges + blocks_sight, door
var doors := GamFloorplan.door_edges(plan)       # the same records, doors only

# Optional factories for your own scenes. Types without one use the
# exported art, then a color/glyph fallback.
var factories := {
    "stone": preload("res://scenes/stone_tile.tscn"),
    "wall": func(info): return WallPiece.new(),
}
GamFloorplan.build(plan, factories, self, Vector2(16, 16))
```

`build` draws every item even with no factories. It uses a factory when
you supply one. Otherwise it draws the type's linked texture from
`asset.file` for cells and placements. Edges stay lines, and portals stay
diamonds plus labels. Without art, the fallback is the type colour or
glyph. Textures load once per build. Relative paths resolve against
`GamFloorplan.ROOT` (`res://gam` by default, a static var at the top of
the file). Set it once for a different layout. A `res://` or `user://` path
in the JSON is used as given. Bad art never crashes a build. The item
falls back, and the returned root's `gam_warnings` metadata lists each
failed path once as `{code, path, type, layer}`.

`build` is an example, not a contract: the accessors return plain
dictionaries, so a TileMapLayer, a custom renderer, or a gameplay grid can
consume the same data without the builder.

The movement helpers report only painted types. An empty cell is outside
the plan, and the game decides what absence means. `build()` stays the safe
default. A TileMap mapping needs a tile set, a tile size and collision
polygons, all game configuration, so the export ships the data and helpers
instead of a tilemap builder.

## 11. `output/codes/` and `GamCodes`

One file per usable key type, written by `emit_codes`:

```json
{
  "version": 2,
  "key_type": "gift_cards",
  "scheme": "symmetric",
  "epoch": "2026-01-01",
  "gifts": [
    {"index": 1, "label": "Starter pack", "kind": "item",
     "value": {"id": "sword"}}
  ],
  "symmetric": {
    "chars": 10, "payload_bytes": 6,
    "alphabet": "0123456789ABCDEFGHJKMNPQRSTVWXYZ",
    "gift_bits": 5, "day_bits": 18, "serial_bits": 13, "mac_bits": 12,
    "secrets": ["<active hex secret>"]
  }
}
```

- `gifts` omits retired entries. The `index` is the only thing a code
  carries, so the catalog is the reward list.
- The scheme block carries verification material only. `symmetric` adds
  the layout (chars, payload bytes, bit widths) and every active secret.
  `toy_ecc` adds the curve constants and the public points. `rsa_file`
  adds the RSA public keys.
- `epoch` is the key type's day zero. The 18 expiry bits cover 262,144
  days, about 718 years. A key type with no gifts or no active secret
  writes no file.
- The first two schemes are friction against cheating, not security. The
  symmetric secrets ship because the verifier needs them, and the toy
  curve is small on purpose. Never put a private key in a game.

`emit_godot_codes` writes `godot/gam_codes.gd`, the verifier for all three
schemes:

```gdscript
const GamCodes = preload("res://gam/godot/gam_codes.gd")

var config := GamCodes.load_key_type("gift_cards")
var result := GamCodes.redeem(config, "ABCD-EFGH-JK")
if result.ok:
    apply_gift(result.gift)
    GamCodes.consume(result)    # one redeem per serial on this install
```

`redeem_license_file(config, path)` handles `rsa_file` documents, and
`build_redeem_ui(config, on_result)` returns a ready-made panel with a code
field and a license file picker. The script is standalone apart from
Godot's `Crypto`. [Redeemable codes](codes.md) has the generator side.

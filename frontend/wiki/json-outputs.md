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
| `scalar` | number, string, or boolean (shape only. For `game_var` amounts the typed-var hook decides which, see the Event payload below) |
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
effect. It resolves to `{ref, role, file}` in the export tree (see).
And an optional `target` (an obj_ref, migration 022): the tab, subtab or
asset whose variables the row acts on, resolved to a name locator in
the export (see section 5).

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
 "emit_db_dump": false,
 "strict_finals": false, "prune": false, "respect_hand_edits": true}
```

- `resample`: `nearest` | `lanczos` | `bilinear`.
- `strict_finals`: image assets with no final become errors instead of warnings.
- `prune`: files no longer in the plan move from `output/` to `.archive/`.
- `respect_hand_edits`: the divergence guard. Files in `output/` whose
  current sha256 differs from the last manifest's `output_sha` are left
  alone and reported as `conflicts`.
- `emit_floorplans`: write each floorplan asset's JSON and the generic
  `gam_floorplan.gd` importer. On by default, harmless when no
  floorplans exist.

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
NOT gate `assets/`: every asset with a final exports (the `approved`
field is informational). Approval only gates the `animations.json`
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
are not falsy, so a default like `"direction": "none"` still appears -
compare against the strip record, not the UI labels).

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
exception that proves the rule: a strip's or clip's
`"loop": false` is **kept** (looping is the consumer default, so
`true` is what gets omitted), and strip `rows` appears only when
explicitly set. Otherwise consumers compute `ceil(frames /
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
`approval_events`, `vocab_entries` (with per-value notes,),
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
included, since they are editable by design. `builtin_key`/`is_builtin` are
never changed). `on_conflict: "rename"` imports the collisions as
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

The semantics are described in the sections above. This section is the
copy-into-your-project
half: where the files go, then two scripts that read them exactly per
contract. `animations.json` and `text/` are the game-facing data.
`manifest.json` records what the run wrote, and doubles as a content
index (`tabs[].subtabs{}.assets[]`) when a game wants one.

### 9.1 Getting `output/` into the project

Copy the game-data part of the export into one fixed folder, e.g.
`res://gam/`:

- Copy in: `assets/`, `animations.json`, `text/` (plus `refs/` and
  `previews/` only if you exported them and the game uses them, and
  `manifest.json` only if you want its full tree as a content index).
- Leave out: `db-dump.json` (a DB record, ids included),
  `.staging/` and `.archive/` (pipeline internals).
- Every `src` and `file` string in the JSONs is relative to the export
  root, so one folder constant (the `ROOT` at the top of both scripts)
  maps them onto the project folder.
- Re-exporting means replacing that folder's contents and letting the
  editor reimport. Names are the identity, so code keyed by
  `tab/subtab/name` never needs edits after a rename-only change.

### 9.2 `animations.json` -> `SpriteFrames` (copy-paste)

Save as `gam_animations.gd`. It implements exactly: the grid
fallbacks (`frames_per_row` absent = one row, `rows` absent =
`ceil(frames / frames_per_row)`), the scan with edge wrap and
cyclic clip slicing, `sheet_offset_*` as the grid origin and
`frame_padding_*` as the gutter between cells (each frame stays
`frame_w x frame_h`), the loop default, and `duration` as **seconds per
frame** (animation speed is pinned to 1.0 so frame durations are
literal seconds. Absent duration plays at the viewer default 0.25 s).

```gdscript
class_name GamAnimations
extends RefCounted

const ROOT := "res://gam"          # the folder from 9.1
const DEFAULT_FRAME_TIME := 0.25   # the ▶ viewer's default per-frame time

static func registry() -> Dictionary:
	var text := FileAccess.get_file_as_string(ROOT + "/animations.json")
	return JSON.parse_string(text) if text != "" else {}

## One SpriteFrames per registry key ("sprites/enemies/drone"):
## an animation per clip, plus "strip" (the full scan) unless a clip
## already owns that name.
static func build_sprite_frames(key: String) -> SpriteFrames:
	var s: Dictionary = registry().get(key, {})
	assert(not s.is_empty(), "no such key in animations.json: " + key)
	var sf := SpriteFrames.new()
	for stale in ["idle", "default"]:     # fresh SpriteFrames ships one
		if sf.has_animation(StringName(stale)):
			sf.remove_animation(StringName(stale))
	var tex := _texture(s)
	var g := _grid(s)
	var clips: Dictionary = s.get("clips", {})
	if not clips.has("strip"):
		_add_anim(sf, tex, s, g, &"strip",
			_scan(g, String(s.get("play_direction", "")) == "vertical"),
			DEFAULT_FRAME_TIME, s.get("loop", true))
	for clip_name in clips:
		var c: Dictionary = clips[clip_name]
		var dur := float(c.get("duration", 0.0))
		_add_anim(sf, tex, s, g, StringName(clip_name),
			_clip_cells(c, g),
			dur if dur > 0.0 else DEFAULT_FRAME_TIME, c.get("loop", true))
	return sf

## The standby frame as a single texture.
static func standby_texture(key: String) -> Texture2D:
	var s: Dictionary = registry().get(key, {})
	var g := _grid(s)
	var cell := clampi(int(s.get("standby", 0)), 0, maxi(0, g["total"] - 1))
	return _frame(s, g, cell)

# --- internals: the grid math, same as frontend/js/anim.js ---

static func _texture(s: Dictionary) -> Texture2D:
	return load(ROOT + "/" + String(s["src"]))

static func _grid(s: Dictionary) -> Dictionary:
	var total := int(s.get("frames", 0))
	var per_row := int(s.get("frames_per_row", 0))
	if per_row <= 0:
		per_row = maxi(1, total)
	var rows := int(s.get("rows", 0))
	if rows <= 0:
		rows = maxi(1, int(ceil(float(total) / per_row)))
	return {"total": total, "per_row": per_row, "rows": rows}

static func _scan(g: Dictionary, vertical: bool) -> Array:
	var cells: Array = []
	if vertical:
		for c in g["per_row"]:
			for r in g["rows"]:
				if r * g["per_row"] + c < g["total"]:
					cells.append(r * g["per_row"] + c)
	else:
		for i in g["total"]:
			cells.append(i)
	return cells

static func _clip_cells(c: Dictionary, g: Dictionary) -> Array:
	var scan := _scan(g, String(c.get("direction", "")) == "vertical")
	if scan.is_empty():
		return [0]
	var start: int = (int(c.get("start_row", 0)) * int(g["per_row"])
		+ int(c.get("start_col", 0))) % int(g["total"])
	if start < 0:
		start += g["total"]
	var at := maxi(0, scan.find(start))
	var order: Array = []
	for i in maxi(1, int(c.get("frame_count", 1))):
		order.append(scan[(at + i) % scan.size()])
	return order

static func _add_anim(sf: SpriteFrames, tex: Texture2D, s: Dictionary,
		g: Dictionary, anim: StringName, cells: Array,
		frame_time: float, does_loop: bool) -> void:
	sf.add_animation(anim)
	sf.set_animation_speed(anim, 1.0)          # durations are seconds
	sf.set_animation_loop(anim, does_loop)
	for cell in cells:
		sf.add_frame(anim, _frame_at(tex, s, g, int(cell)), frame_time)

static func _frame(s: Dictionary, g: Dictionary, cell: int) -> Texture2D:
	return _frame_at(_texture(s), s, g, cell)

static func _frame_at(tex: Texture2D, s: Dictionary, g: Dictionary,
		cell: int) -> Texture2D:
	var per_row: int = g["per_row"]
	var col := cell % per_row
	var row := int(cell / per_row)
	var fw := int(s.get("frame_w", 0))
	var fh := int(s.get("frame_h", 0))
	var atlas := AtlasTexture.new()
	atlas.atlas = tex
	atlas.region = Rect2(
		int(s.get("sheet_offset_x", 0))
			+ col * (fw + int(s.get("frame_padding_x", 0))),
		int(s.get("sheet_offset_y", 0))
			+ row * (fh + int(s.get("frame_padding_y", 0))),
		fw, fh)
	return atlas
```

Usage:

```gdscript
$AnimatedSprite2D.frames = GamAnimations.build_sprite_frames(
	"sprites/enemies/drone")
$AnimatedSprite2D.play("fly")        # or "hit", or "strip"
```

### 9.3 `text/*.json` -> records + flow tree

Save as `gam_text.gd`. The records themselves are plain dictionaries.
The parts worth having code for are the directory walk, the `file_ref`
locator resolution, and one reading of the Event flow tree. GAM
ships the flow, your runtime assigns the interaction: the segment-kind
table in [Core concepts](concepts.md) is the slot contract, and the
matching below is an example, not a mandate.

```gdscript
class_name GamText
extends RefCounted

const ROOT := "res://gam"          # same folder constant as 9.1

static func load_record(path: String) -> Dictionary:
	var text := FileAccess.get_file_as_string(path)
	return JSON.parse_string(text) if text != "" else {}

## Every text/<tab>/<subtab>/<name>.json under res://gam/text.
static func all_records(dir: String = ROOT + "/text") -> Array:
	var out: Array = []
	_collect(dir, out)
	return out

static func _collect(dir: String, out: Array) -> void:
	var d := DirAccess.open(dir)
	if d == null:
		return
	d.list_dir_begin()
	var n := d.get_next()
	while n != "":
		if not n.begins_with("."):
			var p := dir.path_join(n)
			if d.current_is_dir():
				_collect(p, out)
			elif n.ends_with(".json"):
				out.append(load_record(p))
		n = d.get_next()
	d.list_dir_end()

## A resolved file_ref locator {"ref", "role", "file"} -> texture.
## file is null when the art sits outside the export scope.
static func locator_texture(loc: Dictionary) -> Texture2D:
	if loc.is_empty() or loc.get("file") == null:
		return null
	return load(ROOT + "/" + String(loc["file"]))

# --- example Event flow reading (capabilities.event.segments) ---

static func roll_outcome(outcomes: Array) -> Dictionary:
	var total := 0.0
	for o in outcomes:
		total += float(o.get("weight", 100))
	var x := randf() * total
	for o in outcomes:
		x -= float(o.get("weight", 100))
		if x <= 0.0:
			return o
	return outcomes.back() if not outcomes.is_empty() else {}

static func gate_opens(vars: Dictionary, seg: Dictionary) -> bool:
	var v := String(seg.get("param", ""))
	var a: Variant = seg.get("amount")
	if v == "" or a == null:
		return true                       # empty gate is always valid
	if a is int or a is float:
		return float(vars.get(v, 0)) >= float(a)  # threshold: your side
	return vars.get(v) == a               # string/bool: equality

static func apply_effect(vars: Dictionary, seg: Dictionary) -> void:
	var v := String(seg.get("param", ""))
	var a: Variant = seg.get("amount")
	if v == "" or a == null:
		return                            # no-op row
	if a is int or a is float:
		vars[v] = float(vars.get(v, 0)) + a   # number = delta
	else:
		vars[v] = a                       # string/bool = assignment

## Depth-first walk: requirement rows gate their subtree, choice rows
## delegate to `choose` (which rolls `roll_outcome` over the offered
## outcome children), effect rows mutate your game-variable Dictionary,
## and `show` receives every segment with text or an image to display.
static func walk_flow(segments: Array, vars: Dictionary, show: Callable,
		choose: Callable) -> void:
	for seg in segments:
		var s: Dictionary = seg
		match String(s.get("kind", "")):
			"requirement":
				if not gate_opens(vars, s):
					continue
			"choice":
				var taken: Dictionary = \
					choose.call(s.get("children", [])) if choose.is_valid() else {}
				walk_flow(taken.get("children", []), vars, show, choose)
				continue
			"effect":
				apply_effect(vars, s)
		if (s.get("text") != null and String(s["text"]) != "") \
				or s.get("image") != null:
			show.call(s)
		walk_flow(s.get("children", []), vars, show, choose)
```

Note the walk passes whole `seg` dictionaries to `show`/`choose`: an
image-carrying segment, a `choice` label, and the `{ref, role, file}`
locator all live on the same row, so presentation stays in your
runtime's hands.

If your events also carry `target` locators, read
`seg.get("target", {})` at the `apply_effect` call: with
`target.kind == "asset"` the usual reading is per-object variables -
resolve `target.ref` (`"Characters/NPCs/npc1"`) to your game's NPC record
and apply the amount to *its* variable Dictionary, falling back to the
global pool when `ref` is null (untargeted or deleted target, reported
as `dangling_obj_ref` by the integrity audit). The script above keeps
only the global reading for brevity.

## 10. `output/floorplans/` and the runtime importer

Floorplan subtabs export one JSON per asset plus ONE generic importer,
never a generated static layout:

```
floorplans/gam_floorplan.gd
floorplans/<tab>/<subtab>/<name>.json
```

```json
{
  "format": "gam-floorplan/1",
  "name": "dungeon", "width": 8, "height": 6,
  "default_edge": "wall",
  "types": {
    "cell":    {"stone": {"color": "#884444", "auto_wall": true,
                          "default_edge": "wall",
                          "asset": {"ref": "Ships/Tiles/stone",
                                    "file": "assets/Ships/Tiles/stone.png"}}},
    "edge":    {"wall":  {"color": "#aa3333", "asset": null}},
    "overlay": {"plant": {"color": "#22aa44", "symbol": "1", "asset": null}}
  },
  "rows": [{"y": 0, "runs": [[0, 3, "stone"], [3, 2, "grass"]]}],
  "edges": [[0, 0, 0, 1, "wall"]],
  "placements": [{"type": "plant", "x": 2, "y": 1, "w": 2, "h": 2,
                  "mode": "large"}],
  "portals": [{"name": "dungeon-entry", "label": "Entrance", "x": 0, "y": 0,
               "link": {"name": "dungeon-exit", "tab": "Ships",
                        "subtab": "maps", "asset": "dungeon2",
                        "color": "#c58af9"}}]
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

![Floorplan editor JSON view of the exported plan shape](img/m45-floorplan-json.png)

Copy `floorplans/` into your project and read it at runtime:

```gdscript
const GamFloorplan = preload("res://gam/floorplans/gam_floorplan.gd")

var plan := GamFloorplan.load_plan("res://gam/floorplans/Ships/maps/dungeon.json")
var cells := GamFloorplan.cells(plan)            # Vector2i -> type name
var edges := GamFloorplan.edges(plan)            # [{type, a, b, center}]
var glyphs := GamFloorplan.placement_glyphs(plan)  # [{type, glyph, cell}]

# Optional: build nodes from your own scenes.
var factories := {
    "stone": preload("res://scenes/stone_tile.tscn"),
    "wall": func(info): return WallPiece.new(),
}
GamFloorplan.build(plan, factories, self, Vector2(16, 16))
```

`build` is an example, not a contract: the accessors return plain
dictionaries, so a TileMapLayer, a custom renderer, or a gameplay grid can
consume the same data without the builder.

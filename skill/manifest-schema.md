# Manifest schemas + consuming an export

GAM has TWO manifest files. Do not confuse them:

| File | What | Identity model |
|---|---|---|
| `output/manifest.json` | record of the last export RUN (what was written, with hashes) | tree snapshot incl. internal ids |
| `library/<tab>/<sub>/manifest.json` | live MIRROR of one subtab's DB state, the recovery archive | uuid-free, names only |

## 1. `output/manifest.json` (MANIFEST_VERSION 1)

```json
{
  "export": {"version": 1, "stamp": 1764864000,
             "created_at": "2026-12-04T17:00:00",
             "options": {"resize": true, "resample": "nearest", "...": "..."}},
  "files": [
    {"path": "assets/icons/hud/crosshair.png", "kind": "asset",
     "source_sha": "<library file sha>", "output_sha": "<written bytes sha>",
     "target": [32, 32], "approved": true, "native": [64, 64]}
  ],
  "tabs": [ {"name": "icons", "subtabs": {"hud": {
      "name": "hud", "kind": "image", "display": "list", "config": {},
      "assets": [ {"id": "...", "name": "crosshair", "description": "",
                   "done": true, "target_w": 32, "target_h": 32,
                   "files": [{"id": "...", "role": "final", "path": "...", "ext": "png",
                              "width": 64, "height": 64, "sha256": "...", "approved": true}],
                   "caps": [{"type_name": "Tags", "builtin_key": "tags",
                             "label": "", "payload": {"values": ["ui"]},
                             "approved": false, "cardinality": "one"}]}]}}}]
}
```

`files[].kind`: `asset` (resized final), `reference`, `preview`, or
`registry` (animations.json / text tree / floorplan tree /
db-dump). `path` is relative to `output/`. The `tabs` block is the full
scoped tree at run time.

Sibling outputs: `assets/…png`, `text/<tab>/<sub>/<asset>.json`
(description, done, capability payloads incl. `text_body`, entries,
owned-field data), `floorplans/<tab>/<sub>/<asset>.json`,
`godot/gam_animations.gd` / `gam_text.gd` / `gam_events.gd` /
`gam_floorplan.gd` (each toggleable), the compat
`floorplans/gam_floorplan.gd`, `animations.json`, `db-dump.json` (when
opted in).

## 2. `library/<tab>/<sub>/manifest.json` (mirror, version 1)

Written by the API after every mutation; what `POST /api/admin/rebuild`
consumes. See frontend/wiki/json-outputs.md §8 for the annotated example.
Key properties:

- no uuids anywhere (`synced_at` is the only volatile field);
- `assets[]` ordered by the DB sort order, each with `files[]` (role,
  ordinal, library-relative path, original_path, ext, width/height,
  bytes, sha256, approved) and `capabilities[]` (type_name, builtin_key,
  label, payload, approved, sort_order);
- `types[]` embeds every CUSTOM type used in the subtab (full
  field_schema/cardinality/runner/shows_on; `owned: true` marks the
  subtab's entry/fields type); built-ins are referenced, never embedded.
- a floorplan asset also carries a `floorplan` object with dimensions, the
  selected object types by name (and their movement flags), cells, edges,
  in-cell placements, portals and tagged spawns. A spawn carries its
  trigger, envelope, pool targets as `obj_path` and the Event `mechanism`
  with locators. Linked assets are `Tab/Sub/Asset` paths.

## 3. Consuming an export in Godot (worked loop)

Every export ships the loader scripts under `godot/` (canonical sources:
`app/gam/gam_*.gd`, the only version that exists):
`gam_animations.gd` (`GamAnimations.build_sprite_frames(key)` -> a
`SpriteFrames` with one animation per clip plus `strip`, and
`standby_texture(key)`), `gam_text.gd` (text-tree walk, capability and
locator reads), `gam_events.gd` (`GamEvents.walk` over flow segments,
effect/gate/roll examples) and `gam_floorplan.gd` (parse a plan, expand
cells, per-cell overlay glyphs, portals, movement helpers, default-art
builder). They implement the §4/§20.7 contract and mirror the shipped
canvas viewer.
If you write your own loader instead, these are the traps:

- `frame_padding_*` is the GUTTER between cells: the region stays
  `frame_w x frame_h`, the step is `frame_w + frame_padding_x`
  (shrinking the region is wrong).
- Pin `set_animation_speed(anim, 1.0)` before `add_frame`: then the
  per-frame `duration` values are literal seconds.
- A start cell missing from the scan gives `find() == -1`; clamp with
  `maxi(0, ...)` before slicing cyclically.
- A fresh `SpriteFrames` ships one animation ("idle" in modern engines,
  "default" in older): remove it before adding yours.

The manifest tree is the run record; `animations.json` and `text/` are
the game data:

```gdscript
# res://assets is the exported output/ folder, copied into the project.
var mf := _load_json("res://assets/manifest.json")
for t in mf["tabs"]:
	for sname in t["subtabs"]:
		for a in t["subtabs"][sname]["assets"]:
			var p := "res://assets/assets/%s/%s/%s.png" % [t["name"], sname, a["name"]]
			if FileAccess.file_exists(p):
				var tex := load(p)   # textures imported on editor import
				# index by "tab/subtab/name" for your lookup
```

`animations.json` → `SpriteFrames` (approved strips+clips only) is what
the Manual's `GamAnimations` builds; the defaults note: treat any
missing `sheet_offset_*`/`frame_padding_*` (strip record) or
`start_col`/`start_row` (clips) as 0, `duration` as 0.25, `loop` as
TRUE, but an explicit `"loop": false` means play once. Strip entries
also carry `standby` (frame index) and `play_direction`; non-falsy
schema defaults like `"play_direction": "none"` are NOT dropped. Frame
order follows the grid traversal (Manual §4, PLAN §20.7): `vertical`
walks column-by-column and continues at the next column's top edge, `none`/
`horizontal` walks rows; both wrap to cell (0,0) past the sheet.
Approval gates only this registry: `assets/*.png` exports every asset
with a final approved or not.

`text/<tab>/<sub>/<asset>.json` → dialogue/localization:
`capabilities.text_body.body` is markdown; `capabilities["<entry type>"]`
holds blank-subtab entries keyed by label; Event payloads expose the
`segments` flow tree (kind values: text/requirement/choice/outcome/
effect) to map onto your dialogue runtime.

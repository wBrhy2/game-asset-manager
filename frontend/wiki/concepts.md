# Core concepts

## Hierarchy

**Tab → subtab → asset.** Assets always live in a subtab.

- Tabs are organizational and start empty. Creating a tab asks a name
  (plus a kind used only to prefill subtab creation). It creates no
  subtab and no folders. A tab with zero subtabs shows buttons for
  creating an image, text, or blank subtab.
- A subtab has a `kind` (`image`, `text`, `blank` or `floorplan`), a
  `display` (`list` or `gallery`) and a `config` jsonb. The only shipped
  config key is `process_policy` (`quantize` / `colors` / `dither`). It
  applies whenever the save pipeline writes a working copy (upload,
  transform/reset, adopt). Subtab folders are created under `library/`
  with the subtab.
- The sort select at the right of the subtab bar only changes what you
  see (manual order, name A-Z or Z-A, most assets, kind), remembered per
  browser. The shared stored order is never rewritten.
![Subtab bar with kind labels and menu buttons](img/m02-subtab-bar.png)

![Gallery display subtab with icon assets](img/r09-gallery-display.png)

- An asset has a name, description, sort order and a `done` review
  checkbox. It can also carry a target size (`target_w`/`target_h`,
  0 < n ≤ 16384, NULL = native).
- An asset's game art is one slot. Replacing it is never destructive.
  The superseded working copy and original stay on disk as
  `<name>-v1.*`, `-v2.*`, and so on beside the canonical file, and the DB keeps
  pointing at the versionless name.
- Every save pushes the same trail. A source save archives the previous
  source too, so a version can hold game art, a source, or both, and the
  source is asset content like any other (it flattens to PNG whenever a
  preview is needed). The asset row's `versions:` strip cycles the preview
  through them, restores any one (the current content is archived as the
  next version first) or trashes just that one. Its `manage` button opens
  the same trail as a thumbnail grid where several versions can be
  selected and trashed together. Numbers are never reused
  downward: the next save is the highest + 1.
- Retention can trim the trail (Settings, Version retention, with a per-asset
  override from the versions strip): keep rules by count and age, optionally
  scoped to versions holding game art or a source, combined with ANY or ALL,
  plus an optional per-asset storage cap. Purged versions move to
  `.deleted/`, never hard-erased.

![Version strip under the game art with the restore button](img/m07-version-strip.png)

![Restore version confirmation dialog](img/m08-restore-dialog.png)

## Identity rules (the schema constitution)

- `id` is an immutable uuid. It never appears in filenames or in
  game-facing JSON (`animations.json`, `text/*.json` and the library
  mirrors are uuid-free by rule). The export run's `manifest.json`
  records internal ids as a reference of what was written.
- The typed `name` is mutable and IS the export filename. Names are
  stored as machine keys: NFC-normalized, trimmed, lowercase, with runs
  of spaces folded to one underscore. Type `Hero Idle` and it is stored,
  filed and exported as `hero_idle`. The row input then shows the stored
  form. Uniqueness is case-insensitive (`lower(name)`) within its scope:
  tabs globally, subtabs within a tab, assets within a subtab. One shared
  validator enforces it (see [API protocol](api.md)).
- There are no denormalized copies. Anything needing a name resolves it
  at read/export time.
- Every foreign key declares its ON DELETE: owned children CASCADE,
  referenced rows RESTRICT.
- Renaming anything moves the corresponding `library/` path inside the
  same DB transaction.

## Blueprints: types and instances

The Utilities menu calls the type manager **Blueprints** (the API and the
database keep the name `capability`).

A **capability type** describes a form: a name, `cardinality`
(`one` or `many`), a `field_schema` (ordered typed field definitions)
and `shows_on` (which subtab kinds it appears on). It can also carry an
`output_kind` (`image` or `json`) and a `runner` (`godot` or `python`).
`pil` is reserved but unusable: it stays in the CHECK only. See
[Script runners](scripts.md).

A **capability instance** (a "+" click on an asset) attaches a labeled
`payload` object to one asset. The payload is validated against its
type's schema by the same rules server-side and client-side. Instances
carry `approved` and `sort_order`. Uniqueness: `(asset, type, label)`.

- **Global types** are created in the Blueprints screen. Built-ins are
  delete-protected but fully editable.
- **Owned types** belong to one subtab (`owner_subtab_id`) and are
  deleted with it. A blank subtab always owns a `many` entries type (its rows are
  capability instances, the events-manager pattern generalized). An
  image/text subtab owns a `one` fields type only when a schema was
  supplied through a template or explicit `entry_fields`.
- **Built-ins seeded**: `text_body`, `godot_script`, `sprite_strip`,
  `animation_clip`, `palette`, `tags`, and **Event** (`event`, the text +
  blank record type). Art built-ins show on image subtabs only. Text
  body and tags show everywhere.

![Blueprints screen listing built-in and custom types](img/r06-capabilities.png)

![Capability type designer editing the custom quest type](img/m23-capability-designer.png)

### Quick-add bar

Each asset row has one horizontal row of quick-add buttons: `+ text body`,
`+ event`, `+ tags`, `+ sprite strip`, `+ animation`, `+ palette`,
`+ godot script`, plus `+ more…` for user types and `many` caps. They
POST an empty payload made valid by starter defaults. Singleton ("one")
quick-adds hide once present. **API-level auto-seeding:** creating an
asset already attaches a starter set by subtab kind. Image and text
assets get `tags`, text assets also get a `text_body`, and the owned
fields singleton appears when the subtab defines one (blank subtabs seed
nothing). API/MCP clients must PATCH those existing instances, not POST
duplicates. A second `one`-cardinality instance is a 409. Adding an
`animation_clip` to an asset
without a `sprite_strip` seeds the strip automatically (API-level, so
every client gets it). `+ animation` auto-labels clips "clip N".

### Animation viewer

The `sprite_strip` and `animation_clip` blocks each carry a `▶ view`
button. It opens a canvas previewer inside the block. The strip view
plays the **standby frame** by default and can switch to the full strip
or any clip mapped on the asset. A clip view plays just that clip. The
preview reads your **live edits**: changing frames, frame size, rows,
frames per row, offsets, padding, standby index, loop or a clip's
start/duration re-renders the canvas instantly. You can tune the grid
until the frames line up before anything is saved. The strip schema
fields: `Frames`, `Frame size`, sheet offsets, frame padding,
`Frames per row (0=single)`, `Rows (0=auto)` (auto = ceil(frames / per
row)), `Standby frame`, `Loop` (the strip-wide default, but a clip's own
Loop wins during clip playback), `Play direction`. Frames traverse the
grid along rows, or down columns when `vertical`. A run that hits the
sheet edge continues in the next row or column, and past the last cell
it wraps back to the start. The info line under the canvas states that
traversal (`→ horizontal` / `↓ vertical`). `⊞ detect size` measures the
game art image against the current grid and fills `Frame size` for you.

![Sprite strip viewer playing a frame from the grid](img/r02-animation-viewer.png)

![Animation strip fields with viewer controls](img/m11-animation-strip.png)

![Animation clip block with its own viewer](img/m12-animation-clip.png)

![Vertical strip with direction set](img/m11b-strip-direction.png)

### Pixel editing in Piskel, Pixelorama and LibreSprite

The game art row's pencil opens the asset in one of the pixel-art editors
served by the same app. Piskel lives at `/piskel-edit.html?asset=<id>`,
Pixelorama at `/pixelorama-edit.html?asset=<id>` and LibreSprite at
`/libresprite-edit.html?asset=<id>`. With no default set, a dialog asks
which one each time. The Image editor card in Settings stores a default per
account (ask each time, Piskel, Pixelorama or LibreSprite), so it follows
you to other devices. The `+ new` button in the game art header is always
there, even on an asset with no files yet: it opens the same chooser, and
the editor starts a blank canvas at the asset's target size (32x32 when
unset).

An asset has ONE content: the stored file. It can be a PNG, or an editor
document (`.piskel`, `.pxo`, `.kra`, `.aseprite`, ...) kept as-is with every
layer, frame and palette. The server also renders a flattened PNG of it,
which is what thumbnails and exports use.

- Each editor reads its own format: Piskel reads `.piskel`, Pixelorama reads
  `.pxo`. When the stored document is another format, the editor opens a
  flattened PNG copy instead (one row of frames, rendered by the server on
  demand), with a note in the status line. The thumbnail in the editor
  chooser and in the asset row is that same copy.
- Saving from an editor uploads its document as the asset's content. The
  previous content becomes a version and the flattened PNG is regenerated.
  Ctrl+S in Piskel and Save in Pixelorama both do this.
- Opening order: the stored document first. If there is none, the image is
  loaded, and an asset with `sprite_strip` settings is split into frames with
  that same grid math. An asset with nothing at all opens blank.
- In Piskel, the SAVE TO GAM SERVER section of the save menu mirrors this:
  Save as .piskel uploads the document, Save spritesheet as .png uploads the
  rendered sheet instead. Both keep the old content as a version. Save frame
  as .png does the same with only the frame in view. The columns and rows
  fields are the export panel's spritesheet layout, one value shown in both
  places.
- In Pixelorama, Save uploads the `.pxo`, and the GAM menu's Publish game art
  to GAM renders the animation as one horizontal framesheet, uploads it as
  the image (previous versions archive), and then asks the sprite strip
  question.
- The export panels keep each editor's native behavior: files download.
- After a spritesheet publish you are asked whether to update the sprite strip
  settings to match the saved sheet (frame size, count, rows).

Agents can drive an open editor page too. The GAM MCP server carries the
`editor_*` tools, and each open page connects to GAM over `/ws/editor` with
the session cookie. An agent then runs ops (pixel edits, frame and layer
changes, palette, undo) against that page, and every edit goes through the
editor's own undo. The tool list is in mcp.md.

Both editors are forks kept in `piskel/` and `pixelorama/` and built into the
image, so neither toolchain is needed on your machine. GAM is normally served
over plain HTTP on the LAN, where Pixelorama runs without audio (browsers only
expose the audio worklet in a secure context). Reach GAM over HTTPS or
localhost and sound works too.

Blockbench is the hosted 3D editor, offered by the same pencil. It reads
`.bbmodel` documents, and any other stored format starts a new project. It
saves the document back, and its "publish preview as game art" uploads the
rendered PNG together with the model in one request. Its File menu carries
the GAM actions.

### Desktop painting with Krita

Krita runs on your own machine, not in the browser, so GAM talks to it through
an optional plugin in the release's `krita-addon/` folder. Install it into
Krita's `pykrita` folder and enable it in Krita's Python Plugin Manager (the
steps are in that folder's README), then give it the GAM server URL and your
account once.

The plugin adds GAM actions to Krita's menu:

- **Open from server** lists tabs, subtabs and assets with a preview. It takes
  the advisory checkout and opens the asset's document: a `.kra` directly, any
  other format as its flattened PNG copy.
- **Save to GAM** uploads the document and its flattened PNG in one request.
  The previous version is archived.
- **Rename asset** renames it in GAM (its files move with it), and **release
  checkout** frees the advisory lock. Closing the document releases it too.

### 3D work in Blender

Blender runs on your own machine too, and `blender-addon/` is its optional
add-on. Install the zip from Preferences > Add-ons > Install from Disk, then
set the server URL and your account once. Its GAM panel in the 3D viewport
sidebar imports an asset's game art or reference image, optionally onto a
sized plane. It saves back either a render as the asset's game art, with the
current `.blend` as its document in one request, or the `.blend` alone as the
document. Rename and release checkout work like Krita's.

A `.blend` document is stored as-is: GAM cannot render it, so its tile
thumbnail is the game art PNG that was saved with it.

### Tiled, GIMP and Inkscape

Three more optional desktop plugins live in the release, each with install
steps in its own README:

- `tiled-addon/` (File > GAM) imports an asset's image into your map
  folder and uploads a rendered map as game art. Tiled's script engine has
  no network API, so it drives `curl`. Keep curl installed.
- `gimp-addon/` (GIMP 3, Image > GAM) opens an asset's document or image
  and saves the current image back as game art.
- `inkscape-addon/` (Extensions > GAM) uploads the drawing as game art and
  inserts an asset's game art into the drawing. Its credentials come from
  the environment or `~/.config/gam/config.json` (mode 600), never from the
  dialog, because Inkscape remembers dialog values.
- `fontforge-addon/` (Tools > GAM) opens a font asset's document and saves
  the generated `.ttf` back; it reads the same credential file.

### Working together

The asset screen refreshes itself: every few seconds it asks the server for a
cheap library fingerprint and, when something changed, re-reads the view and
re-renders only what differs. It pauses while a dialog is open, a field has
focus or you just clicked, so an automatic update never eats input.

Each asset row carries one lock chip. Opened in an editor, the asset is
checked out for you (renewed while the editor window stays open, released
when it closes). The chip reads "check out" when free and "🔒 name" while
held. Clicking a held chip asks for confirmation and then cancels the
check-out, whoever holds it. The holder is warned they may still be
editing. This is a soft lock: it coordinates people, it does not block
saving, and it expires on its own two minutes after the last heartbeat.

### Tags

The `tags` capability renders as a dropdown over the `tags` vocab (pick
to add), removable chips, and a `+ new tag` field that registers a new
vocab value. The payload stores the list under `values`.

![Tags capability with chips and the pick dropdown](img/m10-tags-picker.png)

### Event records

The seeded Event type holds one flow: a `segments` group. Each segment is
`{kind, text, image, target, param, amount, weight, children}`. `kind`
comes from the `event_segment_kind` vocab (text, requirement, choice,
outcome, effect). Mint a new vocab value and the editor offers it.
`image` is a file_ref and `target` an obj_ref.
Nesting runs 4 deep through `children`. Prose is a leading `text`
segment. Migration 013 converted the older
choices/outcomes/consequences columns into this shape. Migration 015
renamed the kind `consequence` to `effect`. Migration 018 added the
per-segment image field at every depth. 022 added the target field.

The editor trims the slots per kind, because each field has one job:

| kind | What it is | Fields it edits |
|---|---|---|
| `text` | prose / setting line | `text` only (+ optional target) |
| `choice` | a player option | `text`, then children (+ optional target) |
| `outcome` | a roll branch under a choice | `text`, `weight` (the row shows the computed **% chance** among sibling outcomes), then children (+ optional target) |
| `requirement` | a gate, rendered `if <var> <amount>` | `param` = which game variable, `amount` = comparison value (number = threshold, string/bool = equality), optional `target` = whose variable |
| `effect` | the actual mutation, rendered `→ <var> <amount>` | `param` = which game variable, `amount` = value (number = delta, string = assignment, bool = set-to), optional `target` = whose variable |

The **effect** row is where the game's variables change: `param` names
the variable, `amount` is its **value slot**. Outcomes roll. They carry no
variable edits. `param` is a **registered value**: a vocab
field on the `game_var` namespace. It renders as a dropdown with an
inline mint option on gate/effect rows and the leaf chips. Each option
shows its registered type in parentheses, `gold (numeric)`, to guide the
pick. Unregistered legacy values stay plain. Minting from a flow
row asks for a name **and a type** (numeric/string/boolean). Registered
vars are **typed**. The `amount` widget follows the var's kind: a number
input for `int`, text for `string`, a true/false picker for `bool`. An
amount whose JSON type contradicts the registered kind
rejects 422 `var_type`. An empty value is always valid (untyped no-op
rows exist). Unregistered names are rejected (422 `vocab_unknown`). An
empty param stays valid. GAM stores the name and never interprets it.
Your game runtime assigns the meaning. The Values screen lists every
variable with its kind and usage counts, and renaming one cascades into
every event that references it. Custom kinds keep the full row: the same
slots, your own reading. With a `target`, the same variable name is read
per object: `→ active true` at `Characters/NPCs/npc1` means "npc1's
active", while an untargeted row is the global/player reading.

![Event flow with text, requirement, choice, outcomes and effects](img/r03-event-flow.png)

### Targeting an object (obj_ref)

Any obj_ref field (the Event `target` slot or a custom type's field)
stores exactly one `{"obj_id": uuid}` naming a **tab, subtab or asset**
from anywhere in the library. The row's picker is a cascade, so only
existing objects are pickable: **Tab ▾** (the whole tab is then the
target), then **Subtab ▾**, then **Asset ▾** (assets load lazily per
subtab). ✕ clears. The uuid is immutable, so renames never break the
relationship. The mirror re-syncs the uuid-free name path
(`"obj_path": "Characters/NPCs/npc1"`, depth = kind) and the export
carries the fresh names. Saving with an unknown id rejects 422
`ownership`. Deleting the target later is allowed by design (nothing
blocks it), and Settings → Library integrity reports `dangling_obj_ref`
for every payload still pointing at the hole. Reads: `GET /api/objects?q=`
(search) and `GET /api/objects/{id}` (resolve for re-display).

![Custom quest field with the object target cascade](img/m14-objref-cascade.png)

### Targeting an image (file_ref)

Any file_ref field (the Event `image` slot, a script's `base_file`, or a
custom type's field) renders as a **searchable library picker**, not a
per-asset dropdown. Type a name. Results are labelled
`tab / subtab / asset · role · file` across the whole library, so an
event or script can point at art that lives in another tab. The value is
stored as `{"file_id": uuid}` (a file row survives every rename), shown
resolved, and read back through `GET /api/files`. Leaf effect/requirement
segments that carry an image show a small `· <file>` chip. See
[Script runners](scripts.md) for how a script consumes the reference.

![Library-wide file picker with labelled search results](img/m15-fileref-picker.png)

## Floorplans

A `floorplan` subtab turns each asset into a **cell map**. The editor is a
canvas with three layers over the same grid:

- **Cells.** One object type per cell, add-only: painting replaces, and
  the eraser deletes (absence is "void", nothing is stored for empty
  space). A cell type with `auto_wall` puts an edge object on its
  perimeter as you paint, using its own default wall type, the plan's
  default, or nothing. Open ground generates no walls. Next to a walled
  cell, it gets that neighbour's wall.
- **Between cells.** One object per cell border (a wall, a doorway, a
  window, or anything you invent). Pick a type, then Add or Remove, then
  click two adjacent cells. Removal is scoped to the selected type, so a
  door type can be erased without touching the wall beside it. Erasing a
  cell erases its borders.
- **In-cell.** Decorations or functional markers drawn as a glyph in the
  cell. Up to four per cell, laid out as center, halves, or quadrants.
  `single` places one, `many` places one independent copy per selected
  cell, `large` places one object spanning the selection with a letter per
  cell (`1a`, `1b`, and so on). Each can be tied to another asset in the
  library.
- **Portals.** A fourth marker layer: a named cell marker with an optional
  label and at most one partner, in the same plan or another one. Names are
  library-wide unique. The pair shares one colour (stored once on the
  link, never copied to both ends). Deleting a plan unlinks its partner.
- **Spawn points.** A fifth marker layer: a tagged cell marker. The tag is
  unique inside the plan and doubles as its state-variable key in the game.
  Each spawn carries a trigger, a runtime envelope (count, max active,
  cooldown) and a weighted pool. Trigger kinds ship as `on_load`,
  `on_enter`, `on_timer`, `on_var` and `on_event`, and you can invent more.
  A pool entry targets a whole tab, a subtab or one asset. One entry at
  100% is a fixed sprite. Several entries are a group of candidates with
  relative weights. The Event flow attached to a spawn expresses its
  conditions and effects (the same segment builder as the Event
  capability). The mechanism can reference the plan's spawn tags as game
  variables.

![Floorplan row zone with the plan summary and editor button](img/m40-floorplan-rowzone.png)

![Decks list with drawn plan previews in the row thumbs](img/m49-floorplan-list-preview.png)

![Decks gallery with drawn plan previews on the cards](img/m50-floorplan-gallery-preview.png)

![Floorplan editor with cells, walls, a doorway and in-cell plants](img/r15-floorplan-editor.png)

![Floorplan canvas with the painted deck](img/m41-floorplan-canvas.png)

![Portal fields with a cross-plan link and shared colour](img/m44-floorplan-portal-fields.png)

The **object library is global**: a type has a tag, a category
(`cell` / `edge` / `overlay`), a colour from the picker, an optional glyph,
and an optional linked asset (a texture, a scene, wall art). **Palettes**
are named saved selections of library objects. Applying one unions its
types into the plan, so a plan can borrow from any palette in any tab.

Movement data belongs to the type. A cell type can be non-passable. An edge
type can block movement, block sight and be a door. Spawn points are tagged
and pooled, each with its own trigger and Event flow. The pencil next
to a type edits the flags that fit its category. The editor has a spawn
tool and a movement overlay that tints blocked cells, blocked edges, doors
and the spawns. A doorway is only a marker: the game decides when it opens.
The export ships the data as `gam-floorplan/3`. Older plans still load with
walkable defaults, and a v2 plan's single spawn reads as a `player` record.

![Editor side panel with cell, edge and in-cell type rows](img/m42-floorplan-side-tools.png)

![Object type dialog with colour, glyph and linked asset picker](img/m43-floorplan-type-dialog.png)

![Library section with palette apply and save actions](img/m46-floorplan-library.png)

Every layer row is relational (`floorplan_object_types`,
`floorplan_palettes`, `floorplan_palette_types`, `floorplan_asset_types`,
`floorplans`, `floorplan_cells`, `floorplan_edges`,
`floorplan_placements`), keyed by uuid and constrained by real foreign
keys. Names are the export identity. Ids never leave the DB. Editing a
shared type from one floorplan's editor asks first. You can propagate
the change to every floorplan using it, or split off a copy under a new
unique key for this floorplan only. Its cells, edges and placements are
repointed. Palettes and other plans keep the original. A linked
asset is protected by `ON DELETE RESTRICT`: deleting it answers "in use by
N floorplan object type(s)" until you unlink it.

The plan size is capped per dimension by a Settings value (default
250), and the JSON export carries no fixed small-plan assumption.

## Relationship map (Links screen)

Every `obj_ref` in any capability payload is a **cross-object link**: one
asset pointing at another asset, a subtab, or a tab. The **Links** screen in
the topbar draws all of them as one diagram. It reads `GET /api/links`, which
is a projection of the `object_links` DB view (a single SQL query, derived on
read, never a stored copy).

Filters run across the top of the screen: **Tab** (links whose source or
target is in that tab), **Source type** (Event or a custom capability type),
**Link kind** (the Event segment kind: `effect`, `requirement`, `choice`,
`outcome`, `text`, a custom kind, or `field` for a plain custom obj_ref field),
**Target** (asset / subtab / tab / dangling), **Status** (live or dangling
only), and a free-text **Search** over names and paths. Diagram and Table are
two views of the same filtered rows. Edge labels can be switched off, and zoom
buttons resize the canvas.

The diagram groups nodes into columns by tab and boxes by subtab. Asset nodes
are solid, tab/subtab targets dashed, deleted targets red dashed in a
`dangling` column. `effect` edges are accented, so the "this event changes that
object" links stand out. Hovering a node or edge dims everything else and
shows a tooltip with the source type, value label, link kind, and payload
field path (for example `segments[2].children[0].target`). Clicking a node
opens that object in the library. The Table view lists the same links as
clickable source and target buttons.

![Links diagram with tab columns and accent effect edges](img/r04-links-map.png)

![Links filter bar with tab, type, kind, target and status filters](img/m18-links-filters.png)

![Links table view of the same filtered rows](img/m19-links-table.png)

Each asset row also carries a smaller **Links** panel with that asset's
outbound and inbound links, plus **open map ↗** which focuses the full
screen on it. Deleting a target is never blocked. The
map shows the dangling edge instead.

![Asset row links panel with outbound links and open map button](img/m20-asset-links-panel.png)

## Search

The topbar search box (press `/` to focus, Esc to close) queries every
name- and label-bearing table at once: tabs, subtabs, assets, capability
types, templates, registered values, floorplan object types, palettes and
portals. It matches names, labels, paths, descriptions and notes,
case-insensitively.

`*` is a wildcard. `idon*.png` finds `idontremember.png`, and the pattern is
anchored to the whole value like a glob, so `*ont.*` matches only when a dot
follows `ont` immediately. `%` and `_` are literal characters.

The target selector scopes the search to one level. Everything is the
default. Child levels (Files, Capabilities) still return the owning asset,
because that is the row you act on.

`+ filter` adds an AND-ed constraint on any field the server publishes at
`GET /api/search/fields`: capability data (the payload JSON), descriptions,
file paths, kinds, roles, notes, and so on. The catalog is the contract.
The UI builds its selects from it, so a new searchable field needs no
frontend change. Filters narrow the result set to the kinds they apply to:
a capability-data filter keeps asset rows only, and the matched
capability's type name is appended to the row's path. Payload search is a
plain text match over the JSON, not an indexed full-text search. At a
library's usual size that is instant.

Clicking a result navigates with the normal helpers: a tab opens its
screen, a subtab selects it, an asset expands and flashes in its list.
Agents get the same query as `search_library` over MCP.

## Vocab (type-as-data dropdowns)

Any dropdown reads the `vocab_entries` table. It is the game-side value
registry: small key+value rows, case-insensitively unique per
namespace (enforced in the API layer), one validation path. Event
`param` fields read the `game_var` namespace, so every variable the
effects gate or edit is listed and counted on the Values screen. The
`game_var` namespace is also the **typed** one. Each registered variable
carries a kind (`int`, `string` or `bool`) stored as a
`vocab_entry_types` row beside it (migration 020). The kind is visible on
the Values screen, mintable with the value, and changeable only while the
variable is unused (409). Any namespace can carry a kind row, but only
`game_var` kinds are enforced. A vocab
namespace needs no registration: posting its first value creates it.
Giving it a description does the same. A non-empty description
keeps an as-yet-empty namespace listed, which is exactly what the Values
screen's **+ new namespace** card does: name, first value and an optional
"what is this table for" comment. **Comments:** every card
header has an editable description (what the namespace is for and what
points at it). Every value row has an optional note (what that variable
means, e.g. `coins = player money, spent in shops`). Both are plain
metadata: they never enter payloads or export trees, and renaming a
value keeps its note. The note also surfaces as the dropdown option
tooltip when picking the value in any form.

**How a namespace gets used:** it is the option list that `vocab`/`tags`
fields of capability types and templates point at. In the field designer,
set a field's type to `vocab` (or `tags`), then pick the namespace from
the dropdown it now shows. Existing namespaces are listed, and
typing a new name still creates one. A field with no explicit vocab name
reads the namespace of its own key (a tags field without one defaults to
`tags`). Three namespaces are app structure (`event_segment_kind`,
`play_direction`, `text_format`). The Values screen
(`GET /api/vocab?manageable=1`) hides their built-in option rows. A
structural card only reappears when you mint a custom value into it, and
the inline event-form kind minting uses exactly that path. The raw
listing and the per-namespace endpoint stay complete for API clients.
The "── custom ──" option in the UI posts a new value and refreshes the
control. Built-in values are delete-protected,
and in-use values cannot be deleted (409). Rename them instead.
Renaming a registered value cascades through every payload that
references it and re-syncs the touched subtab mirrors, server-side in
one transaction. Never hand-edit payloads to rename a variable.

![Values card for the game_var namespace with typed rows](img/m21-values-card.png)

![New namespace form with name, first value and description](img/m22-values-new-namespace.png)

## Subtab templates

`subtab_templates` store a name, kind and `field_schema`. Saved from a
subtab's menu (snapshot of its owned schema) or the Blueprints screen,
they apply at subtab creation via `template_id`. They never mutate
existing subtabs.

![Subtab templates list with XML export buttons](img/m24-templates-xml.png)

## Review state and greying

Row status (draft / ready / greyed) is computed, never stored. Three
stored flags feed it: the asset `done` checkbox, `approved` on files, and
`approved` on capability instances.

**Greying rules** (Settings screen, stored in `app_settings` under
`greying_rules`) are predicate objects evaluated by one shared module.
Predicates: `file_role_present`, `capability_present`,
`capability_unapproved`, `field_null`, `field_empty`, `field_equals`,
`tag_in`. Effect is `grey` (dimmed, excluded from ready counts) or
`collapse` (done rows auto-collapse). The server reports live counts via
a preview endpoint while you build rules. The asset list answers with
server-decided verdicts. With rules saved, each row carries
`rule: {grey, collapse}` and the client renders it.

![Asset row head with the done checkbox ticked](img/m17-done-approved-rowhead.png)

![Greying rules builder card in Settings](img/m29-settings-greying.png)

## Approval history and the completion report

Every flip of a review flag is appended to `approval_events` with its
timestamp, actor and grouping context (tab, subtab, asset, capability
type, file role). Content replacements that invalidate an approval (a new
game art upload, a version restore, adopting a preview) log the revoke with
no actor. Rebuild repairs restore state without logging.

Utilities → Completion reports reads it through `GET /api/reports/completion`.
Current completion is always shown. Picking a period adds gained/lost/net
and a rate per group, a bucketed series with cumulative net, and an as-of
snapshot rebuilt from the latest decision per entity. Events written by
the migration 031 backfill are flagged and can be included, excluded or
isolated. Rows group by tab, subtab, type and optionally person. The type
column holds the capability type for values and the file role for files.
Person grouping puts approved rows under their approver and the rest
under (unassigned).

The report is read-only. It is gated by `report.view` and narrows to the
tabs the account can view. Nothing reaches the library, the manifests or
the export tree.

## Redeemable codes

Utilities → Keys & codes mints the codes a game hands out. Three schemes share
one model:

- A **key type** is a family of codes. It fixes the scheme and the expiry
  epoch, and owns a gift catalog, secrets and a ledger.
- A **gift** is one catalog entry with a frozen index. A code carries the
  index only, and the game reads the catalog to learn the reward.
- A **secret** is the key material. Several can stay active at
  once, so rotation does not kill codes already out.
- The **ledger** records every issued or imported code. Burning a code is
  bookkeeping, because the game verifies offline.

The schemes differ in what ships and what cheating costs. Symmetric codes
ship their shared secret, so they are friction only. Toy-ECC codes ship a
public point over a deliberately small curve, so they are stronger
friction. RSA license files keep the private key in GAM and are the only
tier meant to hold. [Redeemable codes](codes.md) covers the formats, the
export and the Godot verifier.

## Deletion safety

Nothing deletes silently. Every entry point drives the same flow: the
chip's ⋮ menu button, the right-click menu, and the Settings → Delete
tabs per-subtab buttons.

- Tabs delete only when they have zero subtabs (409 otherwise). Nothing
  cascade-deletes, so no confirmation body is needed.
- Subtabs holding assets need a second call with
  `{"confirm": "<exact subtab name>"}` (the first returns 409
  `needs_confirmation`. An empty confirm re-409s, a wrong name is 422).
  This applies to reassign mode too, since owned entry instances are
  purged either way.
- DB rows purge fully via declared cascades. Library paths go to
  `library/.deleted/<label>-<timestamp>/`. They do not vanish.
- A capability type with instances cannot be deleted (FK RESTRICT reports
  how many assets use it). Built-ins are never deletable.

![Subtab purge dialog asking for the typed subtab name](img/m36-subtab-delete-modal.png)

See [On-disk layout](storage.md) for the trash mechanics and
[API protocol](api.md) for the exact request shapes.

## Accounts and permissions

Sign-in is multi-user. The first startup seeds one admin account from
`GAM_USER`/`GAM_PASSWORD`. That admin then creates everyone else on
Utilities → Users. Passwords are salted PBKDF2 hashes in the `users` table.
The environment pair stops mattering after the seed.

Permissions are per-account checkboxes, not fixed roles. Eighteen keys
live in one registry (`app/gam/perms.py`, served at `GET /api/perms`):

| Area | Write key | Delete key |
|---|---|---|
| Tabs / subtabs / assets | `library.write` | `library.delete` |
| Files (upload, approve, transform, adopt, restore) | `files.write` | `files.delete` |
| Capability types, instances, templates, XML import | `caps.write` | `caps.delete` |
| Values registry (variables, tags, annotations) | `vocab.write` | `vocab.delete` |

Standalone keys: `review.approve` (mark done / approve files and
capabilities, records the approving username), `report.view` (the
completion report), `run.godot`, `run.python` (executing scripts, see
[Script runners](scripts.md)), `export.run`, `export.prune`,
`settings.write` (rules + bulk un-verify), `admin.rebuild`, `admin.backup`
(the db-dump carries the users table) and `users.manage`. `*` covers
everything, including keys added in future versions, and the admin holds
`*`.

Tab access is a second axis. An account is either "all tabs"
(including tabs created later) or has per-tab `view` / `edit` grants. No
grant means the tab is hidden. `view` allows reads. `edit` allows writes
inside that tab. Area permissions still apply, and deletes still need the
matching delete key. Export preview/run is limited to all-tabs accounts.
New accounts start with no tab access.

![The Users screen with the permission model](img/m11-settings-users.png)

The rules that make this predictable:

- **Reads are free (within scope).** Every signed-in account can read the
  tabs it can see, except the account list itself (`GET /api/users` needs
  `users.manage`) and the completion report (`report.view`). Tab scope
  decides which tabs exist for that account. A read-only browsing account
  is one with no write boxes ticked and view access to the tabs it should
  see.
- **One check, three entry points.** The middleware grades every `/api/`
  request against the route table. MCP tools call REST in-process and
  re-enter the same middleware, so the web UI, the HTTP API, and MCP
  cannot drift. A denial is `403 {"detail":{"permission":"<key>"}}`.
  Routes missing from the table demand `*`: new endpoints start
  admin-only and never widen writer accounts by accident.
- **No lockout.** The last holder of `users.manage` can never be deleted
  or demoted. Anyone may change their own password at any time.
- **Sessions follow secrets.** A password change or rename kills that
  account's cookie and bearer token. Other accounts keep their sessions.

The UI hides buttons whose key you lack. That is display only. The server
decides. A banner stays up while the seeded `gam`/`gam` credentials are
still in use.

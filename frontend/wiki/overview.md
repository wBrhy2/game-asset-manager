# Overview

GAM (Game Asset Manager) is a self-hosted asset manager for game projects.
You organize content as **tabs → subtabs → assets**, attach files and
typed capabilities, and export the asset tree plus JSON registries. It
runs as one `docker compose` stack: a FastAPI app, Postgres 16 and an
mDNS announcer. Multi-user accounts are
built in, with per-account permissions and port 8420 by default. A
Tailscale sidecar can bring collaborators in through your own tailnet.
It stays inert until an admin consents (hardened passwords plus the
Settings switch, no host file). Settings → Network walks you through it
([Running & ops](ops.md)).

The workflows are ported from an earlier project's asset tool. Nothing
game-specific ships in the product.

## The shape of the product

- **Structure is data, never schema.** Creating a tab, subtab, capability
  type, or dropdown value creates rows (and folders). It never creates
  tables and never needs a code change. The core DB schema is fixed.
- **Typed names are the export filenames.** An asset's name, unique
  case-insensitively within its subtab, becomes
  `output/assets/<tab>/<subtab>/<name>.png`. Ids are internal uuids. They
  never appear in library paths, folder mirrors or game-facing JSON. The
  export `manifest.json` records them as internal reference only.
- **The database is an index, the filesystem is the archive.** Every
  upload lives under `library/` at a human-readable path, and every subtab
  keeps a `manifest.json` mirror of its full DB state. If the database is
  destroyed, `POST /api/admin/rebuild` reconstructs it from disk alone.
- **Everything addable is a capability.** Text bodies, animation clips,
  sprite strips, palettes, Godot/python generation scripts, tags, event
  records and user-defined types all use one "+" engine. One form
  generator and one payload validator serve them all.
- **Destructive operations are staged.** Export writes to staging, diffs
  against the current output, then swaps atomically with an archive.
  Deleting a subtab that holds assets asks you to type its name. A tab
  deletes only when it is empty. Nothing is silently
  overwritten.

## Subtab kinds

A subtab's kind picks the default editor. It only picks the default: any
asset can still take files and any capability.

| Kind | For | Row UI |
|---|---|---|
| `image` | sprite / icon / art pipeline | name + description + file slots, target size, optional gallery |
| `text` | freeform documents, lore | long-form markdown body, still takes ref images |
| `blank` | event-style records with repeated typed entries | entry list backed by an auto-created capability type |
| `floorplan` | cell maps: rooms, terrain, walls, doors, decorations | canvas editor over five layers (cells, edges, in-cell objects, portals, spawn points), backed by the global floorplan object library, with per-type movement flags and weighted spawn pools carrying Event mechanics |

A tab can hold subtabs of different kinds at once, and every kind still
takes files and capabilities.

![Text subtab with a markdown log entry expanded](img/r08-text-subtab.png)

![Blank subtab with an entry record expanded](img/r08b-blank-entries.png)

![Text body editor on a text asset](img/m39-text-body-editor.png)

![Floorplan editor open on a painted deck plan](img/r15-floorplan-editor.png)

## The screens

| Screen | What happens there |
|---|---|
| **Tabs** (topbar tab buttons) | the asset editor: tab nav, subtab bar, collapsible asset rows, quick-add capability bar. Every tab/subtab chip carries a ⋮ menu button (right-click works too) |
| **Blueprints** | capability type manager (create, edit fields, XML export/import), subtab templates |
| **Values** | the game-variable and dropdown registries: namespaces, usage counts, add (with a type: numeric / string / boolean), retype, rename (cascades into events) and delete. The curated view hides the fixed options of app-internal namespaces |
| **Links** | the cross-object relationship map: every `obj_ref` link drawn as a filterable diagram |
| **Completion reports** | approval counts and percentages by tab/subtab/type, a date range for progress over time, and optional person grouping (needs `report.view`) |
| **Keys & codes** | redeemable code generator: key types, gift catalogs, secrets, the issuance ledger and CSV import/export |
| **Export** | scope + options, preflight report, diff, run history |
| **Settings** | instance banner name, greying-rule builder, bulk un-verify job, library integrity audit, rebuild from library, tab/subtab deletion, appearance (dark/light/custom theme colors), network card |
| **Users** | accounts and their permission boxes, tab access, password resets (needs `users.manage`) |
| **Jobs** | queue monitor, log viewer, cancel, batch script render |
| **Manual** | this built-in reference |

The topbar search box (press `/`) searches the whole library at once, with
wildcards and user-composed filters. The Search section in
[Core concepts](concepts.md) covers it.

![Library screen with an image asset expanded](img/r01-library-overview.png)

![The built-in manual rendering this page](img/r14-manual-screen.png)

![Settings Appearance card with theme choices](img/m28-settings-appearance.png)

![Library in the light theme](img/r13-light-theme.png)

![Utilities menu holding the permanent screens](img/m48-utilities-menu.png)

## Where things stand

Milestones M0-M6 are done: container stack, CRUD + validation, uploads,
capability engine, jobs + runners, export + settings, and M6. M6 adds
per-subtab `manifest.json` mirrors, `/api/admin/rebuild` (DB rebuilt from
disk), the built-in MCP server (`/mcp`) with its stdio bridge, the agent
skill and these docs. Later increments add lazy fields, quick-adds and
templates, kind visibility with events and group fields, lazy type
creation with the python runner and XML portability, and the
`structured` → `blank` kind rename. They also add the Event v2 flow
rebuild (migration 013), the effect-kind rename and per-kind field trim
(migration 015), the animation viewer and strip grid fields (migration
016), and library-wide script targeting with the GAM_CTX contract
(migrations 017/018). Further rounds add per-instance mDNS
advertisement, the game-variable registry and Values screen (migration
019, with the screen's manageable view over the structural vocab trio),
grid-traversal animation playback, and typed game variables (`int` /
`string` / `bool` registry kinds with type-aware amount widgets,
migration 020). Tab buttons now carry a done/total label, and every
context menu sits behind a visible ⋮ button. The Settings delete card is
actionable per subtab. The Values screen gained table descriptions,
per-value notes and a designer namespace combo (migration 021). Later
migrations add object targets in Event rows (022), multi-user accounts
with per-tab access (023/024), the cross-object links map (025/026),
floorplans with portals, movement data and spawn pools (027-029, 032/033),
editable documents (030), approval history (031), redeemable codes (034) and
per-account preferences (039).

## Quick start

```bash
git clone <your-gitlab>/game-asset-manager gam && cd gam
docker compose up -d          # pulls the CI-built image
# sign in at http://localhost:8420 (gam / gam by default). Set a real
# account on Utilities -> Users. The app keeps a banner up until you do.
```

The image comes from the GitHub container registry, so a host needs one
`docker login ghcr.io -u <user> -p <read_packages token>`
before the first pull ([Running & ops](ops.md)).

## The workflow

The loop the whole product exists for:

1. **Create a tab** (`+ tab`). Tabs are organizational and start empty.
2. **Pick a subtab kind** on the empty-tab card: **+ image subtab** for
   art, **+ text subtab** for prose/markdown, **+ blank subtab** for
   record tables (the blank dialog's fields step defines the entry
   schema, and you can also add fields later).

   ![Create tab dialog](img/m04-create-tab-dialog.png)

   ![Create subtab dialog with kind choices](img/m03-create-subtab-dialog.png)
3. **Add assets.** Image subtabs: upload the **game art** and any number of
   **references** (a reference never becomes a path. The typed name is
   the path). The ⇪ arrow on the game art row uploads or replaces it, and the
   + box in the reference section adds reference images.
   Replacing the game art never destroys anything: the old working
   copy + original stay on disk as `-v1`, `-v2`, and so on, and the row's
   version strip under the image lets you cycle through them and restore
   any one.
   The pencil on game art opens a **pixel-art editor**: Piskel or
   Pixelorama (a per-account default lives in Settings). The document is the
   asset's content (reopening keeps layers and frames) and a spritesheet
   publish goes through the same replacement path. A desktop
   Krita joins through the optional plugin described under Desktop painting
   with Krita in [Core concepts](concepts.md).
   The ⟳ button in the subtab row re-reads tabs, subtabs and assets from
   the server.
   Text subtabs: the row opens a markdown editor. Blank subtabs: entries
   are capability instances, the events-editor style form from your
   field schema.

   ![New asset toolbar](img/m05-asset-toolbar.png)

   ![Files zone with game art, reference art and upload slots](img/m06-files-zone.png)
4. **Attach capabilities** with the quick-add bar (+ sprite strip, +
   animation, + tags, + palette, + godot script, + event, and more). The
   `▶ view` button animates strips/clips live from your unsaved edits.
   Event effect/gate variables are registered values: pick one from the
   dropdown or mint it on the spot, and the Values tab shows every variable
   and where it is used. Each table card takes an editable "what is this
   for" description and each value a note that doubles as the dropdown
   tooltip. An effect can also point at a game object: the
   `target` cascade picks a tab, a subtab or an asset (say Characters /
   NPCs / npc1), and the export ships the resolved name locator, so your
   game reads "npc1's active = true".

   ![Quick-add capability bar on an asset row](img/m09b-quickbar-full.png)

   ![Event flow rows with typed variable dropdowns](img/m13-event-flow-rows.png)
5. **Generate art from art.** Write a script capability (GDScript or
   Python). The run gets everything through argv (`--out`, `--lib`,
   `--base`) plus a `GAM_CTX` JSON context file: your asset's names and
   absolute paths for its game art, your chosen base image, and any named
   inputs. Nothing about the hidden library layout has to be hardcoded,
   and references survive renames because you pick them from a
   library-wide searchable picker. Run it, watch the job, then promote
   the preview your way: **adopt as game art** becomes the working art (the
   one it replaces joins the `-vN` version archive), **add as image**
   copies it into the asset's image list as a new reference without
   touching anything that already exists.
6. **Approve** the game art and clips that are done (the integration
   meter + greying rules track the rest).
7. **Export** (Export screen → preview → run): staged, diffed,
   atomically swapped into `output/`: resized `assets/`, `text/` JSON,
   `animations.json` (approved strips+clips only), `manifest.json`
   record. Drop the folder into your game project.

   ![Clean export preflight result](img/m26-export-result.png)
8. **In Godot:** copy the output folder into the project and use the
   loader scripts the export ships under `godot/`:
   `GamAnimations.build_sprite_frames` builds `SpriteFrames` from
   `animations.json`, `GamText` and `GamEvents` read `text/*.json`,
   `GamFloorplan` reads the plans. The optional `godot-addon/` package
   adds a `GamMap` node and a `GamRuntime` helper on top. Their APIs are
   in [JSON structures](json-outputs.md).
9. **Recovery.** Any mutation keeps `library/<tab>/<sub>/manifest.json`
   current. If `data/postgres/` dies: bring the stack up empty, Settings
   → Rebuild from library (or `POST /api/admin/rebuild` with
   `confirm: REBUILD`), done. `GET /api/admin/integrity` (same screen)
   audits DB ↔ disk drift both ways, including stale mirrors, at any
   time. `scripts/live_db_loss_demo.py` (`create`, wipe, `verify`,
   `rebuild`) demonstrates the flow.

## Where to read on

- [Core concepts](concepts.md): kinds, capabilities, identity rules, review state
- [On-disk layout](storage.md): `library/` and `output/` structure
- [Database schema](db-schema.md): every table, FK and constraint
- [JSON structures](json-outputs.md): export files, field schemas, capability XML, the shipped Godot loaders
- [API protocol](api.md): endpoints, auth, error conventions
- [Script runners](scripts.md): the Godot / python contract
- [MCP protocol](mcp.md): built-in agent access at `/mcp`
- [Running & ops](ops.md): compose, env vars, CI, tests

## Support

The tool is provided for free. If you use it on a revenue generating
project, a courtesy contribution of $50 after you have thoroughly tested
the tool is appreciated: <https://ko-fi.com/beacondark>

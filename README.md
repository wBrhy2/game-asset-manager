# GAM: Game Asset Manager

A self-hosted asset manager for game projects. Content lives as **tabs →
subtabs → assets**. An asset can be art, text, a record table, or a cell
map.

Text subtabs have a click-through event builder with four nested layers. Events can point at other assets and carry weighted or conditional flows.

Each image asset holds files (game art plus unlimited references) and typed capabilities (animations, text bodies, event records, generation scripts, your own types). Capabilities add further editors. An animation capability, for example, configures and previews sprite animations.

One button exports to a folder your engine reads directly. The export includes resized art, JSON registries, event files and engine scripts for event integration. Engine support is limited for now.

The stack is one `docker compose` file: a FastAPI app, Postgres 16, a LAN announcer and an optional Tailscale tunnel for collaboration.

The tool is pay what you can, and source-available, with no subscription. I suggest a contribution of $50 per seat per server instance after you have tested it, or at least after you manage to release your project. If that's unrealistic for you, I get it, I've been there, just contribute what you can.

https://ko-fi.com/beacondark

## Screenshots

<p>
  <img src="frontend/wiki/img/r01-library-overview.png" width="49%"
       alt="Ships tab with the hero asset expanded showing game art, version strip and capabilities">
  <img src="frontend/wiki/img/r02-animation-viewer.png" width="49%"
       alt="Sprite strip editor with the live animation viewer open">
</p>
<p>
  <img src="frontend/wiki/img/r03-event-flow.png" width="49%"
       alt="Event flow editor with a requirement, weighted outcomes and effects">
  <img src="frontend/wiki/img/r04-links-map.png" width="49%"
       alt="Links screen diagram showing an effect edge between two assets">
</p>
<p>
  <img src="frontend/wiki/img/r05-values.png" width="49%"
       alt="Values screen listing typed game variables with usage counts">
  <img src="frontend/wiki/img/r07-export-preview.png" width="49%"
       alt="Export screen with scope, options and a clean preflight result">
</p>
<p>
  <img src="frontend/wiki/img/r15-floorplan-editor.png" width="49%"
       alt="Floorplan editor with a painted deck plan, walls, doorway and in-cell plants">
  <img src="frontend/wiki/img/m44-floorplan-portal-fields.png" width="49%"
       alt="Portal fields with a cross-plan link and shared colour">
</p>

## Features

- **Four kinds of subtab.** Image for the art pipeline, text for markdown docs and lore, blank for record tables whose fields you design, and floorplan for cell maps.
- **Floorplans with a shared object library.** Paint cells for rooms and terrain. Draw one object per border: walls, doorways, anything you invent. Layer up to four in-cell objects per cell: furniture, plants, markers. Portals are named markers on their own layer. They pair 1:1 within a plan or across plans, and a pair shares one colour. Spawn points are tagged markers too. Each one carries a trigger, a runtime envelope and a weighted pool whose entries can target a whole tab, a subtab or one asset. One entry at 100% is a fixed sprite. Several entries are a probability pool. An attached Event flow expresses its conditions and effects. The plan's spawn tags are available as game variables inside it. Object types are global. Each carries a tag, a colour and an optional link to any library asset. Types also carry movement data: a cell type can be non-passable, an edge type can block movement, block sight or be a door. A movement overlay shows the blocked cells, blocked edges, doors and spawns. Palettes are named saved selections you can borrow across plans. It comes with a JSON export and a shipped floorplan loader. The loader draws linked art by default, with colour and glyph fallbacks, and exposes the movement, spawn and pool data. No static layout is generated.
- **Types you define in the UI.** Blueprints (capability types in the API) carry a field schema with 14 field types. Schemas support nested groups (4 deep), dropdown vocabularies, image references and object references. New types need no code and no migration. They still enforce unique keys and relational links. Types and subtab templates can be shared as XML templates between projects.
- **Event trees wired to your assets.** The built-in Event capability is a flow of text, requirement, choice, outcome and effect rows, nested four layers deep. An effect names a game variable and a delta (`coins +50`). It can also point at a real object: a tab, a subtab or an asset (Characters / NPCs / npc1). Choices branch, outcomes roll by weight (shown as % chance).
- **Cross-object links.** Every object reference (Event targets and any custom object-reference field) is mapped across the library. The DB view `object_links` answers "what links to what" in one query. The API and MCP expose it as `list_links`. The **Links** screen draws the whole map as a filterable diagram with clickable nodes. Each asset row also shows clickable outbound and inbound links.
- **Machine-key names.** Typed names are stored lowercase with spaces folded to underscores. `Hero Idle` becomes `hero_idle` in the database, on disk and in exports. Filenames stay shell- and engine-friendly.
- **Shared styles fork instead of silently changing.** Editing a shared floorplan object type (colour, name, glyph) or capability type asks first. You can propagate to all users or split off a copy under a new unique key for this asset only.
- **Instance banner.** The top strip carries a centred label with the instance name, doubling as the game/project name. Settings → Instance replaces it with a free-form title, shared by every account. Clear the title to go back to the instance name.
- **A game-variable registry.** The Values tab lists every variable with its type (numeric, string, boolean), where it is used, a description and a note. The note shows as a dropdown tooltip. Renaming rewrites every event that references it, server-side. A payload using an unregistered name is rejected.
- **Structured JSON out, working code in.** Exports write `text/*.json` for event flows with name locators, not ids. They also write `animations.json` for approved strips and clips, and `floorplans/*.json`. Every export ships the four Godot loader scripts under `godot/`. `GamAnimations` builds `SpriteFrames` from the registry. `GamText` reads the records and resolves art locators. `GamEvents` walks event flows. `GamFloorplan` renders plans with default art. An optional [addon](godot-addon/) adds a `GamMap` node and a `GamRuntime` helper on top. The Manual documents their APIs. The Export screen always shows the output folder path and downloads the current package as one zip. Check `keep package` to save a zip snapshot of each run under `output/.packages/`.
- **Nothing is overwritten, and deletion is deliberate.** Every save pushes the asset's version trail. A replaced image keeps its old working copy and original as `-v1`, `-v2`. A new document keeps the previous one the same way. The row shows a version strip to cycle through, restore any one, or trash just that one. An optional retention policy (Settings, with a per-asset override) trims the trail by count and age rules or a per-asset storage cap. Uploaded originals are archived untouched. Exports stage, diff, then swap atomically. Deleting a subtab that holds assets asks you to type its name. That purge erases the held assets entirely.
- **Built to survive corruption.** `library/` holds plain images at human-readable paths. Every subtab folder keeps a `manifest.json` mirror of its complete DB state, rewritten after each change. If Postgres is lost, the app still browses the library and one job (`Settings → Rebuild from library`) reconstructs the catalog. The integrity verification option audits DB↔disk drift in both directions at any time.
- **Generation scripts.** A script capability runs headless Godot 4.7 or Python inside the container. It derives new images by reading existing library files. The run gets a resolved context: names plus absolute paths for its final, base image and named inputs. Nothing hardcodes the layout. The preview becomes the game art, or a new reference.
- **Live animation viewer.** The strip and every clip preview on a canvas. It follows your unsaved edits to grid, offsets, standby frame and loop. A `⊞ detect size` button measures the image against the grid to validate or fill the settings.
- **Completion reports with approval history.** Utilities → Completion reports counts assets done, files approved and capabilities approved by tab, subtab and type. Person grouping is optional. Every approval flip is logged with its timestamp and actor. A date range adds gained/lost/net rates, a per-day series and an as-of replay. Filters (tab, subtab, type, role, person, period) keep the table small. The `report.view` permission and per-tab access decide what an account sees.
- **Pixel editing in Piskel, Pixelorama, LibreSprite and Blockbench.** Edit any art asset in the hosted editors, all built into the image. Our forks live in `piskel/` (Apache-2.0), `pixelorama/` (MIT), `libresprite/` (GPL-2.0) and `blockbench/` (GPL-3.0). The stored document (`.piskel`, `.pxo`, `.kra`, `.aseprite`, `.bbmodel` and more) is the asset's content and reopens with every layer and frame intact. The server renders its flattened PNG for thumbnails and exports. The pencil asks which editor unless your account has a default (Settings → Image editor). `+ new` in the game art header always opens one, starting a blank file at the asset's target size when there is nothing yet. Saving uploads the document and resets approval, because the content changed. Publishing a spritesheet goes through the normal replacement path, so the previous content archives as `-v1`, `-v2`. Strip assets open frame by frame from their strip settings, and after a publish you can re-sync the strip to the sheet you just wrote. A document the chosen editor cannot read (a `.kra` in Piskel, a `.pxo` in Pixelorama) opens as a flattened PNG copy instead. Saving then replaces it with that editor's format.
- **Plugins for your desktop editors.** The release ships plugins for Krita, Blender, GIMP, Inkscape, FontForge and Tiled (Tiled's needs curl). Each one browses the GAM library from inside the app, opens an asset's document or its flattened PNG copy, saves back through the version trail, and offers rename and the advisory checkout. Install steps and downloads are in the Manual's Editor plugins pages.
- **Made for a team.** Run the stack on your LAN or reach it over a VPN. Enable the built-in Tailscale sidecar (a free Tailscale account is required) and collaborators open a link to join. Everyone edits the same live catalog in a browser under their own account. The screen refreshes itself when the library changes, and an advisory check-out shows who is editing an asset (cancellable with a confirmation). No sync tool, no per-machine copies, no zip handoffs.
- **Accounts with granular permissions.** Sign-in is multi-user. Each account holds a set of permission checkboxes. Create/edit and delete are separate per area (library, files, capabilities, values). Review/approve is its own key, as is each script runner, export, prune, rebuild, backup and user management. Access is also per tab (`view` / `edit`, or all tabs including future ones). New accounts start with no tab access. The seeded admin creates users and can never be locked out. One server-side policy table gates REST, MCP and the UI, so the three cannot drift.
- **Review tracking.** Approve game art and clips and tick rows done. Build greying rules from predicates and watch done/total counts per tab. Export takes only approved content. Approval changes need the review permission and record the approving username.
- **Global search.** One topbar box searches every table: tabs, subtabs, assets, capability types, templates, values, floorplan objects, palettes and portals. It covers names, labels, paths, descriptions and notes. `*` is a wildcard (`idon*.png`), and the pattern is anchored like a glob. The target selector scopes the search to one level. `+ filter` adds AND-ed constraints on any field the server publishes, capability payload JSON included, so no filter set is predetermined. Child levels (Files, Capabilities) return the owning asset, and a payload match names the capability type in the row path. `/` focuses the box, Esc closes it.
- **Redeemable codes in three tiers.** Utilities → Keys & codes manages key types, each owning a frozen gift catalog, secrets and an issuance ledger. The first two tiers are friction against cheating, not security. Symmetric key types mint short typed codes whose shared secret ships in the game. Anyone who reads the files can mint codes, so that stops accidents and casual sharing. Toy-ECC key types mint short pasted codes and ship only a public point. Reading the game does not hand out the minting key, but the deliberately small curve can be broken in minutes by a determined person. RSA key types sign JSON license files with a private key that never leaves GAM. That is the only tier that holds against a motivated forger. Paste multiple secrets for rotation, and generate codes with a custom expiry window. Import existing codes from plain lines or CSV (lightspeed's ledger columns are accepted). Export `codes/*.json` plus a Godot verifier with a ready-made redeem UI (code field and license file upload).
- **Agent access.** A built-in MCP server at `/mcp` exposes tools over the same validated code path. A stdio bridge serves process-only clients, and [`skill/`](skill/) holds a loadable skill. Utilities → Agent / MCP creates dedicated agent accounts, sets the MCP mode (off, read-only or full) and hands out the prompts and client configs. Everything it shows comes from `/mcp.json`, the one public connection document, and the skill is served at `/skill/`. Agents get their own accounts, so a browsing agent can hold fewer permissions. Open editor pages join the relay at `/ws/editor`, so an agent can read and edit art in Piskel, Pixelorama and LibreSprite through the same tools.
- **Headless editing for agents.** The stack ships an editor worker: a separate Chromium service the relay drives when nobody has the asset open. `editor_edit` with `mode: headless`, or `open_in_editor` with no page connected, uses it. One page stays warm and up to four run by default, with idle extras reaped. It stays idle until you set `GAM_EDITOR_WORKER_TOKEN` and `GAM_EDITOR_WORKER_USER`, and it needs no Docker socket.
- **Zero-build, self-describing UI.** Vanilla JS frontend with no build step, dark/light/custom theme colors, per-instance mDNS discovery, and a built-in Manual.

## Quick start

Requirements: Docker with the compose plugin.

```bash
git clone https://github.com/wBrhy2/game-asset-manager.git gam && cd gam
docker compose up -d        # pulls the CI-built image, never builds
open http://localhost:8420  # fixed host port 8420
```

No host setup comes first. A one-shot `init-permissions` service creates the data folders and hands them to your user (`APP_UID` / `APP_GID`, default 1000), then the app runs as that user. On an existing library it also repairs root-owned files from older builds. Set `REPAIR_OWNERSHIP=0` to skip that walk.

Sign in with `gam` / `gam`, then set a real username and password on Utilities → Users. The app keeps a warning banner up until you do. `GAM_USER` / `GAM_PASSWORD` seed only this first account, and only on an empty database. The UI manages every other account. New people (Utilities → Users → + user) start with no tab access. Give them the tabs and permission boxes they need. Update with `docker compose up -d` (the services pull the newest CI build on every start), or pin a build by changing the compose file to never update.

Release clones contain app and frontend source, migrations, runner files, remote payloads (Tailscale sidecar and the init-permissions script), shipped Manual and images, `skill/`, `godot-addon/`, `krita-addon/`, `Dockerfile`, `docker-compose.yml`, requirements, README, LICENSE and packaging config. Repo-root `screenshots/`, tests, planning, agent instructions, development scripts, `compose.dev.yml` and runtime data are not cloned. README images reuse `frontend/wiki/img`.

Teammates find the instance on their own. The stack advertises `GAM-<stack>._http._tcp` and `gam-<stack>.local:<port>` over mDNS, named after the compose project. Settings → Network shows what was declared.

## On disk

```
library/  every uploaded/referenced image, under <tab>/<subtab>/...
output/   exports (staged, diffed, atomically swapped)
data/     postgres data + runtime files
```

`library/` needs no database to be read, and holds no ids in its names. See
[storage](frontend/wiki/storage.md).

## Keep it on the LAN
No API permission limits what a runner can do. That is why each engine sits behind its own permission key. Grant `run.godot` / `run.python` only to yourself and fully trusted collaborators. Keep helpers and agents on the read-only or writer presets. Never port-forward 8420. Use a VPN for remote access.

Collaborators outside the LAN: GAM ships with Tailscale ready to go. You need your own account, but the configuration is automated. The tunnel remains inert until you have changed the admin password and enabled the feature.
Guide: [running & ops](frontend/wiki/ops.md#remote-access-the-tailscale-sidecar).

## Documentation

The app carries its own Manual (topbar → Manual), and the same files are in
[`frontend/wiki/`](frontend/wiki/):
[overview](frontend/wiki/overview.md),
[concepts](frontend/wiki/concepts.md),
[storage](frontend/wiki/storage.md),
[database schema](frontend/wiki/db-schema.md),
[JSON structures](frontend/wiki/json-outputs.md),
[API](frontend/wiki/api.md),
[script runners](frontend/wiki/scripts.md),
[MCP](frontend/wiki/mcp.md),
[running & ops](frontend/wiki/ops.md) (env vars, tests, CI, backups).

The step-by-step workflow walkthrough is the Overview page.

## License

GAM is Source-available under [LICENSE](LICENSE) (Beacon Dark Source-Available License 1.0). You can use it, modify it, host it, and give copies away for free, at no charge and with no account required. Games and content you make with it are yours to sell, with no binding conditions unless you plan on selling it or putting it behind a paywall (in which case, contact me).

The tool as I distribute it is pay what you can, and source-available, with no subscription. I suggest a contribution of $50 per seat per server instance after you have tested it, or at least after you manage to release your project. If that's unrealistic for you, I get it, I've been there, just contribute what you can. Charging for GAM itself, or for access to it, including a hosted service, needs a commercial license from [wBrhy2](https://github.com/wBrhy2) or team@beacondark.com.

Bundled third-party code keeps its own license: the Piskel editor fork in `piskel/` is Apache-2.0, the Pixelorama fork in `pixelorama/` is MIT, and the Godot runtime shipped in the image is MIT. 

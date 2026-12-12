# GAM - Game Asset Manager

A self-hosted asset manager for game projects. Content lives as **tabs →
subtabs → assets**. An asset can be art, text, a record table, or a cell
map.

Text subtabs have a click-through event builder with four nested layers. Events can point at other assets and carry weighted or conditional flows.

Each image asset holds files (final art plus unlimited references) and typed capabilities (animations, text bodies, event records, generation scripts, your own types). Capabilities reveal further editors. An animation capability, for example, configures and previews sprite animations.

One button exports to a folder your engine reads directly. The export includes resized art, JSON registries, event files and engine scripts for event integration. Engine support is limited for now.

The stack is one `docker compose` file: a FastAPI app, Postgres 16, a LAN announcer and an optional Tailscale tunnel for collaboration.

The tool is free and source-available, with no subscription. I ask a courtesy contribution of $50 per revenue-generating project after you have tested it.

https://ko-fi.com/beacondark

## Screenshots

<p>
  <img src="frontend/wiki/img/r01-library-overview.png" width="49%"
       alt="Ships tab with the hero asset expanded showing final art, version strip and capabilities">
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
- **Floorplans with a shared object library.** Paint cells for rooms and terrain. Draw one object per border: walls, doorways, anything you invent. Layer up to four in-cell objects per cell: furniture, plants, markers. Portals are named markers on their own layer. They pair 1:1 within a plan or across plans, and a pair shares one colour. Object types are global. Each carries a tag, a colour and an optional link to any library asset. Palettes are named saved selections you can borrow across plans. The JSON export and one generic GDScript importer are always emitted. No static layout is generated.
- **Types you define in the UI.** Capability types carry a field schema with 14 field types. Schemas support nested groups (4 deep), dropdown vocabularies, image references and object references. New types need no code and no migration. They still enforce unique keys and relational links. Types and subtab templates can be shared as XML templates between projects.
- **Event trees wired to your assets.** The built-in Event capability is a flow of text, requirement, choice, outcome and effect rows, nested four layers deep. An effect names a game variable and a delta (`coins +50`). It can also point at a real object: a tab, a subtab or an asset (Characters / NPCs / npc1). Choices branch, outcomes roll by weight (shown as % chance).
- **Cross-object links.** Every object reference (Event targets and any custom object-reference field) is mapped across the library. The DB view `object_links` answers "what links to what" in one query. The API and MCP expose it as `list_links`. The **Links** screen draws the whole map as a filterable diagram with clickable nodes. Each asset row also shows clickable outbound and inbound links.
- **Machine-key names.** Typed names are stored lowercase with spaces folded to underscores. `Hero Idle` becomes `hero_idle` in the database, on disk and in exports. Filenames stay shell- and engine-friendly.
- **Shared styles fork instead of silently changing.** Editing a shared floorplan object type (colour, name, glyph) or capability type asks first. You can propagate to all users or split off a copy under a new unique key for this asset only.
- **Instance banner.** The top strip carries a centred label with the instance name, doubling as the game/project name. Settings → Instance replaces it with a free-form title, shared by every account. Clear the title to go back to the instance name.
- **A game-variable registry.** The Values tab lists every variable with its type (numeric, string, boolean), where it is used, a description and a note. The note shows as a dropdown tooltip. Renaming rewrites every event that references it, server-side. A payload using an unregistered name is rejected.
- **Structured JSON out, working code in.** Exports write `text/*.json` for event flows with name locators, not ids. They also write `animations.json` for approved strips and clips, and `floorplans/*.json` plus the generic floorplan importer. The Manual ships copy-paste GDScript files that load them in Godot and apply the event actions.
- **Nothing is overwritten, and deletion is deliberate.** Replacing a final keeps the old working copy and original on disk as `-v1`, `-v2`, with no cap. The row shows a version strip to cycle through and restore any one. Uploaded originals are archived untouched. Exports stage, diff, then swap atomically. Deleting a subtab that holds assets asks you to type its name. That purge erases the held assets entirely.
- **Built to survive corruption.** `library/` holds plain images at human-readable paths. Every subtab folder keeps a `manifest.json` mirror of its complete DB state, rewritten after each change. If Postgres is lost, the app still browses the library and one job (`Settings → Rebuild from library`) reconstructs the catalog. The integrity verification option audits DB↔disk drift in both directions at any time.
- **Generation scripts.** A script capability runs headless Godot 4.7 or Python inside the container. It derives new images by reading existing library files. The run gets a resolved context: names plus absolute paths for its final, base image and named inputs. Nothing hardcodes the layout. The preview becomes the final, or a new reference.
- **Live animation viewer.** The strip and every clip preview on a canvas. It follows your unsaved edits to grid, offsets, standby frame and loop. A `⊞ detect size` button measures the image against the grid to validate or jump-start the settings.
- **Completion report with approval history.** Utilities → Completion counts assets done, files approved and capabilities approved by tab, subtab and type. Person grouping is optional. Every approval flip is logged with its timestamp and actor. A date range adds gained/lost/net rates, a per-day series and an as-of replay. Filters (tab, subtab, type, role, person, period) keep the table small. The `report.view` permission and per-tab access decide what an account sees.
- **Pixel editing in Piskel.** Edit any art asset in a Piskel editor built into the image. Our fork of the Apache-2.0 editor lives in `piskel/`. The editable `.piskel` source is saved per asset and reopens with every layer and frame intact. The save menu offers Save as .piskel (the source), Save spritesheet as .png (the whole sheet) and Save frame as .png (the frame in view). Each final save goes through the normal replacement path, so the previous final and its source both archive as `-v1`, `-v2`. The spritesheet layout is shared with the export panel. Strip assets open frame by frame from their strip settings. After a final save you can re-sync the strip to the sheet you just wrote.
- **Made for a team.** Run the stack on your LAN or reach it over a VPN. Enable the built-in Tailscale sidecar (a free Tailscale account is required) and collaborators open a link to join. Everyone edits the same live catalog in a browser under their own account. No sync tool, no per-machine copies, no zip handoffs.
- **Accounts with granular permissions.** Sign-in is multi-user. Each account holds a set of permission checkboxes. Create/edit and delete are separate per area (library, files, capabilities, values). Review/approve is its own key, as is each script runner, export, prune, rebuild, backup and user management. Access is also per tab (`view` / `edit`, or all tabs including future ones). New accounts start with no tab access. The seeded admin creates users and can never be locked out. One server-side policy table gates REST, MCP and the UI, so the three cannot drift.
- **Review tracking.** Approve finals and clips and tick rows done. Build greying rules from predicates and watch done/total counts per tab. Export takes only approved content. Approval changes need the review permission and record the approving username.
- **Agent access.** A built-in MCP server at `/mcp` exposes 50 tools over the same validated code path. A stdio bridge serves process-only clients, and [`skill/`](skill/) holds a loadable skill. Agents get their own accounts, so a browsing agent can hold fewer permissions.
- **Zero-build, self-describing UI.** Vanilla JS frontend with no build step, dark/light/custom theme colors, per-instance mDNS discovery, and a built-in Manual.

## Quick start

Requirements: Docker with the compose plugin.

```bash
git clone https://github.com/wBrhy2/game-asset-manager.git gam && cd gam
docker compose up -d        # pulls the CI-built image, never builds
open http://localhost:8420  # fixed host port 8420
```

No host setup comes first. A one-shot `init-permissions` service creates the data folders and hands them to your user (`APP_UID` / `APP_GID`, default 1000), then the app runs as that user. On an existing library it also repairs root-owned files from older builds. Set `REPAIR_OWNERSHIP=0` to skip that walk.

Sign in with `gam` / `gam`, then set a real username and password on Settings → Users. The app keeps a warning banner up until you do. `GAM_USER` / `GAM_PASSWORD` seed only this first account, and only on an empty database. The UI manages every other account. New people (Settings → Users → + user) start with no tab access. Give them the tabs and permission boxes they need. Update with `docker compose up -d` (the services pull the newest CI build on every start), or pin a build by changing the compose file to never update.

Release clones contain app and frontend source, migrations, runner files, remote payloads (Tailscale sidecar and the init-permissions script), shipped Manual and images, `skill/`, `Dockerfile`, `docker-compose.yml`, requirements, README, LICENSE and packaging config. Repo-root `screenshots/`, tests, planning, agent instructions, development scripts, `compose.dev.yml` and runtime data are not cloned. README images reuse `frontend/wiki/img`.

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

Source-available under [LICENSE](LICENSE) (Beacon Dark Source-Available License 1.0). Use it, modify it, host it, and give copies away for free, at no charge and with no account required. Games and content you make with it are yours to sell, with no binding conditions. I ask a courtesy contribution of $50 per project/instance after you have tested the tool. Charging for GAM itself, or for access to it, including a hosted service, needs a commercial license from [wBrhy2](https://github.com/wBrhy2) or team@beacondark.com.

Bundled third-party code keeps its own license: the Piskel editor fork in `piskel/` is Apache-2.0, and the Godot runtime shipped in the image is MIT. 

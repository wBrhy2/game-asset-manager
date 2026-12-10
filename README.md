# GAM - Game Asset Manager

A self-hosted asset manager for game projects. Content lives as **tabs →
subtabs → assets**. An asset can be art, text, a record table, or a cell
map.

Text type assets have a click-through event builder that allows for 4 layer customisation flow-though, with object-oriented events, asset-links, and probabilistic as well as conditional deterministic flows.

Each art-type asset holds files (final art plus unlimited references) and typed capabilities (animations, text bodies, event records, generation scripts, your own types). Capabilities, such as animations, reveal further boxes where you can configure and preview sprite animations.

GAM then allows a one button export to a folder your engine reads directly. The export includes resized art plus JSON registries, event files, as well as game-engine scripts for event integration (for a limited range of game engines, more to come).

It is all packaged as a single `docker compose` stack and includes a FastAPI app,Postgres 16 database, a LAN announcer, and a Tailscale tunnel for secure collaboration. 

The tool is free, source-available, and with no subscription. I simply ask a courtesy contribution of 50$ per revenue generating project once you have had the chance to thoroughly test the tool.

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
- **Floorplans with a shared object library.** Paint cells (rooms, terrain), draw one object per border (walls, doorways, anything you invent), and layer up to four in-cell objects per cell (furniture, plants, markers). Portals are named markers on their own layer that pair 1:1 within a plan or across plans, with a shared pair colour. Object types are global and carry a tag, a colour, and an optional link to any asset in the library. Palettes are named saved selections you can borrow across plans. The JSON export plus one generic GDScript importer is always emitted, never a static generated layout.
- **Types you define in the UI.** Capability types carry a field schema with 14 field types, nested groups (4 deep), dropdown vocabularies, image references, and object references. New types need no code and no migration, while still enforcing unique keys and relational links. Types and subtab templates can be shared as XML templates between projects.
- **Event trees wired to your assets.** The built-in Event capability is a flow of text, requirement, choice, outcome, and effect rows, nested four layers deep. An effect names a game variable and a delta (`coins +50`), and can point at a real object: a tab, a subtab, or an asset (Characters / NPCs / npc1). Choices branch, outcomes roll by weight (shown as % chance).
- **Cross-object links.** Every object reference (Event targets and any custom object-reference field) is mapped across the library. The DB view `object_links` answers "what links to what" in one query, the API/MCP expose it as `list_links`, and the **Links** screen draws the whole map as a filterable diagram with clickable nodes. Each asset row also shows clickable outbound and inbound links.
- **Machine-key names.** Typed tab, subtab and asset names are stored lowercase with spaces folded to underscores (`Hero Idle` becomes `hero_idle` in the database, on disk and in exports), so filenames stay shell- and engine-friendly.
- **Shared styles fork instead of silently changing.** Editing a floorplan object type (colour, name, glyph) or a capability type that other assets use asks first: propagate to all, or split off a copy under a new unique key for this asset only.
- **Instance banner.** The top strip carries a centred label with the instance name, doubling as the game/project name. Settings → Instance replaces it with a free-form title (clear it to go back to the instance name), shared by every account.
- **A game-variable registry.** The Values tab lists every variable with its type (numeric, string, boolean), where it is used, a description, and a note that shows as a dropdown tooltip. Renaming one rewrites every event that references it, server-side. A payload using an unregistered name is rejected.
- **Structured JSON out, working code in.** Exports write `text/*.json` for the event flows (with name locators, not ids), `animations.json` for approved strips and clips, and `floorplans/*.json` plus the generic floorplan importer. The Manual ships copy-paste GDScript files that load them in Godot and apply the event actions.
- **Nothing is overwritten, but deletion possible.** Replacing a final keeps the old working copy and original on disk as `-v1`, `-v2`, with no cap, and the row shows a version strip to cycle through and restore any one. Uploaded originals are archived untouched. Exports stage, diff, then swap atomically. Deleting a subtab that holds assets asks you to type its name because its held assets does actually erase them entirely.
- **Corruption hardened structure.** `library/` holds plain images at human-readable paths, and every subtab folder keeps a `manifest.json` mirror of its complete DB state, rewritten after each change. If Postgres is lost, the app still browses the library and one job (`Settings → Rebuild from library`) reconstructs the catalog. While the integrity verification option audits DB↔disk drift in both directions at any time.
- **Generation scripts.** A script capability runs headless Godot 4.7 or Python inside the container and derives new images by reading existing library files. The run gets a resolved context (names plus absolute paths for its final, base image, and named inputs), so nothing hardcodes the layout. The preview becomes the final, or a new reference.
- **Live animation viewer.** The strip and every clip preview on a canvas that follows your unsaved edits to grid, offsets, standby frame, and loop.
  `⊞ detect size` measures the image against the grid to help validate or jump-start the settings.
- **Made for a team.** Run the stack on your LAN, reach it over a VPN, or enable the built-in Tailscale sidecar (requires a free Tailscale account) and collaborators open a link to join. Everyone edits the same live catalog in a browser under their own account. No sync tool, no per-machine copies, no zip handoffs.
- **Accounts with granular permissions.** Sign-in is multi-user, and each account is a set of permission checkboxes: create/edit and delete separate per area (library, files, capabilities, values), review/approve, each script runner behind its own key, and export, prune, rebuild, backup, and user management on keys of their own. Access is also per tab (`view` / `edit`, or all tabs including future ones). New accounts start with no tab access. The seeded admin creates users and can never be locked out. One server-side policy table gates REST, MCP, and the UI, so the three cannot drift.
- **Review tracking.** Approve finals and clips, tick rows done, build greying rules from predicates, watch done/total counts per tab, and let export take only approved content. Approval changes need the review permission and record the approving username.
- **Agent access.** A built-in MCP server at `/mcp` exposes 50 tools over the same validated code path, with a stdio bridge for process-only clients and a loadable skill in [`skill/`](skill/). Agents get their own accounts, so a browsing agent can hold fewer permissions if so desired.
- **Zero-build, self-describing UI.** Vanilla JS frontend with no build step, dark/light/custom theme colors, per-instance mDNS discovery, and a built-in Manual.

## Quick start

Requirements: Docker with the compose plugin.

```bash
git clone https://github.com/wBrhy2/game-asset-manager.git gam && cd gam
docker compose up -d        # pulls the CI-built image, never builds
open http://localhost:8420  # fixed host port 8420
```

Sign in with `gam` / `gam`, then set a real username and password on Settings → Users. The app keeps a warning banner up until you do. `GAM_USER` / `GAM_PASSWORD` seed only this first account, and only on an empty database. The UI manages every other account. New people (Settings → Users → + user) start with no tab access; give them the tabs and permission boxes they need. Update with `docker compose pull && docker compose up -d`, or pin a build by changing the compose file to never update.

Release clones contain app and frontend source, migrations, runner files, remote sidecar payload, shipped Manual and images, `skill/`, `Dockerfile`, `docker-compose.yml`, requirements, README, LICENSE, and packaging config. Repo-root `screenshots/`, tests, planning, agent instructions, development scripts, `compose.dev.yml`, and runtime data are not cloned. README images reuse `frontend/wiki/img`.

Teammates find the instance on their own: the stack advertises `GAM-<stack>._http._tcp` and `gam-<stack>.local:<port>` over mDNS, named after the compose project. Settings → Network shows what was declared.

## On disk

```
library/  every uploaded/referenced image, under <tab>/<subtab>/...
output/   exports (staged, diffed, atomically swapped)
data/     postgres data + runtime files
```

`library/` needs no database to be read, and holds no ids in its names. See
[storage](frontend/wiki/storage.md).

## Keep it on the LAN
No API permission limits what a runner can do. That is why each engine sits behind its own permission key. Grant `run.godot` / `run.python` only to yourself
and fully trusted collaborators, and keep helpers and agents on the read-only or writer presets. Never port-forward 8420, and use a VPN for remote access.

Collaborators outside the LAN: GAM ships with Tailscale ready to go. You need your own account, but the configuration is automated. The tunnel remains inert until you have changed the admin password and enabled the feature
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

Source-available under [LICENSE](LICENSE) (Beacon Dark Source-Available License 1.0). Use it, modify it, host it, and give copies away for free, at no charge and with no account required. Games and content you make with it are yours to sell, with no binding conditions. I simply ask a courtesy contribution of 50$ per project/instance once you have had the chance to thoroughly test the tool. If you want to create a hosted service or otherwise distribute GAM in a manner where you will be charging for GAM itself, or for access to it, needs a commercial license from [wBrhy2](https://github.com/wBrhy2) or team@beacondark.com 

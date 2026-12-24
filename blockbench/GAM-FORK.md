# GAM fork of Blockbench

Upstream: https://github.com/JannisX11/blockbench
Version: v5.2.4 (GPL-3.0-or-later, LICENSE.MD kept)
Purpose: the hosted 3D editor inside GAM (PLAN §77).

## Local changes

1. `js/boot_loader.js` - after the regular plugins load, the GAM bridge
   plugin `plugins/gam.js` is fetched and evaluated (`loadGAMPlugin`), so the
   hosted build always carries it. It talks to the GAM wrapper page through
   `window.parent.GAM_HOST` (same-origin iframe) and never does HTTP itself.
2. `plugins/gam.js` - new. Registers the `gam` plugin with three File menu
   actions: open asset, save document (`.bbmodel`), publish preview as game
   art (rendered PNG + the `.bbmodel` in one upload).
3. `plugins/gam.js` also carries the editor MCP dispatcher
   (docs/plans/editor-mcp-plan.md). `executeOp(op, args)` answers the ops
   status, add_cube, remove_cube, select, undo, redo and export_png. Model
   changes run inside Blockbench's undo system. The GAM wrapper page
   (frontend/js/blockbench-edit.js) relays ops over `/ws/editor` and reaches
   the dispatcher through `GAM_HOST`.

The web build is upstream's own: `npm ci && npm run build-web` produces
`dist/bundle.js`; GAM's Dockerfile builds it and copies the static tree into
`frontend/blockbench/`.

Everything else is untouched upstream code.

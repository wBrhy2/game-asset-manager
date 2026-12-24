# GAM fork of Piskel

This folder is the Piskel pixel-art editor, forked so GAM can host it and
route its saves into the library. Upstream: https://github.com/piskelapp/piskel

- Upstream commit: `13da6650ee5d20d6230a00b274a76476583cdfd5` (master, cloned 2026-12-11)
- License: Apache-2.0, see `LICENSE`. This fork keeps the upstream license and
  notices. Modified files are listed below as required by section 4(b).

## Local changes

| File | Change |
|---|---|
| `src/js/gam-bridge.ts` | NEW. The only GAM integration point: `window.GAM` with `loadModel`, `serialize`, `getSize`, the relay surface (`ops`, `executeOp`), a `download` hook the host assigns, and the `lastExport` layout slot. Also `saveToGam(piskel)` for the save paths below. |
| `src/js/gam-editor-ops.ts` | NEW. The editor MCP relay ops: `status`, `set_pixels`, `fill_rect`, `fill_region`, `add_frame`, `remove_frame`, `add_layer`, `remove_layer`, `select`, `set_palette`, `undo`, `redo`, `export_png`, `save`. Pixel edits record one replayable history state. |
| `src/js/main.ts` | Imports the bridge. |
| `src/js/utils/FileUtils.ts` | `downloadAsFile` first asks the host's `download` hook. Returning true suppresses the browser download. |
| `src/templates/settings/save.html` | The file-download section is titled SAVE TO GAM SERVER and gains a Save spritesheet as .png button next to Save as .piskel and Save frame as .png. The three actions sit in one `save-gam-actions` row. |
| `src/css/settings-save.css` | `.save-gam-actions`: the GAM save buttons share one wrapping flex row with a gap, so they never overlap along the x axis. |
| `src/templates/settings.html` | Save tool tooltip reworded for GAM. |
| `src/js/service/storage/StorageService.ts` | Ctrl-S saves go to the host's source save when hosted. |
| `src/js/controller/settings/SaveController.ts` | The save dialog's submit and the Save spritesheet as .png button go to the host. |
| `CLAUDE.md`, `AGENTS.md` | Removed. Upstream agent instructions do not apply to this fork. |

Nothing else reads or writes `window.GAM`.

## Building

The GAM Dockerfile builds this folder in a `node:22-slim` stage and copies
`dest/prod` into the app image's `frontend/piskel/`. To build by hand:

```bash
cd piskel
npm ci
npm run build   # output in dest/prod
```

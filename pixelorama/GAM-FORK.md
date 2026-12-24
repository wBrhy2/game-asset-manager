# GAM fork of Pixelorama

This folder is the Pixelorama pixel-art editor, forked so GAM can host it as a
web build and route its project saves into the library. Upstream:
https://github.com/Orama-Interactive/Pixelorama

- Upstream tag: `v1.2.4`
- Upstream commit: `f3cb9ab2065042ba6b31beee4204221ff9006d50` (cloned 2026-12-19)
- License: MIT, see `LICENSE`. This fork keeps the upstream license and
  notices.

## Local changes

| File | Change |
|---|---|
| `src/Autoload/GamBridge.gd` | NEW. The only GAM integration point: defines `window.GAM` for the host page (`loadProject`, `loadSpritesheet`, `saveSource`, `publishFinal`, `executeOp`), receives host messages through a `JavaScriptBridge` callback, posts project saves/finals back with `postMessage`, and adds the GAM menu (Save source to GAM, Publish to GAM as final). `executeOp` runs the editor MCP relay ops, see below. |
| `src/Autoload/OpenSave.gd` | The web project-save branch hands the `.pxo` bytes to GamBridge instead of `JavaScriptBridge.download_buffer` when hosted. The autosave toast is suppressed while GamBridge reuses the autosave serialization for a GAM save. |
| `project.godot` | Registers `GamBridge` as an autoload (last, so `Global`/`OpenSave` exist when it starts). |
| `export_presets.cfg` | The Web preset disables the PWA/service worker so a GAM update is never served from cache. |
| `gam_web_patch.sh` | NEW. Post-export patch the Dockerfile runs on `build/web/index.html`: Godot's web shell refuses to start outside a "secure context", but GAM is normally served over plain HTTP on the LAN. It drops only the Secure Context entry from `Engine.getMissingFeatures()` (WebGL2/WebAssembly checks stay) and forces the Dummy audio driver there, because the AudioWorklet does not exist outside a secure context. Over HTTPS or localhost nothing changes. |

Nothing else reads or writes `window.GAM`.

## Editor ops

`GamBridge.execute_op(op, args)` is the editor side of the GAM agent relay
(`docs/plans/editor-mcp-plan.md`). The wrapper page calls
`window.GAM.executeOp(op, args)` and gets `{ok, result}` or `{ok, error}`
back. `window.GAM.ops_json` lists the ops this build answers, and the page
advertises that list when it joins the relay.

| Op | Args | Result |
|---|---|---|
| `status` | - | project name, size, frame/layer counts and current indices |
| `set_pixels` | `pixels: [{x, y, color}]` | `{applied}` |
| `fill_rect` | `x, y, w, h, color` | `{applied}` |
| `add_frame` | `index?` | status |
| `remove_frame` | `index?` | status |
| `add_layer` | `index?, name?` | status |
| `remove_layer` | `index?` | status |
| `select` | `frame?, layer?` | status |
| `export_png` | - | `{mime, png (base64), width, height, frames}` |

Colors are CSS hex strings (`#rgb`, `#rrggbb`, `#rrggbbaa`). Missing or
`transparent` means transparent. Pixel coordinates are canvas coordinates.
Frame and layer indices default to the current one, and frames default to
after the current one.

Every op that changes the document goes through the project's own
`UndoRedo` action, the same recipe the timeline buttons and drawing tools
use, so the editor's undo and redo treat agent edits like user edits.
`export_png` renders the animation as one horizontal framesheet, the layout
`publishFinal` sends to GAM.

## Building

The GAM Dockerfile exports this folder to the web in a `debian:bookworm-slim`
stage with Godot 4.7.1 and its export templates, then copies `build/web` into
the app image's `frontend/pixelorama/`. To build by hand (Godot 4.7.1 with the
web export templates installed):

```bash
cd pixelorama
godot --headless --import
godot --headless --export-release "Web" build/web/index.html
./gam_web_patch.sh build/web/index.html
```

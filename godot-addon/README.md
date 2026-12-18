# GAM Godot addon

Optional convenience for [GAM](https://github.com/wBrhy2/game-asset-manager)
exports. The four loader scripts the export ships under `godot/` stay the
baseline. This addon adds a node and a small helper on top of them, and
ships no loader copies.

## Install

1. Copy a GAM export into your project, for example `res://gam/`. It
   writes `godot/gam_*.gd`, `assets/`, `animations.json` and `text/`.
2. Copy `addons/gam/` from this folder into your project's `addons/`.
3. Enable **GAM** in Project > Project Settings > Plugins.

## Use

- Add a **GamMap** node (Node2D) to a scene. Set `plan_path` (relative to
  `root_path`, or an absolute `res://` path), `root_path` and `cell_size`.
  `factories` maps type names to `PackedScene`s. The plan is drawn as
  transient children, never saved into the `.tscn`. `preview_in_editor`
  also draws it in the 2D editor.
- From code, `GamRuntime.configure(root)` points every loader at one
  export folder. `GamRuntime.plan`, `.record`, `.frames` and `.segments`
  forward to the shipped loaders.

No editor import plugin exists on purpose: GAM data is read at runtime,
never baked into scenes or resources.

The full API and export formats live in the GAM Manual (`json-outputs.md`).

## License

Same as GAM: the Beacon Dark Source-Available License 1.0. See the
repository `LICENSE`.

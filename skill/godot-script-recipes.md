# Godot / Python script recipes for GAM

Contract (both runners, executed by the job worker in the container):

```
argv: --out <abs path png>   # REQUIRED output file to write
      --lib <abs library root>
      --base <abs file>      # present when the capability payload set base_file
env:  GAM_CTX=<abs path json>  # context file, see below (PLAN §22)
```

The **context file** is the reliable way to know where everything lives:
read `GAM_CTX`, `JSON.parse_string` it, and you get absolute,
rename-safe paths for the whole operation - you never hardcode the hidden
library layout:

```json
{"tab": "Icons", "subtab": "Items", "asset": "sword",
 "lib": "/srv/gam/library",
 "out":   ".../previews/sword-ab12cd34-script.png",
 "final": ".../finals/sword.png",          // null if none yet
 "base":  ".../Chars/Portraits/finals/hero.png",  // null if unset
 "inputs": {"glow": ".../frame_gold.png"}, // named inputs group
 "value_id": "..."}
```

`base` and each `inputs` entry are resolved from the file rows AT RUN
TIME, so the reference keeps working after any rename.

The render registers as the asset's `preview` file; two explicit
promotion steps:

- **adopt** (`POST /api/files/{id}/adopt`) - preview becomes the final;
  the pair it replaces is version-archived in place as
  `<name>-vN.*` (PLAN §31, nothing is overwritten).
- **add as image** (`POST /api/files/{id}/add_image`) - preview is copied
  into the asset's image list as a new `reference`; the final stays
  untouched, and repeat adds accumulate numbered slots. Use this when the
  script derives a variant, not a replacement.

Timeout comes from the payload (`timeout`, 5..600 s, default 120). A
script that exits non-zero or writes nothing/zero-bytes fails the job
alone - other jobs and the library are untouched.

**House style: derive from existing art.** Bind a `base_file` (the script
payload's `base_file`, an Event segment `image`, or any custom `file_ref`
field). The UI picker searches the WHOLE library (not just the current
asset): `GET /api/files?q=<name>` returns rows labelled `tab / subtab /
asset · role · file` with a `file_id`; `GET /api/files/{id}` re-reads one.
The payload stores `{"file_id": uuid}` and the runner hands you the path
via `--base` / `ctx["base"]`. White-box drawing is a last resort; it never
matches your sheet.

## 1. Tint existing art (GDScript)

```gdscript
extends SceneTree   # headless entry: godot --headless --script res://...

func _init() -> void:
	var args := OS.get_cmdline_user_args()
	var out := _arg(args, "--out")
	var base := _arg(args, "--base")
	var img := Image.load_from_file(base)
	for y in img.get_height():
		for x in img.get_width():
			var c := img.get_pixel(x, y)
			if c.a > 0.01:
				img.set_pixel(x, y, Color(c.r * 1.0, c.g * 0.55, c.b * 0.3, c.a))
	img.save_png(out)
	quit()

func _arg(args: PackedStringArray, flag: String) -> String:
	var i := args.find(flag)
	return args[i + 1] if i >= 0 and i + 1 < args.size() else ""
```

Set the capability's `base_file` to the source asset's final, run, adopt.

## 2. Two-frame idle from one pose (GDScript, sway via offset sampling)

```gdscript
extends SceneTree

func _init() -> void:
	var args := OS.get_cmdline_user_args()
	var out := _arg(args, "--out")
	var base := Image.load_from_file(_arg(args, "--base"))
	var w := base.get_width()
	var h := base.get_height()
	var strip := Image.create(w * 2, h, false, base.get_format())
	strip.blit_rect(base, Rect2i(0, 0, w, h), Vector2i(0, 0))
	var f2 := base.duplicate()
	f2.flip_x()                       # cheap variation, or shift rows
	strip.blit_rect(f2, Rect2i(0, 0, w, h), Vector2i(w, 0))
	strip.save_png(out)
	quit()

func _arg(args: PackedStringArray, flag: String) -> String:
	var i := args.find(flag)
	return args[i + 1] if i >= 0 and i + 1 < args.size() else ""
```

Then add a `sprite_strip` capability (frames 2, frame size = source w×h)
and an `animation_clip` covering both columns.

## 3. Additive glow overlay (Python + Pillow)

The `python` runner executes with the container's interpreter (Pillow
installed; `requirements.txt` is what's available - no network at run).

```python
import argparse
from PIL import Image, ImageFilter, ImageChops

p = argparse.ArgumentParser()
p.add_argument("--out", required=True)
p.add_argument("--lib", default="")
p.add_argument("--base", default="")
a = p.parse_args()

src = Image.open(a.base).convert("RGBA")
glow = src.filter(ImageFilter.GaussianBlur(2))
glow = ImageChops.screen(glow, glow)          # intensify
glow.putalpha(src.split()[3].point(lambda v: min(255, v * 3) // 3))
out = Image.alpha_composite(src, glow)
out.save(a.out, "PNG")
```

## Operational notes

- One preview per script VALUE: two scripts on one asset (e.g. godot +
  python) render side by side; adopt or add-as-image the one you want.
- Prefer `GAM_CTX` over parsing argv for anything beyond `--out`: it
  already has `final`, `base`, and the `inputs` map resolved for you.
- `base_file` / Event `image` / custom `file_ref` are library-wide since
  §22: point a script at any asset's art by id, no same-asset limit.
- Batch: `POST /api/jobs/render {tab_ids|subtab_ids|asset_ids}` queues
  every runner-script instance in scope.
- A poison script (crash, `exit(1)`, garbage output) fails its job and its
  log stays on the job row (`GET /api/jobs/{id}`) - use it to iterate.
- Scripts run with full container access BY DESIGN; the login is the
  boundary (LAN-only deployment).

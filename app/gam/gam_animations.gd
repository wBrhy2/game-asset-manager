class_name GamAnimations
extends RefCounted

## Shipped loader for GAM's animations.json registry (the export's
## approved sprite-strip + clip record). Built from the vetted Manual
## recipe: it implements exactly the grid fallbacks (frames_per_row
## absent = one row, rows absent = ceil(frames / frames_per_row)), the
## scan with edge wrap and cyclic clip slicing, sheet_offset_* as the
## grid origin and frame_padding_* as the gutter between cells (each
## frame stays frame_w x frame_h), the loop default, and duration as
## seconds per frame (animation speed is pinned to 1.0 so frame
## durations are literal seconds). Absent duration plays at
## DEFAULT_FRAME_TIME. This math mirrors the GAM viewer in
## frontend/js/anim.js pixel for pixel.
##
## The registry key is "Tab/Subtab/Asset". Bad input never crashes:
## a missing file, key or texture warns and returns an empty result.

static var ROOT := "res://gam"        # the export root inside the project
const DEFAULT_FRAME_TIME := 0.25      # the viewer's default per-frame time


static func registry() -> Dictionary:
	var text := FileAccess.get_file_as_string(ROOT + "/animations.json")
	if text == "":
		push_warning("GamAnimations: no animations.json under " + ROOT)
		return {}
	var parsed = JSON.parse_string(text)
	if not parsed is Dictionary:
		push_warning("GamAnimations: animations.json is not a JSON object")
		return {}
	return parsed


## All registry keys, sorted (stable iteration for content indexes).
static func keys() -> Array:
	var out: Array = registry().keys()
	out.sort()
	return out


static func has_key(key: String) -> bool:
	return registry().has(key)


## One SpriteFrames per registry key: an animation per clip, plus
## "strip" (the full scan) unless a clip already owns that name.
## Returns empty frames (and warns) when the key or its sheet is
## unavailable.
static func build_sprite_frames(key: String) -> SpriteFrames:
	var sf := SpriteFrames.new()
	for stale in ["idle", "default"]:     # fresh SpriteFrames ships one
		if sf.has_animation(StringName(stale)):
			sf.remove_animation(StringName(stale))
	var s: Dictionary = registry().get(key, {})
	if s.is_empty():
		push_warning("GamAnimations: no such key in animations.json: " + key)
		return sf
	var tex := _texture(s, key)
	if tex == null:
		return sf
	var g := _grid(s)
	var clips: Dictionary = s.get("clips", {})
	if not clips.has("strip"):
		_add_anim(sf, tex, s, g, &"strip",
			_scan(g, String(s.get("play_direction", "")) == "vertical"),
			DEFAULT_FRAME_TIME, s.get("loop", true))
	for clip_name in clips:
		var c: Dictionary = clips[clip_name]
		var dur := float(c.get("duration", 0.0))
		_add_anim(sf, tex, s, g, StringName(clip_name),
			_clip_cells(c, g),
			dur if dur > 0.0 else DEFAULT_FRAME_TIME, c.get("loop", true))
	return sf


## The standby frame as a single texture (null for a bad key/sheet).
static func standby_texture(key: String) -> Texture2D:
	var s: Dictionary = registry().get(key, {})
	if s.is_empty():
		push_warning("GamAnimations: no such key in animations.json: " + key)
		return null
	var tex := _texture(s, key)
	if tex == null:
		return null
	var g := _grid(s)
	var cell := clampi(int(s.get("standby", 0)), 0, maxi(0, g["total"] - 1))
	return _frame_at(tex, s, g, cell)


# --- internals: the grid math, same as frontend/js/anim.js ---------------

static func _texture(s: Dictionary, key: String) -> Texture2D:
	var path := ROOT + "/" + String(s.get("src", ""))
	if not ResourceLoader.exists(path):
		push_warning("GamAnimations: sheet not found for %s: %s" % [key, path])
		return null
	var tex = load(path)
	if not tex is Texture2D:
		push_warning("GamAnimations: not a texture for %s: %s" % [key, path])
		return null
	return tex

static func _grid(s: Dictionary) -> Dictionary:
	var total := int(s.get("frames", 0))
	var per_row := int(s.get("frames_per_row", 0))
	if per_row <= 0:
		per_row = maxi(1, total)
	var rows := int(s.get("rows", 0))
	if rows <= 0:
		rows = maxi(1, int(ceil(float(total) / per_row)))
	return {"total": total, "per_row": per_row, "rows": rows}


static func _scan(g: Dictionary, vertical: bool) -> Array:
	var cells: Array = []
	if vertical:
		for c in g["per_row"]:
			for r in g["rows"]:
				if r * g["per_row"] + c < g["total"]:
					cells.append(r * g["per_row"] + c)
	else:
		for i in g["total"]:
			cells.append(i)
	return cells


static func _clip_cells(c: Dictionary, g: Dictionary) -> Array:
	var scan := _scan(g, String(c.get("direction", "")) == "vertical")
	if scan.is_empty():
		return [0]
	var start: int = (int(c.get("start_row", 0)) * int(g["per_row"])
		+ int(c.get("start_col", 0))) % int(g["total"])
	if start < 0:
		start += g["total"]
	var at := maxi(0, scan.find(start))
	var order: Array = []
	for i in maxi(1, int(c.get("frame_count", 1))):
		order.append(scan[(at + i) % scan.size()])
	return order

static func _add_anim(sf: SpriteFrames, tex: Texture2D, s: Dictionary,
		g: Dictionary, anim: StringName, cells: Array,
		frame_time: float, does_loop: bool) -> void:
	sf.add_animation(anim)
	sf.set_animation_speed(anim, 1.0)          # durations are seconds
	sf.set_animation_loop(anim, does_loop)
	for cell in cells:
		sf.add_frame(anim, _frame_at(tex, s, g, int(cell)), frame_time)


static func _frame_at(tex: Texture2D, s: Dictionary, g: Dictionary,
		cell: int) -> Texture2D:
	var per_row: int = g["per_row"]
	var col := cell % per_row
	var row := int(cell / per_row)
	var fw := int(s.get("frame_w", 0))
	var fh := int(s.get("frame_h", 0))
	var atlas := AtlasTexture.new()
	atlas.atlas = tex
	atlas.region = Rect2(
		int(s.get("sheet_offset_x", 0))
			+ col * (fw + int(s.get("frame_padding_x", 0))),
		int(s.get("sheet_offset_y", 0))
			+ row * (fh + int(s.get("frame_padding_y", 0))),
		fw, fh)
	return atlas

class_name GamFloorplan
extends RefCounted

## Generic importer for GAM floorplan JSON (docs/PLAN.md §47).
##
## Nothing here is specific to one plan: no size, type or layout constants.
## Load any exported JSON, read the layers you need, and optionally let
## build() instantiate your own scenes through a factory map.
##
## The JSON shape:
##   width, height, default_edge
##   types: {cell|edge|overlay: {<name>: {color, asset, ...}}}
##   rows: [{y, runs: [[x, length, type], ...]}]     # run-length cells
##   edges: [[x1, y1, x2, y2, type], ...]            # canonical, adjacent
##   placements: [{type, x, y, w, h, mode}, ...]     # mode single|many|large
##   portals: [{name, label, x, y, link}, ...]       # link is 1:1 or null
##   spawn: [x, y] | null                           # v2 compat: the 'player' spawn
##   spawns: [{tag, cell, trigger, count, max_active, cooldown,
##             mechanism, entries}, ...]              # v3, playable spawns
##
## v2 adds movement data. Cell types carry `passable`, edge types carry
## `blocks_movement`, `blocks_sight` and `is_door`. v1 plans keep loading:
## every flag defaults to walkable/open, and spawn_point() returns null.
##
## v3 turns the one spawn into tagged spawn points. Each spawn's `tag` is its
## plan-local state variable, `trigger` is {kind, key}, and `entries` is a
## weighted pool of {target, weight, chance} (a group target also carries
## `members`). `mechanism` is an Event payload: read it with GamEvents.
## A single 100% entry is the "fixed sprite" case.
##
## `asset` on a type is {ref: "Tab/Sub/Asset", file: "assets/...png"|null}.
## file is null when the linked asset is outside the export or has no final.
##
## The exports ship this file under godot/ (the canonical loader folder).
## Older exports put a copy (without the class_name registration, to
## avoid a duplicate global class) at floorplans/gam_floorplan.gd; that
## compatibility copy ships for one more release cycle. Copy the
## exported folders under ROOT in your Godot project. build() draws
## every item: your factory when supplied, else the type's linked
## texture, else a color/glyph fallback. Texture problems never crash a
## build: the item falls back and the root node's "gam_warnings"
## metadata records it.

## Accepted formats. v3 only ADDS fields, so one loader reads all three.
const FORMATS := ["gam-floorplan/1", "gam-floorplan/2", "gam-floorplan/3"]

## Export root in the Godot project. A static var, not a const, so a
## runtime helper (the optional addon's GamRuntime.configure) can repoint
## it once at startup. Relative JSON paths resolve here, while res:// and
## user:// paths are used as-is.
static var ROOT := "res://gam"

const DEFAULT_COLOR := Color(0.5, 0.5, 0.5)
const PORTAL_COLOR := Color(0.8, 0.8, 0.8)
const WARNINGS_META := "gam_warnings"


static func load_plan(path: String) -> Dictionary:
	var f := FileAccess.open(path, FileAccess.READ)
	if f == null:
		push_error("GamFloorplan: cannot open %s" % path)
		return {}
	var parsed = JSON.parse_string(f.get_as_text())
	if not parsed is Dictionary:
		push_error("GamFloorplan: %s is not a JSON object" % path)
		return {}
	if parsed.get("format", "") not in FORMATS:
		push_warning("GamFloorplan: unexpected format %s" % parsed.get("format"))
	return parsed


static func types_of(plan: Dictionary, category: String) -> Dictionary:
	return plan.get("types", {}).get(category, {})


## Vector2i cell -> type name, expanded from the run-length rows.
static func cells(plan: Dictionary) -> Dictionary:
	var out := {}
	for row in plan.get("rows", []):
		var y: int = row["y"]
		for run in row["runs"]:
			var x: int = run[0]
			for i in run[1]:
				out[Vector2i(x + i, y)] = run[2]
	return out


## One record per edge: {type, a: Vector2i, b: Vector2i, center: Vector2}.
static func edges(plan: Dictionary) -> Array:
	var out := []
	for e in plan.get("edges", []):
		var a := Vector2i(e[0], e[1])
		var b := Vector2i(e[2], e[3])
		out.append({"type": e[4], "a": a, "b": b,
			"center": (Vector2(a) + Vector2(b)) * 0.5 + Vector2(0.5, 0.5)})
	return out


## Per-cell overlay glyphs. single/many repeat the type's symbol, large
## appends the row-major letter (1a, 1b, ...). At most four per cell.
static func placement_glyphs(plan: Dictionary) -> Array:
	var out := []
	var overlay_types := types_of(plan, "overlay")
	var index := 0
	for p in plan.get("placements", []):
		var base: String = String(overlay_types.get(p["type"], {}).get("symbol", ""))
		var w: int = p["w"]
		for yy in range(p["y"], p["y"] + p["h"]):
			for xx in range(p["x"], p["x"] + w):
				var glyph := base
				if p["mode"] == "large":
					var n: int = (yy - p["y"]) * w + (xx - p["x"])
					glyph += char(97 + n)
				out.append({"type": p["type"], "glyph": glyph,
					"cell": Vector2i(xx, yy), "placement": index})
		index += 1
	return out


## One record per portal marker: {name, label, cell, link}. link is the
## 1:1 partner ({name, tab, subtab, asset, color}) or null.
static func portals(plan: Dictionary) -> Array:
	var out := []
	for p in plan.get("portals", []):
		out.append({"name": p.get("name", ""), "label": p.get("label", ""),
			"cell": Vector2i(p.get("x", 0), p.get("y", 0)),
			"link": p.get("link")})
	return out


## The plan's spawn cell, or null when unset (every v1 plan). v3 plans keep
## the 'player' spawn mirrored here; use spawns() for the full list.
static func spawn_point(plan: Dictionary):
	var s = plan.get("spawn")
	if s is Array and s.size() == 2:
		return Vector2i(int(s[0]), int(s[1]))
	return null


## One record per tagged spawn point: {tag, cell, trigger, count,
## max_active, cooldown, mechanism, entries}. v1/v2 plans return the single
## legacy spawn as a 'player' record with no entries.
static func spawns(plan: Dictionary) -> Array:
	var out := []
	for s in plan.get("spawns", []):
		out.append(_spawn_record(s))
	if out.is_empty() and spawn_point(plan) != null:
		out.append({"tag": "player", "cell": spawn_point(plan),
			"trigger": {"kind": "on_load", "key": ""},
			"count": 1, "max_active": 0, "cooldown": 0,
			"mechanism": {}, "entries": []})
	return out


static func spawn_by_tag(plan: Dictionary, tag: String):
	for s in spawns(plan):
		if String(s["tag"]).to_lower() == tag.to_lower():
			return s
	return null


## Weighted pick over a spawn's entries: returns the chosen entry
## {target, weight, chance, members?} or {} for an empty pool. The caller
## owns what a target means (a group's members are already resolved).
static func roll_spawn(spawn: Dictionary, rng: RandomNumberGenerator) -> Dictionary:
	var entries: Array = spawn.get("entries", [])
	var total := 0
	for e in entries:
		total += maxi(1, int(e.get("weight", 1)))
	if total <= 0:
		return {}
	var roll := rng.randi_range(1, total)
	for e in entries:
		roll -= maxi(1, int(e.get("weight", 1)))
		if roll <= 0:
			return e
	return entries[-1] if not entries.is_empty() else {}


static func _spawn_record(s: Dictionary) -> Dictionary:
	var cell := Vector2i(int(s.get("x", 0)), int(s.get("y", 0)))
	var raw = s.get("cell")
	if raw is Array and raw.size() == 2:
		cell = Vector2i(int(raw[0]), int(raw[1]))
	return {"tag": String(s.get("tag", "")), "cell": cell,
		"trigger": s.get("trigger", {}), "count": int(s.get("count", 1)),
		"max_active": int(s.get("max_active", 0)),
		"cooldown": int(s.get("cooldown", 0)),
		"mechanism": s.get("mechanism", {}),
		"entries": s.get("entries", [])}


## Cells whose type is not passable: [{cell: Vector2i, type: String}, ...].
## An unknown type or a missing flag counts as passable.
static func blocked_cells(plan: Dictionary) -> Array:
	var cell_types := types_of(plan, "cell")
	var cmap := cells(plan)
	var out := []
	for cell in cmap:
		var tname: String = cmap[cell]
		if not bool(cell_types.get(tname, {}).get("passable", true)):
			out.append({"cell": cell, "type": tname})
	return out


## Edges that stop movement, same records as edges() plus
## {door: bool, blocks_sight: bool}.
static func blocked_edges(plan: Dictionary) -> Array:
	var out := []
	for rec in _semantic_edges(plan):
		if rec["blocks_movement"]:
			out.append(rec)
	return out


## Edges marked as doors, same records as edges() plus
## {blocks_movement: bool, blocks_sight: bool}. A door may block or not:
## runtime open/closed state belongs to the game.
static func door_edges(plan: Dictionary) -> Array:
	var out := []
	for rec in _semantic_edges(plan):
		if rec["door"]:
			out.append(rec)
	return out


static func _semantic_edges(plan: Dictionary) -> Array:
	var edge_types := types_of(plan, "edge")
	var out := []
	for e in edges(plan):
		var tdata: Dictionary = edge_types.get(e["type"], {})
		var rec: Dictionary = e.duplicate()
		rec["blocks_movement"] = bool(tdata.get("blocks_movement", false))
		rec["blocks_sight"] = bool(tdata.get("blocks_sight", false))
		rec["door"] = bool(tdata.get("is_door", false))
		out.append(rec)
	return out


## Builder with default art. factories maps a type name to a PackedScene or
## a Callable(info) -> Node. A present factory always wins, even when it
## returns null. info carries {layer, type, type_data, cell/rect/a/b/center,
## glyph}. Without a factory, a linked texture is drawn when the type has
## one, else a color/glyph fallback. Returns the parent Node2D; its
## "gam_warnings" metadata lists every unique path that failed to load as
## {code, path, type, layer} dictionaries.
static func build(plan: Dictionary, factories: Dictionary, parent: Node,
		cell_size := Vector2(16, 16)) -> Node2D:
	var root := Node2D.new()
	root.name = "Floorplan"
	parent.add_child(root)
	var warnings: Array[Dictionary] = []
	var textures := {}
	_build_cells(plan, factories, root, cell_size, textures, warnings)
	_build_edges(plan, factories, root, cell_size)
	_build_placements(plan, factories, root, cell_size, textures, warnings)
	_build_portals(plan, factories, root, cell_size)
	root.set_meta(WARNINGS_META, warnings)
	return root


static func _build_cells(plan: Dictionary, factories: Dictionary, root: Node2D,
		cell_size: Vector2, textures: Dictionary,
		warnings: Array[Dictionary]) -> void:
	var cell_map := cells(plan)
	var type_map := types_of(plan, "cell")
	for cell in cell_map:
		var tname: String = cell_map[cell]
		var tdata: Dictionary = type_map.get(tname, {})
		var info := {"layer": "cell", "type": tname, "type_data": tdata,
			"cell": cell, "rect": Rect2(Vector2(cell) * cell_size, cell_size)}
		var node := _make(factories.get(tname), info)
		if node:
			node.position = Vector2(cell) * cell_size
			_tag(node, "cell", tname)
			root.add_child(node)
		elif not factories.has(tname):
			root.add_child(_cell_art(tname, tdata, cell, cell_size,
				textures, warnings))


static func _build_edges(plan: Dictionary, factories: Dictionary, root: Node2D,
		cell_size: Vector2) -> void:
	var type_map := types_of(plan, "edge")
	for e in edges(plan):
		var tname: String = e["type"]
		var tdata: Dictionary = type_map.get(tname, {})
		var info := {"layer": "edge", "type": tname, "type_data": tdata,
			"a": e["a"], "b": e["b"], "center": e["center"]}
		var node := _make(factories.get(tname), info)
		if node:
			node.position = e["center"] * cell_size
			_tag(node, "edge", tname)
			root.add_child(node)
		elif not factories.has(tname):
			root.add_child(_edge_art(tname, tdata, e, cell_size))


static func _build_placements(plan: Dictionary, factories: Dictionary,
		root: Node2D, cell_size: Vector2, textures: Dictionary,
		warnings: Array[Dictionary]) -> void:
	var type_map := types_of(plan, "overlay")
	for p in plan.get("placements", []):
		var tname: String = String(p.get("type", ""))
		var tdata: Dictionary = type_map.get(tname, {})
		var pos := Vector2i(int(p.get("x", 0)), int(p.get("y", 0)))
		var size := Vector2i(int(p.get("w", 1)), int(p.get("h", 1)))
		var has_factory: bool = factories.has(tname)
		if not has_factory:
			var tex := _texture(tdata.get("asset"), textures, warnings,
				tname, "overlay")
			if tex:
				root.add_child(_placement_sprite(tname, tex, pos, size, cell_size))
				continue
		for yy in range(pos.y, pos.y + size.y):
			for xx in range(pos.x, pos.x + size.x):
				var glyph := String(tdata.get("symbol", ""))
				if p.get("mode") == "large":
					glyph += char(97 + (yy - pos.y) * size.x + (xx - pos.x))
				var cell := Vector2i(xx, yy)
				var info := {"layer": "overlay", "type": tname,
					"type_data": tdata, "glyph": glyph, "cell": cell}
				var node := _make(factories.get(tname), info)
				if node:
					node.position = (Vector2(cell) + Vector2(0.5, 0.5)) * cell_size
					_tag(node, "overlay", tname)
					root.add_child(node)
				elif not has_factory:
					root.add_child(_overlay_marker(tname, tdata, glyph, cell,
						cell_size))


static func _build_portals(plan: Dictionary, factories: Dictionary,
		root: Node2D, cell_size: Vector2) -> void:
	for p in portals(plan):
		var info := {"layer": "portal", "type": "portal", "type_data": {},
			"name": p["name"], "label": p["label"], "link": p["link"],
			"cell": p["cell"]}
		var node := _make(factories.get("portal"), info)
		if node:
			node.position = (Vector2(p["cell"]) + Vector2(0.5, 0.5)) * cell_size
			_tag(node, "portal", "portal")
			root.add_child(node)
		elif not factories.has("portal"):
			root.add_child(_portal_art(p, cell_size))


# --- default art ---------------------------------------------------------

static func _cell_art(tname: String, tdata: Dictionary, cell: Vector2i,
		cell_size: Vector2, textures: Dictionary,
		warnings: Array[Dictionary]) -> Node2D:
	var pos := Vector2(cell) * cell_size
	var tex := _texture(tdata.get("asset"), textures, warnings, tname, "cell")
	if tex:
		var sprite := Sprite2D.new()
		sprite.name = _node_name("cell", tname, "%d_%d" % [cell.x, cell.y])
		sprite.texture = tex
		sprite.position = pos + cell_size * 0.5
		var tsize := tex.get_size()
		if tsize.x > 0.0 and tsize.y > 0.0:
			var k := maxf(cell_size.x / tsize.x, cell_size.y / tsize.y)
			sprite.scale = Vector2(k, k)
		_tag(sprite, "cell", tname)
		return sprite
	var poly := Polygon2D.new()
	poly.name = _node_name("cell", tname, "%d_%d" % [cell.x, cell.y])
	poly.position = pos
	poly.polygon = PackedVector2Array([Vector2.ZERO,
		Vector2(cell_size.x, 0), cell_size, Vector2(0, cell_size.y)])
	poly.color = _color(tdata, DEFAULT_COLOR)
	_tag(poly, "cell", tname)
	return poly


static func _edge_art(tname: String, tdata: Dictionary, e: Dictionary,
		cell_size: Vector2) -> Line2D:
	var a: Vector2i = e["a"]
	var b: Vector2i = e["b"]
	var line := Line2D.new()
	line.name = _node_name("edge", tname, "%d_%d_%d_%d" % [a.x, a.y, b.x, b.y])
	line.position = Vector2(e["center"]) * cell_size
	line.width = maxf(1.0, minf(cell_size.x, cell_size.y) / 8.0)
	line.default_color = _color(tdata, DEFAULT_COLOR)
	var half := cell_size * 0.5
	if a.y == b.y:
		line.points = PackedVector2Array([Vector2(0, -half.y), Vector2(0, half.y)])
	else:
		line.points = PackedVector2Array([Vector2(-half.x, 0), Vector2(half.x, 0)])
	_tag(line, "edge", tname)
	return line


static func _placement_sprite(tname: String, tex: Texture2D, pos: Vector2i,
		size: Vector2i, cell_size: Vector2) -> Sprite2D:
	var sprite := Sprite2D.new()
	sprite.name = _node_name("overlay", tname, "%d_%d" % [pos.x, pos.y])
	sprite.texture = tex
	sprite.position = (Vector2(pos) + Vector2(size) * 0.5) * cell_size
	var tsize := tex.get_size()
	if tsize.x > 0.0 and tsize.y > 0.0:
		var k := maxf(size.x * cell_size.x / tsize.x,
			size.y * cell_size.y / tsize.y)
		sprite.scale = Vector2(k, k)
	_tag(sprite, "overlay", tname)
	return sprite


static func _overlay_marker(tname: String, tdata: Dictionary, glyph: String,
		cell: Vector2i, cell_size: Vector2) -> Node2D:
	var wrap := Node2D.new()
	wrap.name = _node_name("overlay", tname, "%d_%d" % [cell.x, cell.y])
	wrap.position = (Vector2(cell) + Vector2(0.5, 0.5)) * cell_size
	var r := minf(cell_size.x, cell_size.y) * 0.3
	var marker := Polygon2D.new()
	marker.polygon = PackedVector2Array([Vector2(-r, -r), Vector2(r, -r),
		Vector2(r, r), Vector2(-r, r)])
	marker.color = _color(tdata, DEFAULT_COLOR)
	wrap.add_child(marker)
	if not glyph.is_empty():
		var label := Label.new()
		label.text = glyph
		label.position = Vector2(r + 2, -r)
		wrap.add_child(label)
	_tag(wrap, "overlay", tname)
	return wrap


static func _portal_art(p: Dictionary, cell_size: Vector2) -> Node2D:
	var wrap := Node2D.new()
	wrap.name = _node_name("portal", String(p["name"]), "%d_%d" % [
		p["cell"].x, p["cell"].y])
	wrap.position = (Vector2(p["cell"]) + Vector2(0.5, 0.5)) * cell_size
	var color := PORTAL_COLOR
	var link = p.get("link")
	if link is Dictionary and link.get("color") is String:
		color = Color.from_string(link["color"], PORTAL_COLOR)
	var r := minf(cell_size.x, cell_size.y) * 0.3
	var marker := Polygon2D.new()
	marker.polygon = PackedVector2Array([Vector2(0, -r), Vector2(r, 0),
		Vector2(0, r), Vector2(-r, 0)])
	marker.color = color
	wrap.add_child(marker)
	var text := String(p["label"])
	if text.is_empty():
		text = String(p["name"])
	if not text.is_empty():
		var label := Label.new()
		label.text = text
		label.position = Vector2(r + 2, -r)
		wrap.add_child(label)
	_tag(wrap, "portal", "portal")
	return wrap


# --- shared helpers ------------------------------------------------------

## Export-relative path -> Godot path. res:// and user:// pass through, so
## a hand-edited JSON can address any location without changing ROOT.
static func _resolve(rel: String) -> String:
	if rel.is_empty():
		return ""
	if rel.begins_with("res://") or rel.begins_with("user://"):
		return rel
	return ROOT.path_join(rel)


## Texture for a type's asset locator, cached per resolved path for one
## build (misses included). A non-empty file path that fails to load is
## recorded once in warnings and falls back to null.
static func _texture(asset, cache: Dictionary, warnings: Array[Dictionary],
		tname: String, layer: String) -> Texture2D:
	if not asset is Dictionary:
		return null
	var value = asset.get("file")
	var rel: String = value if value is String else ""
	if rel.is_empty():
		return null
	var path := _resolve(rel)
	if cache.has(path):
		return cache[path]
	var tex: Texture2D = null
	if ResourceLoader.exists(path):
		var res := ResourceLoader.load(path)
		if res is Texture2D:
			tex = res
	cache[path] = tex
	if tex == null:
		warnings.append({"code": "texture_unloadable", "path": path,
			"type": tname, "layer": layer})
	return tex


static func _color(tdata: Dictionary, fallback: Color) -> Color:
	var value = tdata.get("color")
	if value is String and not value.is_empty():
		return Color.from_string(value, fallback)
	return fallback


static func _tag(node: Node, layer: String, tname: String) -> void:
	node.set_meta("gam_layer", layer)
	node.set_meta("gam_type", tname)


static func _node_name(layer: String, tname: String, suffix: String) -> String:
	return ("%s_%s_%s" % [layer, tname, suffix]).validate_node_name()


static func _make(factory, info: Dictionary) -> Node:
	if factory == null:
		return null
	if typeof(factory) == TYPE_CALLABLE:
		var made = factory.call(info)
		return made if made is Node else null
	if factory is PackedScene:
		var inst = factory.instantiate()
		return inst if inst is Node else null
	return null

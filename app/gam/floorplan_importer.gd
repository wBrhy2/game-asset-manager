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
##
## `asset` on a type is {ref: "Tab/Sub/Asset", file: "assets/...png"|null}.
## file is null when the linked asset is outside the export or has no final.

const FORMAT := "gam-floorplan/1"


static func load_plan(path: String) -> Dictionary:
	var f := FileAccess.open(path, FileAccess.READ)
	if f == null:
		push_error("GamFloorplan: cannot open %s" % path)
		return {}
	var parsed = JSON.parse_string(f.get_as_text())
	if not parsed is Dictionary:
		push_error("GamFloorplan: %s is not a JSON object" % path)
		return {}
	if parsed.get("format", "") != FORMAT:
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


## Example builder: factories maps a type name to a PackedScene or a
## Callable(info) -> Node. info carries {layer, type, cell/rect/a/b/center,
## glyph}. Unmapped types are skipped. Returns the parent Node2D.
static func build(plan: Dictionary, factories: Dictionary, parent: Node,
		cell_size := Vector2(16, 16)) -> Node2D:
	var root := Node2D.new()
	root.name = "Floorplan"
	parent.add_child(root)
	var cell_map := cells(plan)
	for cell in cell_map:
		var node := _make(factories.get(cell_map[cell]), {
			"layer": "cell", "type": cell_map[cell], "cell": cell,
			"rect": Rect2(Vector2(cell) * cell_size, cell_size)})
		if node:
			node.position = Vector2(cell) * cell_size
			root.add_child(node)
	for e in edges(plan):
		var node := _make(factories.get(e["type"]), {
			"layer": "edge", "type": e["type"], "a": e["a"], "b": e["b"],
			"center": e["center"]})
		if node:
			node.position = e["center"] * cell_size
			root.add_child(node)
	for g in placement_glyphs(plan):
		var node := _make(factories.get(g["type"]), {
			"layer": "overlay", "type": g["type"], "glyph": g["glyph"],
			"cell": g["cell"]})
		if node:
			node.position = (Vector2(g["cell"]) + Vector2(0.5, 0.5)) * cell_size
			root.add_child(node)
	for p in portals(plan):
		var node := _make(factories.get("portal"), {
			"layer": "portal", "type": "portal", "name": p["name"],
			"label": p["label"], "link": p["link"], "cell": p["cell"]})
		if node:
			node.position = (Vector2(p["cell"]) + Vector2(0.5, 0.5)) * cell_size
			root.add_child(node)
	return root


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

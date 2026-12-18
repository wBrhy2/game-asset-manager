class_name GamRuntime
extends RefCounted

## Shared root configuration and thin facades over GAM's exported loaders
## (gam_floorplan.gd, gam_text.gd, gam_animations.gd, gam_events.gd).
##
## This addon ships NO loader copies: copy a GAM export into the project
## first (it writes them under godot/), then install the addon. Call
## configure() once when the export does not live at res://gam. GamMap
## does it for its own root_path.
##
## Nothing here owns game rules. It joins paths and forwards calls.

const DEFAULT_ROOT := "res://gam"

## Export root. configure() repoints it and the loaders' own ROOT.
static var root := DEFAULT_ROOT


## Point this helper and every path-resolving loader at one folder.
static func configure(root_path: String) -> void:
	root = root_path.trim_suffix("/")
	if root == "":
		root = DEFAULT_ROOT
	GamFloorplan.ROOT = root
	GamText.ROOT = root
	GamAnimations.ROOT = root


## A relative path joined onto root. res:// and user:// pass through.
static func resolve(path: String) -> String:
	if path.begins_with("res://") or path.begins_with("user://"):
		return path
	return root.path_join(path)


## One exported floorplan JSON, read through root.
static func plan(path: String) -> Dictionary:
	return GamFloorplan.load_plan(resolve(path))


## One text record by its tab/subtab/asset name triple.
static func record(tab: String, subtab: String, name: String) -> Dictionary:
	return GamText.load_record(GamText.record_path(tab, subtab, name))


## The SpriteFrames for one animations.json registry key.
static func frames(key: String) -> SpriteFrames:
	return GamAnimations.build_sprite_frames(key)


## The event flow rows of one text record.
static func segments(record_data: Dictionary) -> Array:
	return GamEvents.segments(record_data)


## Whether the exported loaders exist under root (the addon needs them).
static func loaders_present() -> bool:
	return ResourceLoader.exists(root.path_join("godot/gam_floorplan.gd"))

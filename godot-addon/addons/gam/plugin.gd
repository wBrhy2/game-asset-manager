@tool
extends EditorPlugin

## Deliberately minimal: no dock, no import plugin, no .tscn baking.
## The convenience lives in GamMap and GamRuntime. This plugin only
## reports when the exported loaders it wraps are missing.

const DEFAULT_LOADER := "res://gam/godot/gam_floorplan.gd"


func _enter_tree() -> void:
	if ResourceLoader.exists(DEFAULT_LOADER):
		return
	push_warning(("GAM addon: no exported loaders at %s. Copy a GAM export "
		+ "into the project (it writes godot/*.gd), or point GamRuntime.root "
		+ "at your export folder.") % DEFAULT_LOADER)

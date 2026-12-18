@tool
class_name GamMap
extends Node2D

## Drop-in floorplan renderer for an exported GAM plan.
##
## Set plan_path (relative to root_path, or an absolute res:// path),
## root_path (the export root) and cell_size in the inspector. factories
## optionally maps a type name to a PackedScene. The plan is built as
## transient children: generated nodes carry no owner, so nothing is
## ever saved into the .tscn. With preview_in_editor on, the 2D editor
## shows the same result while you edit the properties.
##
## Requires the exported loaders under the project (the addon ships
## none). GamRuntime.configure(root_path) runs on every rebuild.

signal built(node_count: int)

@export var plan_path: String = "":
	set(value):
		plan_path = value
		_queue_rebuild()
@export var root_path: String = GamRuntime.DEFAULT_ROOT:
	set(value):
		root_path = value
		_queue_rebuild()
@export var cell_size: Vector2 = Vector2(32, 32):
	set(value):
		cell_size = value
		_queue_rebuild()
## Type name -> scene. A factory always wins over the default art.
@export var factories: Dictionary[String, PackedScene] = {}:
	set(value):
		factories = value
		_queue_rebuild()
@export var auto_build: bool = true
@export var preview_in_editor: bool = true:
	set(value):
		preview_in_editor = value
		if Engine.is_editor_hint() and not preview_in_editor:
			_clear()
			_warnings = []
			return
		_queue_rebuild()

var _generated: Array[Node] = []
var _warnings: Array = []


func _ready() -> void:
	if auto_build and (not Engine.is_editor_hint() or preview_in_editor):
		rebuild()


## Rebuild the plan from the current properties. Safe to call any time:
## it frees only the nodes it generated.
func rebuild() -> void:
	_clear()
	_warnings = []
	if plan_path == "":
		return
	GamRuntime.configure(root_path)
	var path := GamRuntime.resolve(plan_path)
	if not FileAccess.file_exists(path):
		push_warning("GamMap: plan not found: " + path)
		return
	var plan := GamFloorplan.load_plan(path)
	if plan.is_empty():
		return
	var callables := {}
	for type_name in factories:
		var scene: PackedScene = factories[type_name]
		if scene:
			callables[type_name] = func(_info): return scene.instantiate()
	var built_root := GamFloorplan.build(plan, callables, self, cell_size)
	_generated.append(built_root)
	_warnings = built_root.get_meta(GamFloorplan.WARNINGS_META, [])
	for w in _warnings:
		push_warning("GamMap: %s %s (%s/%s)" % [
			w.get("code", ""), w.get("path", ""),
			w.get("layer", ""), w.get("type", "")])
	built.emit(built_root.get_child_count())


## The loader's gam_warnings entries from the last rebuild.
func warnings() -> Array:
	return _warnings.duplicate(true)


func _clear() -> void:
	for node in _generated:
		if is_instance_valid(node):
			node.free()
	_generated.clear()


func _queue_rebuild() -> void:
	if not is_inside_tree():
		return
	if Engine.is_editor_hint() and not preview_in_editor:
		return
	rebuild()

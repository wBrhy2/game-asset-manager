extends Node
## GAM host bridge (see pixelorama/GAM-FORK.md).
##
## GAM hosts this web build inside an iframe of its own wrapper page
## (frontend/pixelorama-edit.html). This autoload is the ONLY integration
## point: it defines `window.GAM` for the host page, receives the projects
## the host pushes in, routes project saves back to GAM instead of the
## browser download, and adds the GAM menu. Outside GAM (a plain web build
## or a desktop run) it does nothing.

var is_hosted := false
## Suppresses the autosave "Backup saved" toast while a GAM source save
## reuses the autosave serialization path.
var saving_for_gam := false

var _window: JavaScriptObject
var _gam_js: JavaScriptObject
var _host_callback: JavaScriptObject
var _op_callback: JavaScriptObject
var _queue: Array[Dictionary] = []
var _main_ready := false

## The ops this bridge answers (execute_op). The host reads the same list
## from window.GAM.ops_json and advertises it in the relay hello
## (docs/plans/editor-mcp-plan.md).
const EDITOR_OPS := [
	"status",
	"set_pixels",
	"fill_rect",
	"add_frame",
	"remove_frame",
	"add_layer",
	"remove_layer",
	"select",
	"export_png",
]


func _ready() -> void:
	if not OS.has_feature("web"):
		return
	var hosted := bool(
		JavaScriptBridge.eval(
			"(function(){try{return window.parent!==window&&!!window.parent.GAM_HOST}"
			+ "catch(e){return false}})()",
			true
		)
	)
	if not hosted:
		return
	is_hosted = true
	_define_js()
	_window = JavaScriptBridge.get_interface("window")
	_gam_js = _window.GAM
	_host_callback = JavaScriptBridge.create_callback(_on_host_call)
	_gam_js._cb = _host_callback
	_op_callback = JavaScriptBridge.create_callback(_on_op_call)
	_gam_js._op_cb = _op_callback
	_gam_js.ops_json = JSON.stringify(EDITOR_OPS)
	_wait_for_main()


func _define_js() -> void:
	JavaScriptBridge.eval(
		"""
window.GAM = {
	ready: false,
	_cb: null,
	_queue: [],
	_deliver: function (kind, json) {
		if (window.GAM._cb) { window.GAM._cb(kind, json); }
		else { window.GAM._queue.push([kind, json]); }
	},
	loadProject: function (b64, name) {
		window.GAM._deliver("project", JSON.stringify({b64: b64, name: name}));
	},
	loadSpritesheet: function (b64, name, fw, fh) {
		window.GAM._deliver(
			"spritesheet", JSON.stringify({b64: b64, name: name, fw: fw, fh: fh})
		);
	},
	saveSource: function () {
		window.GAM._deliver("command", JSON.stringify({action: "save"}));
	},
	publishFinal: function () {
		window.GAM._deliver("command", JSON.stringify({action: "publish"}));
	},
	_op_cb: null,
	ops_json: "[]",
	executeOp: function (op, args) {
		if (!window.GAM._op_cb) {
			return {ok: false, error: "the editor bridge is not ready"};
		}
		var raw = window.GAM._op_cb(String(op), JSON.stringify(args || {}));
		if (typeof raw !== "string") {
			return {ok: false, error: "the editor bridge returned no result"};
		}
		try {
			return JSON.parse(raw);
		} catch (e) {
			return {ok: false, error: "the editor bridge returned invalid JSON"};
		}
	},
	_post: function (kind, json) {
		window.parent.postMessage({gam: kind, payload: json}, "*");
	}
};
""",
		true
	)


## The host may push a project before the main scene finished booting; the
## callback only queues then. Announce readiness once the menu bar exists.
func _wait_for_main() -> void:
	while not (
		is_instance_valid(Global.control)
		and Global.control.is_node_ready()
		and is_instance_valid(Global.top_menu_container)
	):
		await get_tree().process_frame
	_main_ready = true
	_add_gam_menu()
	_gam_js.ready = true
	_flush_queue()


func _on_host_call(args: Array) -> void:
	if args.size() < 2:
		return
	var parsed: Variant = JSON.parse_string(str(args[1]))
	if typeof(parsed) != TYPE_DICTIONARY:
		return
	_queue.append({"kind": str(args[0]), "data": parsed})
	if _main_ready:
		_flush_queue()


func _flush_queue() -> void:
	while not _queue.is_empty():
		var msg: Dictionary = _queue.pop_front()
		match str(msg.kind):
			"project":
				_open_project(msg.data)
			"spritesheet":
				_open_spritesheet(msg.data)
			"command":
				_run_command(msg.data)


## The host's ".pxo or .piskel" project, written to a temp file so
## Pixelorama's own open path (which owns format detection) handles it.
func _open_project(data: Dictionary) -> void:
	var bytes := Marshalls.base64_to_raw(str(data.get("b64", "")))
	if bytes.is_empty():
		return
	var ext := "pxo" if bytes.size() > 4 and bytes.slice(0, 2).get_string_from_ascii() == "PK" else "piskel"
	var path := "user://%s.%s" % [_safe_name(data.get("name", "gam")), ext]
	var file := FileAccess.open(path, FileAccess.WRITE)
	if not is_instance_valid(file):
		return
	file.store_buffer(bytes)
	file.close()
	_dismiss_splash()
	OpenSave.handle_loading_file(path)
	DirAccess.remove_absolute(path)


## A framesheet normalized by the host (one row, `fw` x `fh` per frame).
func _open_spritesheet(data: Dictionary) -> void:
	var image := Image.new()
	if image.load_png_from_buffer(Marshalls.base64_to_raw(str(data.get("b64", "")))) != OK:
		return
	var fw := int(data.get("fw", image.get_width()))
	var fh := int(data.get("fh", image.get_height()))
	if fw <= 0 or fh <= 0:
		return
	var count := maxi(1, image.get_width() / fw)
	var rects: Array[Rect2i] = []
	for i in count:
		rects.append(Rect2i(Vector2i(i * fw, 0), Vector2i(fw, fh)))
	_dismiss_splash()
	OpenSave.open_image_as_spritesheet_tab_smart(
		"user://%s.png" % _safe_name(data.get("name", "gam")), image, rects, Vector2i(fw, fh)
	)


func _safe_name(raw: Variant) -> String:
	var name := str(raw).validate_filename().strip_edges()
	return name if not name.is_empty() else "gam"


func _dismiss_splash() -> void:
	var main := Global.control
	if not is_instance_valid(main):
		return
	if is_instance_valid(main.splash_dialog) and main.splash_dialog.visible:
		main.splash_dialog.hide()
		main.modulate = Color.WHITE
	# GAM is the source of truth for the project: a leftover crash-session
	# backup prompt (user:// lives in the browser) has nothing to restore.
	if (is_instance_valid(main.restore_session_confirmation_dialog)
			and main.restore_session_confirmation_dialog.visible):
		main.restore_session_confirmation_dialog.hide()


## Called by OpenSave's web save branch: the .pxo bytes go to GAM instead of
## a browser download.
func deliver_source(file_data: PackedByteArray, file_name: String) -> void:
	if not is_hosted:
		return
	_gam_js._post(
		"source",
		JSON.stringify({"b64": Marshalls.raw_to_base64(file_data), "name": file_name})
	)


## GAM menu action: the current animation as one horizontal framesheet,
## published as the asset's final art, with the .pxo source riding along.
func publish_final() -> void:
	if not is_hosted:
		return
	var project := Global.current_project
	if project.is_empty():
		return
	var frame_size: Vector2i = project.size
	var frame_count := project.frames.size()
	var sheet := Image.create(
		frame_size.x * frame_count, frame_size.y, false, Image.FORMAT_RGBA8
	)
	for i in frame_count:
		var frame_image := project.new_empty_image()
		DrawingAlgos.blend_layers(frame_image, project.frames[i], Vector2i.ZERO, project)
		sheet.blit_rect(
			frame_image, Rect2i(Vector2i.ZERO, frame_size), Vector2i(i * frame_size.x, 0)
		)
	var source := _serialize_source()
	_gam_js._post(
		"final",
		JSON.stringify(
			{
				"b64": Marshalls.raw_to_base64(sheet.save_png_to_buffer()),
				"width": frame_size.x,
				"height": frame_size.y,
				"columns": frame_count,
				"rows": 1,
				"source_b64": Marshalls.raw_to_base64(source) if not source.is_empty() else "",
			}
		)
	)
	Global.notification_label("Sent to GAM")


## The project's own .pxo serialization, reused through the autosave path
## (autosave writes the file but never triggers the web download).
func _serialize_source() -> PackedByteArray:
	var path := "user://gam_publish.pxo"
	saving_for_gam = true
	var ok := OpenSave.save_pxo_file(path, true, Global.current_project)
	saving_for_gam = false
	var bytes := PackedByteArray()
	if ok:
		bytes = FileAccess.get_file_as_bytes(path)
	DirAccess.remove_absolute(path)
	return bytes


func _add_gam_menu() -> void:
	var menu_bar := Global.top_menu_container.get_node_or_null(
		"MarginContainer/HBoxContainer/MenuBar"
	)
	if not is_instance_valid(menu_bar) or menu_bar.has_node("GAM"):
		return
	var gam_menu := PopupMenu.new()
	gam_menu.name = "GAM"
	menu_bar.add_child(gam_menu)
	# before Help, the last upstream menu
	menu_bar.move_child(gam_menu, menu_bar.get_child_count() - 2)
	gam_menu.add_item("Save source to GAM", 0)
	gam_menu.add_item("Publish game art to GAM", 1)
	gam_menu.id_pressed.connect(_on_gam_menu)


func _on_gam_menu(id: int) -> void:
	if id == 0:
		_save_source()
	elif id == 1:
		publish_final()


## The GAM menu and the host's window.GAM.saveSource()/publishFinal() share
## these two entry points.
func _run_command(data: Dictionary) -> void:
	match str(data.get("action", "")):
		"save":
			_save_source()
		"publish":
			publish_final()


func _save_source() -> void:
	var source := _serialize_source()
	if source.is_empty():
		return
	deliver_source(source, "%s.pxo" % Global.current_project.name)
	Global.notification_label("Source saved to GAM")


# ---------------------------------------------------------------- editor ops
## The agent relay ops (docs/plans/editor-mcp-plan.md). The host page calls
## window.GAM.executeOp(op, args), which lands in _on_op_call and returns a
## JSON string synchronously. Every op that changes the document goes through
## the project's own UndoRedo, so undo and redo treat agent edits like user
## edits.


## Runs one op on the open project. Returns
## {"ok": true, "result": ...} or {"ok": false, "error": "..."}.
func execute_op(op_name: String, args: Dictionary) -> Dictionary:
	if Global.current_project == null:
		return _op_error("no project is open")
	match op_name:
		"status":
			return _op_ok(_op_status())
		"set_pixels":
			return _op_set_pixels(args)
		"fill_rect":
			return _op_fill_rect(args)
		"add_frame":
			return _op_add_frame(args)
		"remove_frame":
			return _op_remove_frame(args)
		"add_layer":
			return _op_add_layer(args)
		"remove_layer":
			return _op_remove_layer(args)
		"select":
			return _op_select(args)
		"export_png":
			return _op_export_png()
	return _op_error("unknown op: " + op_name)


## window.GAM.executeOp lands here. A JavaScriptBridge callback returns one
## value synchronously, so the outcome travels back as a JSON string.
func _on_op_call(args: Array) -> String:
	if args.size() < 2:
		return JSON.stringify(_op_error("executeOp needs an op name and args"))
	var parsed: Variant = JSON.parse_string(str(args[1]))
	if typeof(parsed) != TYPE_DICTIONARY:
		return JSON.stringify(_op_error("op args must be a JSON object"))
	return JSON.stringify(execute_op(str(args[0]), parsed))


func _op_ok(result: Variant) -> Dictionary:
	return {"ok": true, "result": result}


func _op_error(message: String) -> Dictionary:
	return {"ok": false, "error": message}


func _op_status() -> Dictionary:
	var project := Global.current_project
	return {
		"name": project.name,
		"width": project.size.x,
		"height": project.size.y,
		"frames": project.frames.size(),
		"layers": project.layers.size(),
		"frame": project.current_frame,
		"layer": project.current_layer,
		"fps": project.fps,
		"selected_cels": project.selected_cels.duplicate(),
	}


## An int from [param args]. A missing key gives [param fallback], a bad value
## gives null so the caller answers with one error.
func _int_arg(args: Dictionary, key: String, fallback: Variant) -> Variant:
	if not args.has(key) or args[key] == null:
		return fallback
	var raw: Variant = args[key]
	match typeof(raw):
		TYPE_INT:
			return raw
		TYPE_FLOAT:
			return int(raw)
		TYPE_STRING:
			if str(raw).is_valid_int():
				return int(raw)
	return null


## A color from a CSS hex string (#rgb, #rrggbb or #rrggbbaa). A missing key,
## null, empty text and "transparent" all mean transparent, matching the
## Piskel side. Invalid text returns null.
func _color_arg(args: Dictionary, key: String) -> Variant:
	var raw: Variant = args.get(key)
	if raw == null:
		return Color.TRANSPARENT
	var text := str(raw).strip_edges()
	if text.is_empty() or text.to_lower() == "transparent":
		return Color.TRANSPARENT
	if not Color.html_is_valid(text):
		return null
	return Color.html(text)


## Applies [param edits] ([Vector2i, Color] pairs in canvas coordinates) to
## the current cel as ONE undoable "Draw" action. Pixels outside the project,
## the selection or the cel image are skipped. Returns {"applied": n}.
func _paint(edits: Array) -> Dictionary:
	var project := Global.current_project
	var cel := project.get_current_cel()
	if cel is not PixelCel:
		return _op_error("the current cel is not a pixel cel")
	var image := (cel as PixelCel).image
	var cels: Array[BaseCel] = [cel]
	var undo_data := {}
	project.serialize_cel_undo_data(cels, undo_data)
	var applied := 0
	for edit in edits:
		var point: Vector2i = edit[0]
		var color: Color = edit[1]
		if not project.can_pixel_get_drawn(point):
			continue
		# Grow the cel like the drawing tools do, so a fresh 1x1 cel works.
		var local: Vector2i = cel.ensure_canvas_point_in_bounds(point)
		if (
			local.x < 0
			or local.y < 0
			or local.x >= image.get_width()
			or local.y >= image.get_height()
		):
			continue
		image.set_pixel_custom(local.x, local.y, color)
		applied += 1
	if applied == 0:
		return _op_ok({"applied": 0})
	var redo_data := {}
	project.serialize_cel_undo_data(cels, redo_data)
	# "Draw" is the action name Global.undo_or_redo refreshes cel textures for.
	project.undo_redo.create_action("Draw")
	project.deserialize_cel_undo_data(redo_data, undo_data)
	project.undo_redo.add_do_method(
		Global.undo_or_redo.bind(false, project.current_frame, project.current_layer)
	)
	project.undo_redo.add_undo_method(
		Global.undo_or_redo.bind(true, project.current_frame, project.current_layer)
	)
	project.undo_redo.commit_action()
	return _op_ok({"applied": applied})


func _op_set_pixels(args: Dictionary) -> Dictionary:
	var raw: Variant = args.get("pixels")
	if not raw is Array:
		return _op_error("set_pixels needs a pixels array of {x, y, color}")
	var entries: Array = raw
	var edits := []
	for i in entries.size():
		var entry: Variant = entries[i]
		if typeof(entry) != TYPE_DICTIONARY:
			return _op_error("pixel %d is not an object" % i)
		var pixel: Dictionary = entry
		var x: Variant = _int_arg(pixel, "x", null)
		var y: Variant = _int_arg(pixel, "y", null)
		var color: Variant = _color_arg(pixel, "color")
		if x == null or y == null:
			return _op_error("pixel %d needs integer x and y" % i)
		if color == null:
			return _op_error(
				"pixel %d has an invalid color: %s" % [i, str(pixel.get("color"))]
			)
		edits.append([Vector2i(x, y), color])
	return _paint(edits)


func _op_fill_rect(args: Dictionary) -> Dictionary:
	var x: Variant = _int_arg(args, "x", null)
	var y: Variant = _int_arg(args, "y", null)
	var w: Variant = _int_arg(args, "w", null)
	var h: Variant = _int_arg(args, "h", null)
	if x == null or y == null or w == null or h == null:
		return _op_error("fill_rect needs integer x, y, w and h")
	if w <= 0 or h <= 0:
		return _op_error("fill_rect needs positive w and h")
	var color: Variant = _color_arg(args, "color")
	if color == null:
		return _op_error("invalid color: %s" % str(args.get("color")))
	var project := Global.current_project
	var start := Vector2i(maxi(x, 0), maxi(y, 0))
	var end := Vector2i(
		mini(x + w, project.size.x), mini(y + h, project.size.y)
	)
	var edits := []
	for py in range(start.y, end.y):
		for px in range(start.x, end.x):
			edits.append([Vector2i(px, py), color])
	return _paint(edits)


## Inserts an empty frame at [param index] (default after the current one).
## The action mirrors the timeline's own Add Frame button.
func _op_add_frame(args: Dictionary) -> Dictionary:
	var project := Global.current_project
	var index: Variant = _int_arg(args, "index", project.current_frame + 1)
	if index == null or index < 0 or index > project.frames.size():
		return _op_error("frame index out of range: %s" % str(args.get("index")))
	project.undo_redo.create_action("Add Frame")
	Global.animation_timeline.undo_redo_add_frames(PackedInt32Array([index]))
	project.undo_redo.add_do_method(project.change_cel.bind(index))
	project.undo_redo.add_undo_method(project.change_cel.bind(project.current_frame))
	project.undo_redo.add_do_method(Global.undo_or_redo.bind(false))
	project.undo_redo.add_undo_method(Global.undo_or_redo.bind(true))
	project.undo_redo.commit_action()
	return _op_ok(_op_status())


## Removes the frame at [param index] (default the current one). The action
## mirrors the timeline's own Delete Frame button, tag adjustment included.
func _op_remove_frame(args: Dictionary) -> Dictionary:
	var project := Global.current_project
	if project.frames.size() <= 1:
		return _op_error("cannot remove the last frame")
	var index: Variant = _int_arg(args, "index", project.current_frame)
	if index == null or index < 0 or index >= project.frames.size():
		return _op_error("frame index out of range: %s" % str(args.get("index")))
	var frame := project.frames[index]
	var new_animation_tags := project.animation_tags.duplicate()
	for i in new_animation_tags.size():
		new_animation_tags[i] = new_animation_tags[i].duplicate()
	var tag_correction := 0
	for tag_ind in new_animation_tags.size():
		var tag: AnimationTag = new_animation_tags[tag_ind - tag_correction]
		if index + 1 >= tag.from and index + 1 <= tag.to:
			if tag.from == tag.to:
				new_animation_tags.erase(tag)
				tag_correction += 1
			else:
				tag.to -= 1
		elif index + 1 < tag.from:
			tag.from -= 1
			tag.to -= 1
	var current_frame := mini(project.current_frame, project.frames.size() - 2)
	project.undo_redo.create_action("Remove Frame")
	project.undo_redo.add_do_method(project.remove_frames.bind(PackedInt32Array([index])))
	project.undo_redo.add_undo_method(project.add_frames.bind([frame], PackedInt32Array([index])))
	project.undo_redo.add_do_property(project, "animation_tags", new_animation_tags)
	project.undo_redo.add_undo_property(project, "animation_tags", project.animation_tags)
	project.undo_redo.add_do_method(project.change_cel.bind(current_frame))
	project.undo_redo.add_undo_method(project.change_cel.bind(project.current_frame))
	project.undo_redo.add_do_method(Global.undo_or_redo.bind(false))
	project.undo_redo.add_undo_method(Global.undo_or_redo.bind(true))
	project.undo_redo.commit_action()
	return _op_ok(_op_status())


## Adds an empty PixelLayer above [param index] (default the current layer).
## The action mirrors the timeline's own Add Layer button.
func _op_add_layer(args: Dictionary) -> Dictionary:
	var project := Global.current_project
	var index: Variant = _int_arg(args, "index", project.current_layer)
	if index == null or index < 0 or index >= project.layers.size():
		return _op_error("layer index out of range: %s" % str(args.get("index")))
	var layer := PixelLayer.new(project)
	if args.get("name") != null:
		var layer_name := str(args.name).strip_edges()
		if not layer_name.is_empty():
			layer.name = layer_name
	layer.parent = project.layers[index].parent
	var cels := []
	for i in project.frames.size():
		cels.append(layer.new_empty_cel())
	var insert: int = index + 1
	project.undo_redo.create_action("Add Layer")
	project.undo_redo.add_do_method(project.add_layers.bind([layer], [insert], [cels]))
	project.undo_redo.add_undo_method(project.remove_layers.bind([insert]))
	project.undo_redo.add_do_method(project.change_cel.bind(-1, insert))
	project.undo_redo.add_undo_method(project.change_cel.bind(-1, project.current_layer))
	project.undo_redo.add_do_method(Global.undo_or_redo.bind(false))
	project.undo_redo.add_undo_method(Global.undo_or_redo.bind(true))
	project.undo_redo.commit_action()
	return _op_ok(_op_status())


## Removes [param index] (default the current layer) and its group children.
## The action mirrors the timeline's own Remove Layer button.
func _op_remove_layer(args: Dictionary) -> Dictionary:
	var project := Global.current_project
	if project.layers.size() <= 1:
		return _op_error("cannot remove the last layer")
	var index: Variant = _int_arg(args, "index", project.current_layer)
	if index == null or index < 0 or index >= project.layers.size():
		return _op_error("layer index out of range: %s" % str(args.get("index")))
	var indices := PackedInt32Array()
	var layer := project.layers[index]
	for child in layer.get_children(true):
		indices.append(child.index)
	indices.append(layer.index)
	indices.sort()
	if indices.size() >= project.layers.size():
		return _op_error("cannot remove every layer")
	var layers: Array[BaseLayer] = []
	var cels := []
	for i in indices:
		layers.append(project.layers[i])
		cels.append([])
		for j in project.frames.size():
			cels[-1].append(project.frames[j].cels[i])
	project.undo_redo.create_action("Remove Layer")
	project.undo_redo.add_do_method(project.remove_layers.bind(indices))
	project.undo_redo.add_undo_method(project.add_layers.bind(layers, indices, cels))
	project.undo_redo.add_do_method(project.change_cel.bind(-1, maxi(indices[0] - 1, 0)))
	project.undo_redo.add_undo_method(project.change_cel.bind(-1, project.current_layer))
	project.undo_redo.add_do_method(Global.undo_or_redo.bind(false))
	project.undo_redo.add_undo_method(Global.undo_or_redo.bind(true))
	project.undo_redo.commit_action()
	return _op_ok(_op_status())


## Makes [param frame] and [param layer] the current cel selection.
func _op_select(args: Dictionary) -> Dictionary:
	var project := Global.current_project
	var frame: Variant = _int_arg(args, "frame", project.current_frame)
	var layer: Variant = _int_arg(args, "layer", project.current_layer)
	if frame == null or frame < 0 or frame >= project.frames.size():
		return _op_error("frame index out of range: %s" % str(args.get("frame")))
	if layer == null or layer < 0 or layer >= project.layers.size():
		return _op_error("layer index out of range: %s" % str(args.get("layer")))
	ExtensionsApi.project.select_cels([[frame, layer]])
	return _op_ok(_op_status())


## The animation as one horizontal framesheet, base64 PNG, the same render
## publish_final sends to GAM.
func _op_export_png() -> Dictionary:
	var project := Global.current_project
	var frame_size := project.size
	var sheet := Image.create(
		frame_size.x * project.frames.size(), frame_size.y, false, Image.FORMAT_RGBA8
	)
	for i in project.frames.size():
		var frame_image := project.new_empty_image()
		DrawingAlgos.blend_layers(frame_image, project.frames[i], Vector2i.ZERO, project)
		sheet.blit_rect(
			frame_image, Rect2i(Vector2i.ZERO, frame_size), Vector2i(i * frame_size.x, 0)
		)
	return _op_ok(
		{
			"mime": "image/png",
			"png": Marshalls.raw_to_base64(sheet.save_png_to_buffer()),
			"width": sheet.get_width(),
			"height": sheet.get_height(),
			"frames": project.frames.size(),
		}
	)

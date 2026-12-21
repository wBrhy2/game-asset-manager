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
var _queue: Array[Dictionary] = []
var _main_ready := false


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

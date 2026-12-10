extends SceneTree

# GAM canary script (M0 build/runtime verification).
# Renders a 64x64 SubViewport with a colored pattern, saves it as the PNG path
# given via `-- --out <path>`, and exits 0 only if the file was written.
# This proves: godot binary + headless invocation + SubViewport GL rendering
# (gl_compatibility under Xvfb) + file output, all inside the container image.

var _out_path := ""
var _vp: SubViewport
var _frame := 0

func _initialize():
	var args := OS.get_cmdline_user_args()
	for i in range(args.size()):
		if args[i] == "--out" and i + 1 < args.size():
			_out_path = args[i + 1]
	if _out_path == "":
		push_error("canary: no --out <path> argument")
		quit(1)
		return

	_vp = SubViewport.new()
	_vp.size = Vector2i(64, 64)
	_vp.render_target_update_mode = SubViewport.UPDATE_ALWAYS
	root.add_child(_vp)

	var base := ColorRect.new()
	base.color = Color(0.10, 0.12, 0.20, 1.0)
	base.size = Vector2(64, 64)
	_vp.add_child(base)

	var block := ColorRect.new()
	block.color = Color(0.90, 0.65, 0.20, 1.0)
	block.position = Vector2(16, 16)
	block.size = Vector2(32, 32)
	_vp.add_child(block)

func _process(_delta) -> bool:
	_frame += 1
	if _frame < 3:
		return false  # SceneTree keeps running; wait for the viewport to render
	var img := _vp.get_texture().get_image()
	if img == null:
		push_error("canary: SubViewport texture is null")
		quit(1)
		return true
	var err := img.save_png(_out_path)
	if err != OK:
		push_error("canary: save_png failed: %d" % err)
		quit(1)
		return true
	print("canary: wrote %s (%dx%d)" % [_out_path, img.get_width(), img.get_height()])
	quit(0)
	return true

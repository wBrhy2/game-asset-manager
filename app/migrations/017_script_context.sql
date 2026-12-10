-- 017_script_context.sql — script targeting + output increment (PLAN §22).
-- Data-only: the built-in 'Godot script' type gets a named-inputs group so
-- scripts can target any library file, base_file copy says library-wide,
-- and the starter default demonstrates the GAM_CTX context file instead of
-- hardcoded library paths.

-- 1. base_file label reflects the widened scope (validation change in code).
UPDATE capability_types
   SET field_schema = jsonb_set(
         field_schema,
         '{3, label}',
         '"Base image (any library file)"'::jsonb),
       updated_at = now()
 WHERE builtin_key = 'godot_script';

-- 2. named inputs: group of {alias, file_ref} resolved by the runner into
--    the ctx JSON (ctx.inputs[alias] = absolute path).
UPDATE capability_types
   SET field_schema = field_schema ||
         '[{"key":"inputs","label":"Named inputs (alias -> file)","type":"group","item_label":"input","fields":[{"key":"alias","label":"Name in ctx.inputs","type":"text","required":true},{"key":"file","label":"File","type":"file_ref","required":true}]}]'::jsonb,
       updated_at = now()
 WHERE builtin_key = 'godot_script';

-- 3. starter script: reads the GAM_CTX context file (names + resolved
--    paths, zero hardcoded layout knowledge), derives from ctx.base when
--    present, else a flat fill. Must render headless as-is.
UPDATE capability_types
   SET field_schema = jsonb_set(field_schema, '{0}',
         (field_schema->0) || jsonb_build_object('default',
           E'extends SceneTree\n'
           '\n'
           '# The runner sets GAM_CTX to a JSON file: tab/subtab/asset names\n'
           '# plus absolute paths for out, final (own asset), base and inputs.\n'
           'func _initialize():\n'
           '\tvar args := OS.get_cmdline_user_args()\n'
           '\tvar out := ""\n'
           '\tfor i in range(args.size()):\n'
           '\t\tif args[i] == "--out":\n'
           '\t\t\tout = args[i+1]\n'
           '\tif out == "":\n'
           '\t\tquit(1); return\n'
           '\tvar data := {}\n'
           '\tvar ctx_path := OS.get_environment("GAM_CTX")\n'
           '\tif ctx_path != "" and FileAccess.file_exists(ctx_path):\n'
           '\t\tdata = JSON.parse_string(FileAccess.get_file_as_string(ctx_path))\n'
           '\tvar img: Image\n'
           '\tvar base = data.get("base", "")\n'
           '\tif base != null and str(base) != "" and FileAccess.file_exists(str(base)):\n'
           '\t\timg = Image.load_from_file(str(base))\n'
           '\t\tfor y in img.get_height():\n'
           '\t\t\tfor x in img.get_width():\n'
           '\t\t\t\tvar p: Color = img.get_pixel(x, y)\n'
           '\t\t\t\timg.set_pixel(x, y, Color(0.85, 0.85, 0.92).lerp(p, 0.8))\n'
           '\telse:\n'
           '\t\timg = Image.create(64, 64, false, Image.FORMAT_RGBA8)\n'
           '\t\timg.fill(Color(0.5, 0.5, 0.5))\n'
           '\timg.save_png(out)\n'
           '\tquit(0)\n')),
       updated_at = now()
 WHERE builtin_key = 'godot_script';

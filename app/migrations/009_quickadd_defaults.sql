-- 009_quickadd_defaults.sql — make empty quick-adds valid (PLAN §15).
-- Capability blocks are added first and filled in later, so the built-in
-- schemas need usable starter values instead of hard-required fields.
-- Builtin types are data rows (005), not schema: this updates data.

-- palette: colors no longer required, empty default
UPDATE capability_types
   SET field_schema = jsonb_set(field_schema, '{0}',
        '{"key":"colors","label":"Colors (#hex list)","type":"text","default":""}'::jsonb),
       updated_at = now()
 WHERE builtin_key = 'palette';

-- sprite strip: starter geometry so the block can exist before the sheet is measured
UPDATE capability_types
   SET field_schema = jsonb_set(jsonb_set(field_schema, '{0}',
        (field_schema->0) || '{"default":1}'::jsonb), '{1}',
        (field_schema->1) || '{"default":{"w":64,"h":64}}'::jsonb),
       updated_at = now()
 WHERE builtin_key = 'sprite_strip';

-- godot script: a minimal working render script as the default
UPDATE capability_types
   SET field_schema = jsonb_set(field_schema, '{0}',
        (field_schema->0) || jsonb_build_object('default',
          E'extends SceneTree\n\nfunc _initialize():\n\tvar args := OS.get_cmdline_user_args()\n\tvar out := ""\n\tfor i in range(args.size()):\n\t\tif args[i] == "--out":\n\t\t\tout = args[i+1]\n\tif out == "":\n\t\tquit(1); return\n\tvar img := Image.create(64, 64, false, Image.FORMAT_RGBA8)\n\timg.fill(Color(0.5, 0.5, 0.5))\n\timg.save_png(out)\n\tquit(0)\n')),
       updated_at = now()
 WHERE builtin_key = 'godot_script';

-- tags: empty list default so quick-adds validate
UPDATE capability_types
   SET field_schema = jsonb_set(field_schema, '{0}',
        (field_schema->0) || '{"default":[]}'::jsonb),
       updated_at = now()
 WHERE builtin_key = 'tags';

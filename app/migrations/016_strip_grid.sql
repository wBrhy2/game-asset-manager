-- 016_strip_grid.sql — animation viewer increment (PLAN §20): the built-in
-- Sprite strip schema gains an explicit Rows field and a strip-level Loop
-- checkbox. Data-only (the builtin field_schema row, same pattern as 009/015):
-- existing instances keep their payloads — absent keys read as the declared
-- defaults, and every create/PATCH runs apply_defaults so new writes carry
-- rows/loop from then on.
UPDATE capability_types
   SET field_schema = '[
     {"key":"frame_count","label":"Frames","type":"int","min":1,"required":true,"default":1},
     {"key":"frame_size","label":"Frame size","type":"size","required":true,"default":{"w":64,"h":64}},
     {"key":"offset_x","label":"Sheet offset X","type":"int","default":0},
     {"key":"offset_y","label":"Sheet offset Y","type":"int","default":0},
     {"key":"pad_x","label":"Frame padding X","type":"int","default":0},
     {"key":"pad_y","label":"Frame padding Y","type":"int","default":0},
     {"key":"frames_per_row","label":"Frames per row (0=single)","type":"int","default":0},
     {"key":"rows","label":"Rows (0=auto)","type":"int","default":0},
     {"key":"standby_frame","label":"Standby frame","type":"int","default":0},
     {"key":"loop","label":"Loop","type":"bool","default":true},
     {"key":"play_direction","label":"Play direction","type":"vocab","vocab":"play_direction","default":"none"}
   ]'::jsonb,
   updated_at = now()
 WHERE builtin_key = 'sprite_strip';

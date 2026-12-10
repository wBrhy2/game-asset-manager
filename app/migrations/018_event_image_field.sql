-- 018_event_image_field.sql — flow segments can target a library image
-- (PLAN §22). Data-only: rebuilds the Event builtin field_schema exactly
-- like 014, but with an 'image' file_ref subfield at every nesting level.
-- Optional field: existing payloads (no image key) stay valid; the shapes
-- differ only by the added key.
--
-- UI: the flow row renders the searchable picker when the group schema
-- declares image+file_ref; leaf chips show the file name. Export resolves
-- refs to {ref: "tab/subtab/asset", role, file}; mirrors carry
-- {file_path}. See refs.py.

DO $$
DECLARE
    base   jsonb;
    lvl    jsonb;
    childf jsonb;
    i int;
BEGIN
    base := '[
      {"key":"kind","label":"Kind","type":"vocab","vocab":"event_segment_kind"},
      {"key":"text","label":"Text","type":"long"},
      {"key":"image","label":"Image","type":"file_ref"},
      {"key":"param","label":"Parameter","type":"text"},
      {"key":"amount","label":"Amount","type":"int"},
      {"key":"weight","label":"Weight","type":"int"}]'::jsonb;
    lvl := base;
    FOR i IN 1..3 LOOP
        childf := '{"key":"children","label":"Children","type":"group","item_label":"segment"}'::jsonb
                  || jsonb_build_object('fields', lvl);
        lvl := base || jsonb_build_array(childf);
    END LOOP;
    UPDATE capability_types
       SET field_schema = jsonb_build_array(
             '{"key":"segments","label":"Flow","type":"group","item_label":"segment"}'::jsonb
             || jsonb_build_object('fields', lvl)),
           updated_at = now()
     WHERE builtin_key = 'event';
END $$;

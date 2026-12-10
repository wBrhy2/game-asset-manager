-- 014_event_flow_schema_fix.sql — repair the Event flow schema built by 013.
-- 013's build loop APPENDED a second children field per iteration
-- (duplicate key children); the intent was to wrap. Correct build: each
-- iteration rebuilds from the base list so every level has exactly one
-- children field, nesting 4 deep with a childless innermost level.
-- Additive per the frozen-migrations rule; idempotent on fresh databases.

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

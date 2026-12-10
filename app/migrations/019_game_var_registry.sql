-- 019_game_var_registry.sql - effect/gate variables become registered values
-- (PLAN §24). The user's complaint: a var typed into one effect never
-- appeared for the next one. Root cause: param was free text inside the
-- payload JSONB - no row, no key, nothing to list. Fix: reuse the existing
-- registry primitive, vocab_entries (small key+value rows, UNIQUE (vocab,
-- value), one validation path), under the namespace game_var. Data-only.
--
--   (a) seed game_var from every param value already used in flow payloads,
--       so existing assets keep saving after the schema flip;
--   (b) rebuild the Event builtin field_schema (exactly like 018) with
--       param -> {"type":"vocab","vocab":"game_var"} and restore the
--       weight default (100) that the 013 rewrite dropped (PLAN §24 fix F2).

-- (a) seed: recursive jsonpath collects param strings at any nesting depth
-- of the flow payloads (only types whose schema declares the flow engine).
INSERT INTO vocab_entries (vocab, value, is_builtin)
SELECT DISTINCT 'game_var', j #>> '{}', false
  FROM capability_types ct
  JOIN capability_values cv ON cv.type_id = ct.id
  CROSS JOIN LATERAL jsonb_path_query(cv.payload, '$.**."param"') j
 WHERE ct.field_schema::text LIKE '%event_segment_kind%'
   AND jsonb_typeof(j) = 'string'
   AND COALESCE(j #>> '{}', '') <> ''
ON CONFLICT (vocab, value) DO NOTHING;

-- (b) Event schema rewrite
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
      {"key":"param","label":"Variable","type":"vocab","vocab":"game_var"},
      {"key":"amount","label":"Amount","type":"int"},
      {"key":"weight","label":"Weight","type":"int","default":100}]'::jsonb;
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

-- 013_event_flow.sql — Event v2 (approved plan): the fixed
-- summary/requirements/choices tree becomes ONE homogeneous flow: every
-- segment is a row {kind, text, param, amount, weight, children}, kinds come
-- from an open vocab (mint a kind -> you get a button), prose is a leading
-- text segment, nesting is 4 deep (choice -> outcome -> choice -> outcome...).
-- Data-only: the recursive group engine (capschema + gam_validate_fields)
-- already validates any depth. Also converts legacy 010-shape payloads.

-- ---- 1. segment kind vocabulary -------------------------------------------
INSERT INTO vocab_entries (vocab, value, is_builtin) VALUES
 ('event_segment_kind', 'text', true),
 ('event_segment_kind', 'requirement', true),
 ('event_segment_kind', 'choice', true),
 ('event_segment_kind', 'outcome', true),
 ('event_segment_kind', 'consequence', true)
ON CONFLICT (vocab, value) DO NOTHING;

-- ---- 2. rebuilt field_schema (4 levels, innermost has no children) --------
DO $$
DECLARE
    base  jsonb;
    lvl   jsonb;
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
        lvl := lvl || jsonb_build_array(childf);
    END LOOP;
    UPDATE capability_types
       SET field_schema = jsonb_build_array(
             '{"key":"segments","label":"Flow","type":"group","item_label":"segment"}'::jsonb
             || jsonb_build_object('fields', lvl)),
           updated_at = now()
     WHERE builtin_key = 'event';
END $$;

-- ---- 3. legacy payload converter (010 shape -> flow rows) -----------------
-- Kept as a function (small, pure) so the test suite can prove the mapping.
-- Old requirement/consequence leaves {kind,param,amount} map their old "kind"
-- into the new param slot and old "param" into text; everything else is a
-- direct move. Unknown/already-converted payloads pass through untouched.
CREATE OR REPLACE FUNCTION gam_convert_event_payload(p jsonb) RETURNS jsonb AS $$
DECLARE
    res  jsonb := '[]'::jsonb;
    r    jsonb;
    c    jsonb;
    kids jsonb;
BEGIN
    IF p IS NULL OR jsonb_typeof(p) <> 'object' THEN
        RETURN NULL;
    END IF;
    IF p ? 'segments' OR NOT (p ? 'choices' OR p ? 'summary' OR p ? 'requirements') THEN
        RETURN p;  -- already flow, or nothing recognizable
    END IF;

    IF jsonb_typeof(p->'summary') = 'string' AND p->>'summary' <> '' THEN
        res := res || jsonb_build_array(
            jsonb_build_object('kind', 'text', 'text', p->>'summary'));
    END IF;
    IF jsonb_typeof(p->'requirements') = 'array' THEN
        FOR r IN SELECT * FROM jsonb_array_elements(p->'requirements') LOOP
            res := res || jsonb_build_array(jsonb_build_object(
                'kind', 'requirement',
                'param', COALESCE(r->>'kind', ''),
                'text', COALESCE(r->>'param', ''),
                'amount', r->'amount'));
        END LOOP;
    END IF;
    IF jsonb_typeof(p->'choices') = 'array' THEN
        FOR c IN SELECT * FROM jsonb_array_elements(p->'choices') LOOP
            kids := '[]'::jsonb;
            IF jsonb_typeof(c->'requirements') = 'array' THEN
                FOR r IN SELECT * FROM jsonb_array_elements(c->'requirements') LOOP
                    kids := kids || jsonb_build_array(jsonb_build_object(
                        'kind', 'requirement',
                        'param', COALESCE(r->>'kind', ''),
                        'text', COALESCE(r->>'param', ''),
                        'amount', r->'amount'));
                END LOOP;
            END IF;
            IF jsonb_typeof(c->'outcomes') = 'array' THEN
                FOR r IN SELECT * FROM jsonb_array_elements(c->'outcomes') LOOP
                    kids := kids || jsonb_build_array(jsonb_build_object(
                        'kind', 'outcome',
                        'text', COALESCE(r->>'label', ''),
                        'weight', r->'weight',
                        'children',
                            CASE WHEN jsonb_typeof(r->'consequences') = 'array' THEN
                                (SELECT COALESCE(jsonb_agg(jsonb_build_object(
                                        'kind', 'consequence',
                                        'param', COALESCE(cn->>'kind', ''),
                                        'text', COALESCE(cn->>'param', ''),
                                        'amount', cn->'amount') ORDER BY ord), '[]'::jsonb)
                                 FROM jsonb_array_elements(r->'consequences')
                                      WITH ORDINALITY AS t(cn, ord))
                            ELSE '[]'::jsonb END));
                END LOOP;
            END IF;
            res := res || jsonb_build_array(jsonb_build_object(
                'kind', 'choice',
                'text', COALESCE(c->>'text', ''),
                'children', kids));
        END LOOP;
    END IF;
    RETURN jsonb_build_object('segments', res);
END;
$$ LANGUAGE plpgsql;

UPDATE capability_values
   SET payload = gam_convert_event_payload(payload), updated_at = now()
 WHERE type_id = (SELECT id FROM capability_types WHERE builtin_key = 'event')
   AND payload IS DISTINCT FROM gam_convert_event_payload(payload);

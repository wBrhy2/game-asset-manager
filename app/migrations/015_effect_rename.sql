-- 015_effect_rename.sql — segment kind 'consequence' becomes 'effect'
-- (PLAN §19). The effect row is where the game's variables actually change;
-- the old kind name collided in the editor with the outcome row's generic
-- param box. Data-only change: the homogeneous field_schema carries no kind
-- literals, so capschema, the DB trigger, capxml, and the exporter are
-- untouched.
--   (a) event_segment_kind vocab: consequence -> effect (builtin flag kept);
--   (b) stored Event payloads: recursive kind rewrite at every depth;
--   (c) the legacy converter is redefined to emit 'effect' from the start.

-- ---- (a) segment kind vocabulary -------------------------------------------
-- A hand-minted 'effect' entry would collide with the unique pair during the
-- rename; drop the non-builtin placeholder (payloads are rewritten in (b), so
-- no kind value is lost).
DELETE FROM vocab_entries
 WHERE vocab = 'event_segment_kind' AND value = 'effect' AND NOT is_builtin;

UPDATE vocab_entries
   SET value = 'effect'
 WHERE vocab = 'event_segment_kind' AND value = 'consequence';

-- ---- (b) payload rewrite ----------------------------------------------------
-- Kept as a pure function (unit-tested) in the style of the 013 converter.
CREATE OR REPLACE FUNCTION gam_rename_segment_kind(segs jsonb)
RETURNS jsonb AS $$
DECLARE
    s    jsonb;
    out  jsonb := '[]'::jsonb;
BEGIN
    IF jsonb_typeof(segs) <> 'array' THEN
        RETURN COALESCE(segs, '[]'::jsonb);
    END IF;
    FOR s IN SELECT * FROM jsonb_array_elements(segs) LOOP
        IF jsonb_typeof(s) = 'object' THEN
            IF s->>'kind' = 'consequence' THEN
                s := jsonb_set(s, '{kind}', '"effect"'::jsonb);
            END IF;
            IF jsonb_typeof(s->'children') = 'array' THEN
                s := jsonb_set(s, '{children}',
                               gam_rename_segment_kind(s->'children'));
            END IF;
        END IF;
        out := out || jsonb_build_array(s);
    END LOOP;
    RETURN out;
END $$ LANGUAGE plpgsql;

UPDATE capability_values
   SET payload = jsonb_set(payload, '{segments}',
                           gam_rename_segment_kind(payload->'segments')),
       updated_at = now()
 WHERE type_id = (SELECT id FROM capability_types WHERE builtin_key = 'event')
   AND jsonb_typeof(payload) = 'object'
   AND jsonb_typeof(payload->'segments') = 'array'
   AND payload IS DISTINCT FROM
       jsonb_set(payload, '{segments}',
                 gam_rename_segment_kind(payload->'segments'));

-- ---- (c) legacy converter: same body as 013, 'consequence' -> 'effect' ------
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
                                        'kind', 'effect',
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

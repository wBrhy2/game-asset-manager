-- 022_event_targets.sql — flow segments can point at library objects
-- (docs/PLAN.md §30): a tab, subtab or asset. Effects/gates gain a
-- "target" locator so an event can say "set NPC 1's variable active to
-- true" with the REAL asset name carried through renames and exports.
--
-- Wire shape (capschema type obj_ref): exactly one key
--   {"obj_id": "<uuid>"}          - DB payload truth (any of the three
--                                   tables; kind is resolved by lookup,
--                                   ids are uuid PKs so a probe is exact)
--   {"obj_path": "Tab"}           - mirror/export locator forms (uuid-free
--                                   §4.12 rule; accepted by schema-only
--                                   validation, resolved by rebuild)
-- depth 1 = tab, 2 = subtab, 3 = asset (names never contain "/").
--
--   (a) Event field_schema: 020(d)'s rebuild block with a target obj_ref
--       subfield at every nesting level (optional - existing payloads
--       without the key stay valid, the 018 image precedent);
--   (b) the shape trigger gains obj_ref in the object branch (020 body,
--       verbatim, one tuple widened; all other branches byte-identical).

-- (b) shape backstop: gam_validate_fields + obj_ref
CREATE OR REPLACE FUNCTION gam_validate_fields(schema jsonb, val jsonb) RETURNS void AS $$
DECLARE
    field  jsonb;
    k      text;
    t      text;
    v      jsonb;
    el     jsonb;
BEGIN
    IF val IS NULL OR jsonb_typeof(val) <> 'object' THEN
        RETURN;
    END IF;
    FOR k IN SELECT jsonb_object_keys(val) LOOP
        IF NOT EXISTS (SELECT 1 FROM jsonb_array_elements(schema) f
                       WHERE f->>'key' = k) THEN
            RAISE EXCEPTION 'GAM_PAYLOAD unknown field %', k;
        END IF;
    END LOOP;
    FOR field IN SELECT * FROM jsonb_array_elements(schema) LOOP
        k := field->>'key';
        t := COALESCE(field->>'type', 'text');
        v := val -> k;
        IF v IS NULL OR v = 'null'::jsonb THEN
            IF COALESCE(field->>'required', 'false') = 'true' THEN
                RAISE EXCEPTION 'GAM_PAYLOAD missing required field %', k;
            END IF;
        ELSIF t IN ('int','num') AND jsonb_typeof(v) <> 'number' THEN
            RAISE EXCEPTION 'GAM_PAYLOAD field % must be a number', k;
        ELSIF t = 'bool' AND jsonb_typeof(v) <> 'boolean' THEN
            RAISE EXCEPTION 'GAM_PAYLOAD field % must be a boolean', k;
        ELSIF t = 'scalar' AND jsonb_typeof(v) NOT IN ('number','string','boolean') THEN
            RAISE EXCEPTION 'GAM_PAYLOAD field % must be a scalar', k;
        ELSIF t IN ('text','long','vocab') AND jsonb_typeof(v) <> 'string' THEN
            RAISE EXCEPTION 'GAM_PAYLOAD field % must be a string', k;
        ELSIF t IN ('tags','color','group') AND jsonb_typeof(v) <> 'array' THEN
            RAISE EXCEPTION 'GAM_PAYLOAD field % must be an array', k;
        ELSIF t IN ('size','file_ref','obj_ref') AND jsonb_typeof(v) <> 'object' THEN
            RAISE EXCEPTION 'GAM_PAYLOAD field % must be an object', k;
        ELSIF t = 'range' AND jsonb_typeof(v) NOT IN ('number','array') THEN
            RAISE EXCEPTION 'GAM_PAYLOAD field % must be a number or range', k;
        END IF;
        IF t = 'group' AND jsonb_typeof(v) = 'array' THEN
            FOR el IN SELECT jsonb_array_elements(v) LOOP
                IF jsonb_typeof(el) <> 'object' THEN
                    RAISE EXCEPTION 'GAM_PAYLOAD group % items must be objects', k;
                END IF;
                PERFORM gam_validate_fields(COALESCE(field->'fields', '[]'::jsonb), el);
            END LOOP;
        END IF;
    END LOOP;
END;
$$ LANGUAGE plpgsql;

-- (a) Event schema rebuild: 020(d)'s block + target after image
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
      {"key":"target","label":"Target","type":"obj_ref"},
      {"key":"param","label":"Variable","type":"vocab","vocab":"game_var"},
      {"key":"amount","label":"Amount","type":"scalar"},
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

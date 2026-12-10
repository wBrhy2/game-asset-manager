-- 010_events_and_kind_visibility.sql — capability UX batch (PLAN §15):
--  (a) shows_on: per capability type, which subtab kinds it appears in
--      (UI visibility only — the API still lets any asset take any cap:
--      kinds govern defaults, not walls, §14.2);
--  (b) recursive 'group' field type validation (trigger now recurses);
--  (c) seeded built-in "Event" capability for text/structured subtabs with
--      the choices -> outcomes -> consequences + requirements plumbing.

ALTER TABLE capability_types
    ADD COLUMN IF NOT EXISTS shows_on jsonb NOT NULL DEFAULT '["image","text","structured"]'::jsonb;

-- art-pipeline builtins: image subtabs only (text assets never see strip/palette/script)
UPDATE capability_types SET shows_on = '["image"]'::jsonb
 WHERE builtin_key IN ('sprite_strip', 'animation_clip', 'palette', 'godot_script');
-- text_body / tags stay everywhere

-- animation_clip.frames was required with no starter value; quick-add needs a default
UPDATE capability_types
   SET field_schema = jsonb_set(field_schema, '{2}',
        (field_schema->2) || '{"default":1}'::jsonb)
 WHERE builtin_key = 'animation_clip';

-- ---- recursive payload validator (group = array of objects) --------------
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
        ELSIF t IN ('text','long','vocab') AND jsonb_typeof(v) <> 'string' THEN
            RAISE EXCEPTION 'GAM_PAYLOAD field % must be a string', k;
        ELSIF t IN ('tags','color','group') AND jsonb_typeof(v) <> 'array' THEN
            RAISE EXCEPTION 'GAM_PAYLOAD field % must be an array', k;
        ELSIF t IN ('size','file_ref') AND jsonb_typeof(v) <> 'object' THEN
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

CREATE OR REPLACE FUNCTION gam_validate_capability_payload() RETURNS trigger AS $$
DECLARE
    schema jsonb;
BEGIN
    SELECT ct.field_schema INTO schema
      FROM capability_types ct WHERE ct.id = NEW.type_id;
    IF schema IS NULL THEN
        RAISE EXCEPTION 'GAM_PAYLOAD capability type % missing', NEW.type_id;
    END IF;
    IF jsonb_typeof(NEW.payload) <> 'object' THEN
        RAISE EXCEPTION 'GAM_PAYLOAD payload must be an object';
    END IF;
    PERFORM gam_validate_fields(schema, NEW.payload);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- ---- seeded Event capability (group fields nest 3 deep) -------------------
INSERT INTO capability_types (name, is_builtin, cardinality, shows_on, output_kind, builtin_key, field_schema)
VALUES (
    'Event', true, 'one', '["text","structured"]'::jsonb, 'json', 'event',
    '[
      {"key":"summary","label":"Summary","type":"text"},
      {"key":"requirements","label":"Requirements","type":"group","item_label":"requirement",
       "fields":[{"key":"kind","label":"Kind","type":"text"},
                 {"key":"param","label":"Parameter","type":"text"},
                 {"key":"amount","label":"Amount","type":"int"}]},
      {"key":"choices","label":"Choices","type":"group","item_label":"choice",
       "fields":[{"key":"text","label":"Choice text","type":"text"},
                 {"key":"requirements","label":"Requirements","type":"group","item_label":"requirement",
                  "fields":[{"key":"kind","label":"Kind","type":"text"},
                            {"key":"param","label":"Parameter","type":"text"},
                            {"key":"amount","label":"Amount","type":"int"}]},
                 {"key":"outcomes","label":"Outcomes","type":"group","item_label":"outcome",
                  "fields":[{"key":"label","label":"Outcome","type":"text"},
                            {"key":"weight","label":"Weight","type":"int","default":100},
                            {"key":"consequences","label":"Consequences","type":"group",
                             "item_label":"consequence",
                             "fields":[{"key":"kind","label":"Kind","type":"text"},
                                       {"key":"param","label":"Parameter","type":"text"},
                                       {"key":"amount","label":"Amount","type":"int"}]}]}]}
    ]'::jsonb
);

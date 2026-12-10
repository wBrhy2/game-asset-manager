-- 005_capabilities.sql — the "+" engine (docs/PLAN.md §4.5–4.8).
-- Capability TYPES are data rows: seeded built-ins are ordinary editable rows
-- flagged is_builtin (delete-protected at the API layer). Instances are one
-- (asset, type, label) row each; the payload is validated by the Python schema
-- engine (app/gam/capschema.py) as authoritative, and this trigger is the
-- hand-SQL backstop for shape/required/unknown-key violations.

CREATE TABLE capability_types (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name             text NOT NULL CHECK (name !~ '[[:cntrl:]]'),
    is_builtin       boolean NOT NULL DEFAULT false,
    owner_subtab_id  uuid REFERENCES subtabs(id) ON DELETE CASCADE,
    cardinality      text NOT NULL CHECK (cardinality IN ('one','many')),
    field_schema     jsonb NOT NULL DEFAULT '[]'::jsonb,
    output_kind      text CHECK (output_kind IN ('image','json')),
    runner           text CHECK (runner IN ('godot','pil')),
    builtin_key      text UNIQUE,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX capability_types_name_uq ON capability_types (lower(name));
CREATE UNIQUE INDEX capability_types_owned_uq ON capability_types (owner_subtab_id, lower(name));
CREATE INDEX capability_types_owner ON capability_types (owner_subtab_id);

CREATE TABLE capability_values (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    asset_id    uuid NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    type_id     uuid NOT NULL REFERENCES capability_types(id) ON DELETE RESTRICT,
    label       text NOT NULL DEFAULT '',
    payload     jsonb NOT NULL DEFAULT '{}'::jsonb,
    sort_order  integer NOT NULL DEFAULT 1000,
    approved    boolean NOT NULL DEFAULT false,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (asset_id, type_id, label)
);
CREATE INDEX capability_values_asset ON capability_values (asset_id);

CREATE TABLE vocab_entries (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    vocab       text NOT NULL,
    value       text NOT NULL,
    is_builtin  boolean NOT NULL DEFAULT false,
    UNIQUE (vocab, value)
);

CREATE FUNCTION gam_validate_capability_payload() RETURNS trigger AS $$
DECLARE
    schema jsonb;
    field  jsonb;
    k      text;
    t      text;
    val    jsonb;
BEGIN
    SELECT ct.field_schema INTO schema
      FROM capability_types ct WHERE ct.id = NEW.type_id;
    IF schema IS NULL THEN
        RAISE EXCEPTION 'GAM_PAYLOAD capability type % missing', NEW.type_id;
    END IF;
    IF jsonb_typeof(NEW.payload) <> 'object' THEN
        RAISE EXCEPTION 'GAM_PAYLOAD payload must be an object';
    END IF;
    FOR k IN SELECT jsonb_object_keys(NEW.payload) LOOP
        IF NOT EXISTS (SELECT 1 FROM jsonb_array_elements(schema) f
                       WHERE f->>'key' = k) THEN
            RAISE EXCEPTION 'GAM_PAYLOAD unknown field %', k;
        END IF;
    END LOOP;
    FOR field IN SELECT * FROM jsonb_array_elements(schema) LOOP
        k := field->>'key';
        t := COALESCE(field->>'type', 'text');
        val := NEW.payload -> k;
        IF val IS NULL OR val = 'null'::jsonb THEN
            IF COALESCE(field->>'required', 'false') = 'true' THEN
                RAISE EXCEPTION 'GAM_PAYLOAD missing required field %', k;
            END IF;
        ELSIF t IN ('int','num') AND jsonb_typeof(val) <> 'number' THEN
            RAISE EXCEPTION 'GAM_PAYLOAD field % must be a number', k;
        ELSIF t = 'bool' AND jsonb_typeof(val) <> 'boolean' THEN
            RAISE EXCEPTION 'GAM_PAYLOAD field % must be a boolean', k;
        ELSIF t IN ('text','long','vocab') AND jsonb_typeof(val) <> 'string' THEN
            RAISE EXCEPTION 'GAM_PAYLOAD field % must be a string', k;
        ELSIF t IN ('tags','color') AND jsonb_typeof(val) <> 'array' THEN
            RAISE EXCEPTION 'GAM_PAYLOAD field % must be an array', k;
        ELSIF t IN ('size','file_ref') AND jsonb_typeof(val) <> 'object' THEN
            RAISE EXCEPTION 'GAM_PAYLOAD field % must be an object', k;
        ELSIF t = 'range' AND jsonb_typeof(val) NOT IN ('number','array') THEN
            RAISE EXCEPTION 'GAM_PAYLOAD field % must be a number or range', k;
        END IF;
    END LOOP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER capability_payload_validate
    BEFORE INSERT OR UPDATE ON capability_values
    FOR EACH ROW EXECUTE FUNCTION gam_validate_capability_payload();

-- ---- seeded built-ins (ordinary rows; editable, delete-protected by API) ----
INSERT INTO capability_types (name, is_builtin, cardinality, field_schema, output_kind, runner, builtin_key) VALUES
 ('Text body',      true, 'one',  '[{"key":"body","label":"Body","type":"long"},{"key":"format","label":"Format","type":"vocab","vocab":"text_format","default":"markdown"}]'::jsonb, 'json', null, 'text_body'),
 ('Godot script',   true, 'one',  '[{"key":"script","label":"GDScript","type":"long","required":true},{"key":"output_size","label":"Output size","type":"size"},{"key":"timeout","label":"Timeout (s)","type":"int","min":5,"max":600,"default":120},{"key":"base_file","label":"Derive from (file)","type":"file_ref"}]'::jsonb, 'image', 'godot', 'godot_script'),
 ('Sprite strip',   true, 'one',  '[{"key":"frame_count","label":"Frames","type":"int","min":1,"required":true},{"key":"frame_size","label":"Frame size","type":"size","required":true},{"key":"offset_x","label":"Sheet offset X","type":"int","default":0},{"key":"offset_y","label":"Sheet offset Y","type":"int","default":0},{"key":"pad_x","label":"Frame padding X","type":"int","default":0},{"key":"pad_y","label":"Frame padding Y","type":"int","default":0},{"key":"frames_per_row","label":"Frames per row (0=single)","type":"int","default":0},{"key":"standby_frame","label":"Standby frame","type":"int","default":0},{"key":"play_direction","label":"Play direction","type":"vocab","vocab":"play_direction","default":"none"}]'::jsonb, 'json', null, 'sprite_strip'),
 ('Animation clip', true, 'many', '[{"key":"start_col","label":"Start col","type":"int","default":0},{"key":"start_row","label":"Start row","type":"int","default":0},{"key":"frame_count","label":"Frames","type":"int","min":1,"required":true},{"key":"duration","label":"Duration (s/frame)","type":"num","min":0,"default":0.25},{"key":"loop","label":"Loop","type":"bool","default":true},{"key":"direction","label":"Direction","type":"vocab","vocab":"play_direction","default":"none"}]'::jsonb, 'json', null, 'animation_clip'),
 ('Palette',        true, 'one',  '[{"key":"colors","label":"Colors (#hex list)","type":"text","required":true}]'::jsonb, 'json', null, 'palette'),
 ('Tags',           true, 'one',  '[{"key":"values","label":"Tags","type":"tags","vocab":"tags"}]'::jsonb, 'json', null, 'tags');

INSERT INTO vocab_entries (vocab, value, is_builtin) VALUES
 ('play_direction', 'none', true),
 ('play_direction', 'horizontal', true),
 ('play_direction', 'vertical', true),
 ('text_format', 'markdown', true),
 ('text_format', 'plain', true);

-- 020_var_types.sql - typed game variables (PLAN §25): a registered game_var
-- gains a value kind (int | string | bool), so an effect/gate amount is
-- checked against the variable it moves, not just against the field schema.
-- The Event builtin's amount field becomes the new "scalar" type (number,
-- text or true/false): capschema validates the shape, the typed-var hook in
-- vocabs.py enforces the match, and the trigger below backstops hand SQL.
--
--   (a) vocab_entry_types: one optional row per typed entry (absence reads
--       as int, the pre-§25 behaviour);
--   (b) backfill: every existing game_var row was seeded by 019 from
--       payloads whose amounts were int-validated - make that explicit;
--   (c) the trigger function gains the scalar branch. 010's CREATE OR
--       REPLACE is still the current definition (no later migration touched
--       gam_validate_fields), so this is a full replace-copy of it with one
--       ELSIF added; all other branches are kept byte-identical;
--   (d) Event field_schema: exactly 019's rebuild block with
--       amount -> {"type":"scalar"} (param stays vocab game_var, the weight
--       default 100 from 019 is kept).

-- (a) the per-entry type table
CREATE TABLE IF NOT EXISTS vocab_entry_types (
    entry_id uuid PRIMARY KEY REFERENCES vocab_entries(id) ON DELETE CASCADE,
    kind     text NOT NULL CHECK (kind IN ('int','string','bool'))
);

-- (b) backfill: existing game vars are integer variables by construction
INSERT INTO vocab_entry_types (entry_id, kind)
SELECT id, 'int' FROM vocab_entries WHERE vocab = 'game_var'
ON CONFLICT (entry_id) DO NOTHING;

-- (c) shape backstop: gam_validate_fields + the scalar branch (010 body,
-- verbatim, plus one ELSIF after bool)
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

-- (d) Event schema rebuild: 019's block, amount flipped int -> scalar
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

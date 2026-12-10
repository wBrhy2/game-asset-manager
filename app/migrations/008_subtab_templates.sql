-- 008_subtab_templates.sql — saved subtab structures (fields/templates plan).
-- A template captures kind + field schema only; applying it happens at
-- subtab creation and never mutates existing subtabs. Names are not export
-- filenames, but keep the same case-insensitive uniqueness hygiene.

CREATE TABLE subtab_templates (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name         text NOT NULL CHECK (name !~ '[[:cntrl:]]'),
    kind         text NOT NULL CHECK (kind IN ('image','text','structured')),
    field_schema jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX subtab_templates_name_uq ON subtab_templates (lower(name));

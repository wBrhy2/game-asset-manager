-- 002_core.sql — catalog core: tabs / subtabs / assets (docs/PLAN.md §4.1–4.3).
-- Identity rules: immutable uuid ids, typed names double as export filenames,
-- case-insensitive uniqueness per scope, explicit ON DELETE on every FK.
-- The CHECK regexes are a backstop; the authoritative validator is
-- app/gam/validation.py (same rules served to the client via /api/meta).

CREATE TABLE tabs (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text NOT NULL CHECK (name ~ '^[\p{L}\p{N}][^/\\:*?"<>|]*$'::text),
    kind        text NOT NULL CHECK (kind IN ('image','text','structured')),
    sort_order  integer NOT NULL,
    notes       text NOT NULL DEFAULT '',
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX tabs_name_uq ON tabs (lower(name));

CREATE TABLE subtabs (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tab_id      uuid NOT NULL REFERENCES tabs(id) ON DELETE CASCADE,
    name        text NOT NULL CHECK (name ~ '^[\p{L}\p{N}][^/\\:*?"<>|]*$'::text),
    kind        text NOT NULL CHECK (kind IN ('image','text','structured')),
    display     text NOT NULL DEFAULT 'list' CHECK (display IN ('list','gallery')),
    config      jsonb NOT NULL DEFAULT '{}'::jsonb,
    sort_order  integer NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX subtabs_name_uq ON subtabs (tab_id, lower(name));

CREATE TABLE assets (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    subtab_id   uuid NOT NULL REFERENCES subtabs(id) ON DELETE CASCADE,
    name        text NOT NULL CHECK (name ~ '^[\p{L}\p{N}][^/\\:*?"<>|]*$'::text),
    description text NOT NULL DEFAULT '',
    sort_order  integer NOT NULL,
    target_w    integer CHECK (target_w > 0 AND target_w <= 16384),
    target_h    integer CHECK (target_h > 0 AND target_h <= 16384),
    done        boolean NOT NULL DEFAULT false,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX assets_name_uq ON assets (subtab_id, lower(name));
CREATE INDEX assets_subtab_order ON assets (subtab_id, sort_order);

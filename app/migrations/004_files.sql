-- 004_files.sql — the files table (docs/PLAN.md §4.4).
-- Every image artifact is a row pointing into library/; role governs cardinality:
-- reference = N per asset (the "+" refs), final = exactly 1, preview = regenerable.
-- original_path is the untouched first upload, archived BEFORE any working copy
-- is written (the lightspeed two-copy rule, kept verbatim).

CREATE TABLE files (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    asset_id      uuid NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    role          text NOT NULL CHECK (role IN ('reference','final','preview')),
    ordinal       integer NOT NULL DEFAULT 1,
    path          text NOT NULL UNIQUE,        -- library-relative
    original_path text,                        -- set for 'final' once uploaded
    ext           text NOT NULL,
    width         integer,
    height        integer,
    bytes         bigint,
    sha256        text,
    approved      boolean NOT NULL DEFAULT false,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (asset_id, role, ordinal)
);
CREATE INDEX files_asset ON files (asset_id, role);

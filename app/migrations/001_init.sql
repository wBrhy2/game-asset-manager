-- 001_init.sql — core plumbing only (M0). The catalog tables land in M1.
-- Constitution: never edit this file after release; add the next one.

CREATE TABLE IF NOT EXISTS app_settings (
    key        text PRIMARY KEY,
    value      jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- 041_version_retention.sql - per-asset version retention override (PLAN §68).
-- The global policy lives in app_settings.version_retention; a NULL column
-- inherits it, an object overrides it key by key. The sweep that applies a
-- changed global policy runs as a job, so the kind list grows here too.

ALTER TABLE assets ADD COLUMN version_retention jsonb;

ALTER TABLE jobs DROP CONSTRAINT jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check
    CHECK (kind IN ('godot_render','python_render','pil_process','export',
                    'rebuild','bulk_reset','import','retention_sweep'));

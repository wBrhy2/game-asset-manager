-- 006_jobs.sql — work queue (docs/PLAN.md §4.10) + preview provenance.
-- Claim discipline lifted from the lightspeed gdscript pipeline:
-- FOR UPDATE SKIP LOCKED + 5-minute stale-claim expiry + attempt counter.

CREATE TABLE jobs (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind             text NOT NULL CHECK (kind IN
                       ('godot_render','pil_process','export','rebuild','bulk_reset','import')),
    scope            jsonb NOT NULL DEFAULT '{}'::jsonb,
    payload          jsonb NOT NULL DEFAULT '{}'::jsonb,
    status           text NOT NULL DEFAULT 'queued' CHECK (status IN
                       ('queued','claimed','running','succeeded','failed','cancelled')),
    created_at       timestamptz NOT NULL DEFAULT now(),
    claimed_by       text,
    claimed_at       timestamptz,
    heartbeat_at     timestamptz,
    started_at       timestamptz,
    finished_at      timestamptz,
    attempts         integer NOT NULL DEFAULT 0,
    exit_code        integer,
    log              text,
    result           jsonb,
    cancel_requested boolean NOT NULL DEFAULT false
);
CREATE INDEX jobs_claim ON jobs (status, created_at);

ALTER TABLE files ADD COLUMN source_value_id uuid
    REFERENCES capability_values(id) ON DELETE CASCADE;
CREATE INDEX files_preview_source ON files (source_value_id) WHERE source_value_id IS NOT NULL;

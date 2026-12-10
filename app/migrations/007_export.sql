-- 007_export.sql — export run records (docs/PLAN.md §4.11) + the settings key
-- space for greying rules is already covered by app_settings (001).

CREATE TABLE export_runs (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id      uuid REFERENCES jobs(id) ON DELETE SET NULL,
    scope       jsonb NOT NULL,
    options     jsonb NOT NULL DEFAULT '{}'::jsonb,
    status      text NOT NULL DEFAULT 'running',
    summary     jsonb,
    created_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);

-- 039_users_prefs.sql - per-account preferences (docs/PLAN.md §65).
-- Small namespaced settings that belong to the ACCOUNT, not the server or
-- the browser: today the image editor default (prompt / piskel /
-- pixelorama) that the pencil button consults. Validated in routers/users.py
-- against an allowlist, so the next preference needs no migration.

ALTER TABLE users ADD COLUMN prefs jsonb NOT NULL DEFAULT '{}'::jsonb;

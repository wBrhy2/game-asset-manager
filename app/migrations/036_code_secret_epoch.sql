-- 036: the expiry epoch follows the secret (PLAN §62). A generated secret
-- starts its own 1024-day window, so rotating renews the horizon. Old rows
-- keep NULL and read the key type epoch as before.

ALTER TABLE code_secrets ADD COLUMN epoch date;

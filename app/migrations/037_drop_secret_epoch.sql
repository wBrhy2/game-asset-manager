-- 037: one expiry epoch per key type again (PLAN §63). The 10-character
-- layout spans 718 years, so the per-secret horizon has no purpose. 036 is
-- released and stays in history; this drops its column.

ALTER TABLE code_secrets DROP COLUMN epoch;

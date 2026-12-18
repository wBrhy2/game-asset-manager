-- 035: secret notes and a default secret per key type (PLAN §61).
-- The note says WHY a block exists (old key, holiday special, leaked...);
-- the default is the block the issue flow signs with unless another one is
-- picked. The partial unique index keeps at most one default per key type.

ALTER TABLE code_secrets RENAME COLUMN label TO note;
ALTER TABLE code_secrets ADD COLUMN is_default boolean NOT NULL DEFAULT false;

-- backfill: one default per key type, the first active block, else the oldest
UPDATE code_secrets s SET is_default = true
 WHERE s.id = (SELECT s2.id FROM code_secrets s2
               WHERE s2.key_type_id = s.key_type_id
               ORDER BY s2.active DESC, s2.created_at, s2.id LIMIT 1);

CREATE UNIQUE INDEX code_secrets_one_default
  ON code_secrets (key_type_id) WHERE is_default;

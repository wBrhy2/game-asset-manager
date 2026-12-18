-- 038: the default expiry follows the secret (PLAN §64). Each secret owns
-- its default window now, so a rotated key can change it. Existing rows keep
-- their key type's value before the column goes.

ALTER TABLE code_secrets
  ADD COLUMN default_valid_days int NOT NULL DEFAULT 2
  CHECK (default_valid_days BETWEEN 1 AND 36500);

UPDATE code_secrets s
   SET default_valid_days = k.default_valid_days
  FROM code_key_types k
 WHERE k.id = s.key_type_id;

ALTER TABLE code_key_types DROP COLUMN default_valid_days;

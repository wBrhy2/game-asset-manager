-- 034: redeemable codes (PLAN §61). A key type owns its gifts and secret
-- blocks; the ledger records every issued or imported code. Nothing here
-- touches the asset library, so no manifest mirroring is involved.

CREATE TABLE code_key_types (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL,
  scheme text NOT NULL CHECK (scheme IN ('symmetric', 'toy_ecc', 'rsa_file')),
  epoch date NOT NULL DEFAULT '2026-01-01',
  default_valid_days int NOT NULL DEFAULT 2
    CHECK (default_valid_days BETWEEN 1 AND 36500),
  next_gift_index int NOT NULL DEFAULT 1,
  note text NOT NULL DEFAULT '',
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
-- constitution: per-scope uniqueness is case-insensitive
CREATE UNIQUE INDEX code_key_types_name ON code_key_types (lower(name));

CREATE TABLE code_gifts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  key_type_id uuid NOT NULL REFERENCES code_key_types(id) ON DELETE CASCADE,
  index int NOT NULL CHECK (index BETWEEN 1 AND 1048575),
  label text NOT NULL,
  kind text NOT NULL DEFAULT '',
  value jsonb NOT NULL DEFAULT 'null'::jsonb,
  retired boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (key_type_id, index)
);

CREATE TABLE code_secrets (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  key_type_id uuid NOT NULL REFERENCES code_key_types(id) ON DELETE CASCADE,
  label text NOT NULL DEFAULT '',
  material text NOT NULL,
  public_key text NOT NULL DEFAULT '',
  active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (key_type_id, material)
);

CREATE TABLE code_batches (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  key_type_id uuid NOT NULL REFERENCES code_key_types(id) ON DELETE CASCADE,
  gift_id uuid REFERENCES code_gifts(id) ON DELETE NO ACTION,
  count int NOT NULL DEFAULT 0,
  valid_days int,
  note text NOT NULL DEFAULT '',
  created_by uuid REFERENCES users(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE code_issues (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  key_type_id uuid NOT NULL REFERENCES code_key_types(id) ON DELETE CASCADE,
  batch_id uuid REFERENCES code_batches(id) ON DELETE SET NULL,
  gift_id uuid REFERENCES code_gifts(id) ON DELETE NO ACTION,
  secret_id uuid REFERENCES code_secrets(id) ON DELETE NO ACTION,
  serial bigint,
  code text NOT NULL,
  issued_at timestamptz NOT NULL DEFAULT now(),
  expires_on date NOT NULL,
  note text NOT NULL DEFAULT '',
  burned boolean NOT NULL DEFAULT false,
  imported boolean NOT NULL DEFAULT false,
  UNIQUE (key_type_id, code)
);
CREATE UNIQUE INDEX code_issues_serial ON code_issues (key_type_id, serial)
  WHERE serial IS NOT NULL;
CREATE INDEX code_issues_type ON code_issues (key_type_id, issued_at DESC);

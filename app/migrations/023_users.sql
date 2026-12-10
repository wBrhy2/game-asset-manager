-- 023_users.sql — multi-user accounts with granular permissions
-- (docs/PLAN.md §33). The env GAM_USER/GAM_PASSWORD pair stops being the
-- credential source and becomes the BOOTSTRAP SEED only: on first startup
-- with an empty table the app inserts one admin (perms = '{*}',
-- must_change = true) from those values. The Users screen then owns the
-- account list; changing the env afterwards does nothing to rows.

CREATE TABLE users (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    username    text NOT NULL,
    -- PBKDF2, stdlib: "algo$iterations$salt_hex$hash_hex". The seed row is
    -- salted+hashed from the env password exactly like UI-created rows.
    pass_hash   text NOT NULL,
    -- Permission keys from gam/perms.py PERMS, or the wildcard '*'.
    -- Validity is enforced server-side (the one registry, same file the UI
    -- reads via GET /api/perms); Postgres stores plain text[].
    perms       text[] NOT NULL DEFAULT '{}',
    -- Set true on the bootstrap row; cleared whenever that account's
    -- password changes. Drives the "change the default credentials" banner.
    must_change boolean NOT NULL DEFAULT false,
    -- sha256 of the live session token (login derives it from the password,
    -- §33). Password change or rename rewrites it: every old cookie/bearer
    -- for that user stops resolving.
    sess        text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- Uniqueness is case-insensitive per scope, like every typed name (§0).
CREATE UNIQUE INDEX users_username_lower ON users (lower(username));
-- Session lookup: the cookie/bearer carries only the token hash, so the
-- middleware resolves the user by this index.
CREATE UNIQUE INDEX users_sess ON users (sess) WHERE sess IS NOT NULL;

-- 003_name_checks.sql — replace 002's name CHECK regexes with verified ones.
-- Why a new file instead of editing 002: released migrations are frozen
-- (checksum guard aborts startup on drift). Why they broke late: Postgres
-- compiles a CHECK's regex lazily, so `[^...]` with \p{...} inside brackets
-- passed DDL and only failed on the first INSERT.
-- These four predicates were verified against pg 16 directly; unicode letters
-- and spaces stay allowed (the authoritative rule set is app/gam/validation.py
-- — this is only the hand-SQL backstop).

ALTER TABLE tabs    DROP CONSTRAINT IF EXISTS tabs_name_check;
ALTER TABLE subtabs DROP CONSTRAINT IF EXISTS subtabs_name_check;
ALTER TABLE assets  DROP CONSTRAINT IF EXISTS assets_name_check;

ALTER TABLE tabs
    ADD CONSTRAINT tabs_name_no_separator CHECK (name !~ '[/\\:*?"<>|]'),
    ADD CONSTRAINT tabs_name_no_control   CHECK (name !~ '[[:cntrl:]]'),
    ADD CONSTRAINT tabs_name_edges        CHECK (name !~ '^[. ]' AND name !~ '[. ]$'),
    ADD CONSTRAINT tabs_name_len          CHECK (length(name) BETWEEN 1 AND 200);

ALTER TABLE subtabs
    ADD CONSTRAINT subtabs_name_no_separator CHECK (name !~ '[/\\:*?"<>|]'),
    ADD CONSTRAINT subtabs_name_no_control   CHECK (name !~ '[[:cntrl:]]'),
    ADD CONSTRAINT subtabs_name_edges        CHECK (name !~ '^[. ]' AND name !~ '[. ]$'),
    ADD CONSTRAINT subtabs_name_len          CHECK (length(name) BETWEEN 1 AND 200);

ALTER TABLE assets
    ADD CONSTRAINT assets_name_no_separator CHECK (name !~ '[/\\:*?"<>|]'),
    ADD CONSTRAINT assets_name_no_control   CHECK (name !~ '[[:cntrl:]]'),
    ADD CONSTRAINT assets_name_edges        CHECK (name !~ '^[. ]' AND name !~ '[. ]$'),
    ADD CONSTRAINT assets_name_len          CHECK (length(name) BETWEEN 1 AND 200);

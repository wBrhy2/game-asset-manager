-- 024_tab_scopes_review.sql — per-tab access scopes + review attribution
-- (docs/PLAN.md §41).
--
-- Tab scope: users either keep the pre-§41 behavior (all_tabs, including tabs
-- created later) or hold explicit user_tab_access rows. `view` reads the tab's
-- content; `edit` also writes it. Area permissions (library.write, files.write,
-- ...) still decide WHAT an account may do; this table decides WHERE.
--
-- all_tabs defaults TRUE so every existing account keeps seeing every tab.
-- The user API creates NEW accounts with all_tabs = false and no grants.
ALTER TABLE users ADD COLUMN all_tabs boolean NOT NULL DEFAULT true;

CREATE TABLE user_tab_access (
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    tab_id  uuid NOT NULL REFERENCES tabs(id) ON DELETE CASCADE,
    access  text NOT NULL CHECK (access IN ('view','edit')),
    PRIMARY KEY (user_id, tab_id)
);
CREATE INDEX user_tab_access_tab ON user_tab_access (tab_id);

-- Review attribution (PLAN §41): the username that last turned the flag ON.
-- NULL when the flag is off. Activity in the app overwrites these columns and
-- they are deliberately NOT mirrored into library manifests or exports: they
-- are an in-app audit trail, not game content.
ALTER TABLE assets ADD COLUMN done_by text;
ALTER TABLE files ADD COLUMN approved_by text;
ALTER TABLE capability_values ADD COLUMN approved_by text;

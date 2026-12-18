-- 033_floorplan_spawns.sql - tagged spawn points with weighted pools and
-- Event-flow mechanics (docs/PLAN.md §59). The one spawn per plan becomes a
-- row: tag (the plan-local state variable key), cell, trigger, runtime
-- envelope and a mechanism payload validated against the Event schema.
-- Pool entries point at a tab, a subtab or one asset; RESTRICT is the
-- backstop for the API's typed-confirmation delete popup.

CREATE TABLE floorplan_spawns (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    asset_id     uuid NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    tag          text NOT NULL CHECK (length(tag) BETWEEN 1 AND 64),
    x            integer NOT NULL CHECK (x >= 0),
    y            integer NOT NULL CHECK (y >= 0),
    trigger_kind text NOT NULL DEFAULT 'on_load'
                 CHECK (length(trigger_kind) BETWEEN 1 AND 64),
    trigger_key  text NOT NULL DEFAULT '' CHECK (length(trigger_key) <= 200),
    spawn_count  integer NOT NULL DEFAULT 1 CHECK (spawn_count > 0),
    max_active   integer NOT NULL DEFAULT 0 CHECK (max_active >= 0),
    cooldown_sec integer NOT NULL DEFAULT 0 CHECK (cooldown_sec >= 0),
    mechanism    jsonb NOT NULL DEFAULT '{"segments": []}'::jsonb
                 CHECK (jsonb_typeof(mechanism) = 'object'),
    sort_order   integer NOT NULL DEFAULT 0,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX floorplan_spawns_tag_uq
    ON floorplan_spawns (asset_id, lower(tag));
CREATE INDEX floorplan_spawns_asset ON floorplan_spawns (asset_id);

CREATE TABLE floorplan_spawn_entries (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    spawn_id   uuid NOT NULL REFERENCES floorplan_spawns(id) ON DELETE CASCADE,
    -- NO ACTION, deferred: the check runs at commit, so deleting a plan's
    -- own tab cascades assets -> spawns -> entries and still passes, while
    -- deleting a TARGET object (no cascade path to the entry) fails loudly.
    -- The API's typed-confirm popup removes entries before the target.
    tab_id     uuid REFERENCES tabs(id)    DEFERRABLE INITIALLY DEFERRED,
    subtab_id  uuid REFERENCES subtabs(id) DEFERRABLE INITIALLY DEFERRED,
    asset_id   uuid REFERENCES assets(id)  DEFERRABLE INITIALLY DEFERRED,
    weight     integer NOT NULL DEFAULT 100 CHECK (weight > 0),
    sort_order integer NOT NULL DEFAULT 0,
    CHECK (num_nonnulls(tab_id, subtab_id, asset_id) = 1)
);
CREATE INDEX floorplan_spawn_entries_spawn ON floorplan_spawn_entries (spawn_id);
CREATE INDEX floorplan_spawn_entries_tab ON floorplan_spawn_entries (tab_id);
CREATE INDEX floorplan_spawn_entries_subtab ON floorplan_spawn_entries (subtab_id);
CREATE INDEX floorplan_spawn_entries_asset ON floorplan_spawn_entries (asset_id);

-- The plan's single spawn becomes a tagged row (no entries: a location).
INSERT INTO floorplan_spawns (asset_id, tag, x, y)
SELECT asset_id, 'player', spawn_x, spawn_y
  FROM floorplans WHERE spawn_x IS NOT NULL;

ALTER TABLE floorplans
    DROP CONSTRAINT floorplans_spawn_pair_chk,
    DROP CONSTRAINT floorplans_spawn_bounds_chk,
    DROP COLUMN spawn_x,
    DROP COLUMN spawn_y;

-- Trigger kinds are game data: the dropdown reads this namespace, the
-- server accepts any short text so a game can invent triggers.
INSERT INTO vocab_entries (vocab, value, is_builtin) VALUES
 ('spawn_trigger', 'on_load', true),
 ('spawn_trigger', 'on_enter', true),
 ('spawn_trigger', 'on_timer', true),
 ('spawn_trigger', 'on_var', true),
 ('spawn_trigger', 'on_event', true)
ON CONFLICT (vocab, value) DO NOTHING;

-- ------------------------------------------- relationship map (§42/§47)
-- Same view shape as 027, plus two spawn branches: pool entry targets and
-- obj_refs inside a spawn's Event mechanism.
DROP VIEW IF EXISTS object_links;

CREATE VIEW object_links AS
SELECT
  cv.id            AS source_value_id,
  a.id             AS source_asset_id,
  a.name           AS source_asset_name,
  s.id             AS source_subtab_id,
  s.name           AS source_subtab_name,
  s.kind           AS source_subtab_kind,
  t.id             AS source_tab_id,
  t.name           AS source_tab_name,
  ct.id            AS source_type_id,
  ct.name          AS source_type_name,
  ct.builtin_key   AS source_type_key,
  cv.label         AS source_value_label,
  x.obj_id         AS target_id,
  x.field_key      AS field_key,
  x.field_path     AS field_path,
  x.segment_kind   AS segment_kind,
  CASE
    WHEN ta.id IS NOT NULL THEN 'asset'
    WHEN ts.id IS NOT NULL THEN 'subtab'
    WHEN tt.id IS NOT NULL THEN 'tab'
    ELSE NULL
  END              AS target_kind,
  COALESCE(ta_tab.id, ts_tab.id, tt.id)       AS target_tab_id,
  COALESCE(ta_tab.name, ts_tab.name, tt.name) AS target_tab_name,
  COALESCE(ta_sub.id, ts.id)                  AS target_subtab_id,
  COALESCE(ta_sub.name, ts.name)              AS target_subtab_name,
  COALESCE(ta_sub.kind, ts.kind)              AS target_subtab_kind,
  ta.id            AS target_asset_id,
  ta.name          AS target_asset_name,
  CASE
    WHEN ta.id IS NOT NULL THEN ta_tab.name || ' / ' || ta_sub.name || ' / ' || ta.name
    WHEN ts.id IS NOT NULL THEN ts_tab.name || ' / ' || ts.name
    WHEN tt.id IS NOT NULL THEN tt.name
    ELSE NULL
  END              AS target_ref,
  (ta.id IS NULL AND ts.id IS NULL AND tt.id IS NULL) AS dangling
FROM capability_values cv
JOIN assets a    ON a.id = cv.asset_id
JOIN subtabs s   ON s.id = a.subtab_id
JOIN tabs t      ON t.id = s.tab_id
JOIN capability_types ct ON ct.id = cv.type_id
CROSS JOIN LATERAL gam_extract_obj_refs(cv.payload) AS x
LEFT JOIN assets ta     ON ta.id::text = x.obj_id
LEFT JOIN subtabs ta_sub ON ta_sub.id = ta.subtab_id
LEFT JOIN tabs ta_tab   ON ta_tab.id = ta_sub.tab_id
LEFT JOIN subtabs ts    ON ts.id::text = x.obj_id AND ta.id IS NULL
LEFT JOIN tabs ts_tab   ON ts_tab.id = ts.tab_id
LEFT JOIN tabs tt       ON tt.id::text = x.obj_id AND ta.id IS NULL AND ts.id IS NULL
UNION ALL
SELECT DISTINCT
  NULL::uuid       AS source_value_id,
  a.id             AS source_asset_id,
  a.name           AS source_asset_name,
  s.id             AS source_subtab_id,
  s.name           AS source_subtab_name,
  s.kind           AS source_subtab_kind,
  t.id             AS source_tab_id,
  t.name           AS source_tab_name,
  fot.id           AS source_type_id,
  fot.name         AS source_type_name,
  'floorplan_' || fot.category AS source_type_key,
  ''::text         AS source_value_label,
  ta.id::text      AS target_id,
  'linked_asset'   AS field_key,
  'floorplan.' || fot.category || '.' || fot.name AS field_path,
  'floorplan_' || fot.category AS segment_kind,
  'asset'          AS target_kind,
  tat.id           AS target_tab_id,
  tat.name         AS target_tab_name,
  tas.id           AS target_subtab_id,
  tas.name         AS target_subtab_name,
  tas.kind         AS target_subtab_kind,
  ta.id            AS target_asset_id,
  ta.name          AS target_asset_name,
  tat.name || ' / ' || tas.name || ' / ' || ta.name AS target_ref,
  false            AS dangling
FROM floorplan_object_types fot
JOIN (
    SELECT asset_id, type_id FROM floorplan_cells
    UNION SELECT asset_id, type_id FROM floorplan_edges
    UNION SELECT asset_id, type_id FROM floorplan_placements
) u ON u.type_id = fot.id
JOIN assets a    ON a.id = u.asset_id
JOIN subtabs s   ON s.id = a.subtab_id
JOIN tabs t      ON t.id = s.tab_id
JOIN assets ta   ON ta.id = fot.linked_asset_id
JOIN subtabs tas ON tas.id = ta.subtab_id
JOIN tabs tat    ON tat.id = tas.tab_id
WHERE fot.linked_asset_id IS NOT NULL
UNION ALL
SELECT
  e.id             AS source_value_id,
  a.id             AS source_asset_id,
  a.name           AS source_asset_name,
  s.id             AS source_subtab_id,
  s.name           AS source_subtab_name,
  s.kind           AS source_subtab_kind,
  t.id             AS source_tab_id,
  t.name           AS source_tab_name,
  NULL::uuid       AS source_type_id,
  'Spawn pool'     AS source_type_name,
  'spawn_entry'    AS source_type_key,
  sp.tag           AS source_value_label,
  COALESCE(tt.id::text, tsub.id::text, ta.id::text) AS target_id,
  'target'         AS field_key,
  'spawn.' || sp.tag || '.entries' AS field_path,
  'spawn'          AS segment_kind,
  CASE
    WHEN ta.id IS NOT NULL THEN 'asset'
    WHEN tsub.id IS NOT NULL THEN 'subtab'
    WHEN tt.id IS NOT NULL THEN 'tab'
    ELSE NULL
  END              AS target_kind,
  COALESCE(ta_tab.id, tsub_tab.id, tt.id)       AS target_tab_id,
  COALESCE(ta_tab.name, tsub_tab.name, tt.name) AS target_tab_name,
  COALESCE(ta_sub.id, tsub.id)                  AS target_subtab_id,
  COALESCE(ta_sub.name, tsub.name)              AS target_subtab_name,
  COALESCE(ta_sub.kind, tsub.kind)              AS target_subtab_kind,
  ta.id            AS target_asset_id,
  ta.name          AS target_asset_name,
  CASE
    WHEN ta.id IS NOT NULL THEN ta_tab.name || ' / ' || ta_sub.name || ' / ' || ta.name
    WHEN tsub.id IS NOT NULL THEN tsub_tab.name || ' / ' || tsub.name
    WHEN tt.id IS NOT NULL THEN tt.name
    ELSE NULL
  END              AS target_ref,
  (ta.id IS NULL AND tsub.id IS NULL AND tt.id IS NULL) AS dangling
FROM floorplan_spawns sp
JOIN assets a    ON a.id = sp.asset_id
JOIN subtabs s   ON s.id = a.subtab_id
JOIN tabs t      ON t.id = s.tab_id
JOIN floorplan_spawn_entries e ON e.spawn_id = sp.id
LEFT JOIN tabs tt        ON tt.id = e.tab_id
LEFT JOIN subtabs tsub   ON tsub.id = e.subtab_id
LEFT JOIN tabs tsub_tab  ON tsub_tab.id = tsub.tab_id
LEFT JOIN assets ta      ON ta.id = e.asset_id
LEFT JOIN subtabs ta_sub ON ta_sub.id = ta.subtab_id
LEFT JOIN tabs ta_tab    ON ta_tab.id = ta_sub.tab_id
UNION ALL
SELECT
  sp.id            AS source_value_id,
  a.id             AS source_asset_id,
  a.name           AS source_asset_name,
  s.id             AS source_subtab_id,
  s.name           AS source_subtab_name,
  s.kind           AS source_subtab_kind,
  t.id             AS source_tab_id,
  t.name           AS source_tab_name,
  NULL::uuid       AS source_type_id,
  'Spawn mechanics' AS source_type_name,
  'spawn_mechanism' AS source_type_key,
  sp.tag           AS source_value_label,
  x.obj_id         AS target_id,
  x.field_key      AS field_key,
  x.field_path     AS field_path,
  x.segment_kind   AS segment_kind,
  CASE
    WHEN ta.id IS NOT NULL THEN 'asset'
    WHEN ts.id IS NOT NULL THEN 'subtab'
    WHEN tt.id IS NOT NULL THEN 'tab'
    ELSE NULL
  END              AS target_kind,
  COALESCE(ta_tab.id, ts_tab.id, tt.id)       AS target_tab_id,
  COALESCE(ta_tab.name, ts_tab.name, tt.name) AS target_tab_name,
  COALESCE(ta_sub.id, ts.id)                  AS target_subtab_id,
  COALESCE(ta_sub.name, ts.name)              AS target_subtab_name,
  COALESCE(ta_sub.kind, ts.kind)              AS target_subtab_kind,
  ta.id            AS target_asset_id,
  ta.name          AS target_asset_name,
  CASE
    WHEN ta.id IS NOT NULL THEN ta_tab.name || ' / ' || ta_sub.name || ' / ' || ta.name
    WHEN ts.id IS NOT NULL THEN ts_tab.name || ' / ' || ts.name
    WHEN tt.id IS NOT NULL THEN tt.name
    ELSE NULL
  END              AS target_ref,
  (ta.id IS NULL AND ts.id IS NULL AND tt.id IS NULL) AS dangling
FROM floorplan_spawns sp
JOIN assets a    ON a.id = sp.asset_id
JOIN subtabs s   ON s.id = a.subtab_id
JOIN tabs t      ON t.id = s.tab_id
CROSS JOIN LATERAL gam_extract_obj_refs(sp.mechanism) AS x
LEFT JOIN assets ta     ON ta.id::text = x.obj_id
LEFT JOIN subtabs ta_sub ON ta_sub.id = ta.subtab_id
LEFT JOIN tabs ta_tab   ON ta_tab.id = ta_sub.tab_id
LEFT JOIN subtabs ts    ON ts.id::text = x.obj_id AND ta.id IS NULL
LEFT JOIN tabs ts_tab   ON ts_tab.id = ts.tab_id
LEFT JOIN tabs tt       ON tt.id::text = x.obj_id AND ta.id IS NULL AND ts.id IS NULL;

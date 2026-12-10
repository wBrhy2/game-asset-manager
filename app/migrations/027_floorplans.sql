-- 027_floorplans.sql - floorplan subtab kind (docs/PLAN.md §47).
-- Cell maps with a global object library, named palette groupings, a per-cell
-- edge layer and up to four in-cell overlays. Every reference is a uuid FK
-- with an explicit ON DELETE policy; names stay the export identity.

-- ---------------------------------------------------------------- kind
ALTER TABLE tabs DROP CONSTRAINT tabs_kind_check;
ALTER TABLE tabs ADD CONSTRAINT tabs_kind_check
    CHECK (kind IN ('image','text','blank','floorplan'));

ALTER TABLE subtabs DROP CONSTRAINT subtabs_kind_check;
ALTER TABLE subtabs ADD CONSTRAINT subtabs_kind_check
    CHECK (kind IN ('image','text','blank','floorplan'));

ALTER TABLE subtab_templates DROP CONSTRAINT subtab_templates_kind_check;
ALTER TABLE subtab_templates ADD CONSTRAINT subtab_templates_kind_check
    CHECK (kind IN ('image','text','blank','floorplan'));

ALTER TABLE capability_types
    ALTER COLUMN shows_on SET DEFAULT '["image","text","blank","floorplan"]'::jsonb;

-- -------------------------------------------------------- object library
CREATE TABLE floorplan_object_types (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    category              text NOT NULL CHECK (category IN ('cell','edge','overlay')),
    name                  text NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
    color                 text NOT NULL DEFAULT '#888888'
                          CHECK (color ~ '^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$'),
    symbol                text NOT NULL DEFAULT ''
                          CHECK (symbol = '' OR category = 'overlay'),
    auto_wall             boolean NOT NULL DEFAULT true,
    default_edge_type_id  uuid REFERENCES floorplan_object_types(id) ON DELETE SET NULL,
    linked_asset_id       uuid REFERENCES assets(id) ON DELETE RESTRICT,
    is_builtin            boolean NOT NULL DEFAULT false,
    sort_order            integer NOT NULL DEFAULT 0,
    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX floorplan_object_types_name_uq
    ON floorplan_object_types (category, lower(name));
CREATE UNIQUE INDEX floorplan_object_types_symbol_uq
    ON floorplan_object_types (lower(symbol))
    WHERE category = 'overlay' AND symbol <> '';
CREATE INDEX floorplan_object_types_link
    ON floorplan_object_types (linked_asset_id);

-- A palette is a named GROUPING of library types (a saved selection), never
-- an owner: the same type can be borrowed by any number of palettes.
CREATE TABLE floorplan_palettes (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
    description text NOT NULL DEFAULT '',
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX floorplan_palettes_name_uq ON floorplan_palettes (lower(name));

CREATE TABLE floorplan_palette_types (
    palette_id uuid NOT NULL REFERENCES floorplan_palettes(id) ON DELETE CASCADE,
    type_id    uuid NOT NULL REFERENCES floorplan_object_types(id) ON DELETE CASCADE,
    sort_order integer NOT NULL DEFAULT 0,
    PRIMARY KEY (palette_id, type_id)
);
CREATE INDEX floorplan_palette_types_type ON floorplan_palette_types (type_id);

-- The types one floorplan asset's editor offers (applying a palette unions
-- into this set). Membership is not content: it cascades away with the type.
CREATE TABLE floorplan_asset_types (
    asset_id uuid NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    type_id  uuid NOT NULL REFERENCES floorplan_object_types(id) ON DELETE CASCADE,
    PRIMARY KEY (asset_id, type_id)
);
CREATE INDEX floorplan_asset_types_type ON floorplan_asset_types (type_id);

-- ------------------------------------------------------------- the plan
CREATE TABLE floorplans (
    asset_id             uuid PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
    width                integer NOT NULL DEFAULT 8 CHECK (width > 0),
    height               integer NOT NULL DEFAULT 8 CHECK (height > 0),
    default_edge_type_id uuid REFERENCES floorplan_object_types(id) ON DELETE SET NULL,
    revision             integer NOT NULL DEFAULT 0,
    created_at           timestamptz NOT NULL DEFAULT now(),
    updated_at           timestamptz NOT NULL DEFAULT now()
);

-- One cell type per cell, add-only (a paint replaces). Absence = void, so
-- erasing deletes the row instead of storing an out-of-bounds cell.
CREATE TABLE floorplan_cells (
    asset_id uuid NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    x        integer NOT NULL CHECK (x >= 0),
    y        integer NOT NULL CHECK (y >= 0),
    type_id  uuid NOT NULL REFERENCES floorplan_object_types(id) ON DELETE RESTRICT,
    PRIMARY KEY (asset_id, x, y)
);
CREATE INDEX floorplan_cells_type ON floorplan_cells (type_id);

-- One object per edge. Canonical endpoint order + adjacency are pure CHECKs,
-- so an invalid edge cannot exist even from hand SQL.
CREATE TABLE floorplan_edges (
    asset_id uuid NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    x1       integer NOT NULL CHECK (x1 >= 0),
    y1       integer NOT NULL CHECK (y1 >= 0),
    x2       integer NOT NULL CHECK (x2 >= 0),
    y2       integer NOT NULL CHECK (y2 >= 0),
    type_id  uuid NOT NULL REFERENCES floorplan_object_types(id) ON DELETE RESTRICT,
    PRIMARY KEY (asset_id, x1, y1, x2, y2),
    CHECK ((x1, y1) < (x2, y2)),
    CHECK (abs(x1 - x2) + abs(y1 - y2) = 1)
);
CREATE INDEX floorplan_edges_type ON floorplan_edges (type_id);

-- In-cell layer: one row per placed object, footprint w x h. mode single |
-- many (same glyph in every covered cell) | large (glyph + letter per cell).
-- The four-per-cell cap is cross-row and lives in the API validator.
CREATE TABLE floorplan_placements (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    asset_id   uuid NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    type_id    uuid NOT NULL REFERENCES floorplan_object_types(id) ON DELETE RESTRICT,
    x          integer NOT NULL CHECK (x >= 0),
    y          integer NOT NULL CHECK (y >= 0),
    w          integer NOT NULL CHECK (w > 0),
    h          integer NOT NULL CHECK (h > 0),
    mode       text NOT NULL CHECK (mode IN ('single','many','large')),
    sort_order integer NOT NULL DEFAULT 0,
    UNIQUE (asset_id, type_id, x, y, w, h, mode)
);
CREATE INDEX floorplan_placements_type ON floorplan_placements (type_id);

-- ------------------------------------------- relationship map (§42/§47)
-- Same view shape as 026, plus a UNION branch for floorplan object types
-- linked to library assets. The source is the floorplan asset that actually
-- paints the type (cells, edges or overlays), so tab scoping keeps working.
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
  COALESCE(ta_sub.name, ts.name)               AS target_subtab_name,
  COALESCE(ta_sub.kind, ts.kind)               AS target_subtab_kind,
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
WHERE fot.linked_asset_id IS NOT NULL;

-- 029_floorplan_portals.sql - portal markers (docs/PLAN.md §47 addendum).
-- A portal is a named marker in a floorplan cell. Two portals (in the same
-- plan or in different ones) pair 1:1 through floorplan_portal_links. The
-- pair's colour lives ONCE on the link row, so both ends always render the
-- same colour and no copy can drift.

CREATE TABLE floorplan_portals (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    asset_id   uuid NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    name       text NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
    label      text NOT NULL DEFAULT '',
    x          integer NOT NULL CHECK (x >= 0),
    y          integer NOT NULL CHECK (y >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (asset_id, x, y)          -- one portal marker per cell
);
-- library-wide unique name: links cross plans, the name is the address
CREATE UNIQUE INDEX floorplan_portals_name_uq ON floorplan_portals (lower(name));
CREATE INDEX floorplan_portals_asset ON floorplan_portals (asset_id);

CREATE TABLE floorplan_portal_links (
    a_id       uuid NOT NULL REFERENCES floorplan_portals(id) ON DELETE CASCADE,
    b_id       uuid NOT NULL REFERENCES floorplan_portals(id) ON DELETE CASCADE,
    color      text NOT NULL DEFAULT '#c58af9'
               CHECK (color ~ '^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (a_id, b_id),
    CHECK (a_id < b_id),            -- canonical pair, one row per link
    UNIQUE (b_id)                  -- + the PK on a_id = each portal at most once
);
CREATE INDEX floorplan_portal_links_b ON floorplan_portal_links (b_id);

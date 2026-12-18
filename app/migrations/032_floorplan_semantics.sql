-- 032_floorplan_semantics.sql - playable map data (docs/PLAN.md §58).
-- Movement/sight flags on the global object library and one spawn point per
-- plan. Every rule that fits in one row is a table CHECK, so hand SQL cannot
-- store a flag on the wrong category or a spawn outside the plan.

ALTER TABLE floorplan_object_types
    ADD COLUMN passable        boolean NOT NULL DEFAULT true,
    ADD COLUMN blocks_movement boolean NOT NULL DEFAULT false,
    ADD COLUMN blocks_sight    boolean NOT NULL DEFAULT false,
    ADD COLUMN is_door         boolean NOT NULL DEFAULT false;

-- Category rules: a cell type owns passable, an edge type owns the three
-- blocking flags, an in-cell type owns none of them. Irrelevant fields are
-- pinned to their defaults instead of being left free to drift.
ALTER TABLE floorplan_object_types
    ADD CONSTRAINT floorplan_object_types_semantics_chk CHECK (
        (category = 'cell'
            AND blocks_movement = false AND blocks_sight = false
            AND is_door = false)
        OR (category = 'edge'
            AND passable = true)
        OR (category = 'overlay'
            AND passable = true AND blocks_movement = false
            AND blocks_sight = false AND is_door = false));

ALTER TABLE floorplans
    ADD COLUMN spawn_x integer,
    ADD COLUMN spawn_y integer,
    ADD CONSTRAINT floorplans_spawn_pair_chk
        CHECK ((spawn_x IS NULL) = (spawn_y IS NULL)),
    ADD CONSTRAINT floorplans_spawn_bounds_chk
        CHECK (spawn_x IS NULL
               OR (spawn_x BETWEEN 0 AND width - 1
                   AND spawn_y BETWEEN 0 AND height - 1));

-- Seed the built-in movement types. Names are the identity here: a renamed
-- type keeps its defaults (renaming is a user edit we must not undo).
UPDATE floorplan_object_types
   SET blocks_movement = true, blocks_sight = true
 WHERE category = 'edge' AND lower(name) = 'wall';

UPDATE floorplan_object_types
   SET is_door = true
 WHERE category = 'edge' AND lower(name) = 'doorway';

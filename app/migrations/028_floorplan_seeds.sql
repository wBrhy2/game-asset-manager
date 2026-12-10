-- 028_floorplan_seeds.sql - the starter object library (docs/PLAN.md §47).
-- 027 was already applied to a verification DB, so the seeds are a follow-up
-- file (frozen-migration rule). Users may rename, recolour or delete these:
-- they only exist to get started. The Starter palette is a saved selection
-- that floorplan.asset seeding copies into every new plan.

INSERT INTO floorplan_object_types (category, name, color, auto_wall, is_builtin)
VALUES ('cell', 'Void',    '#1a1a1a', false, true),
       ('edge', 'Wall',    '#cc3333', true,  true),
       ('edge', 'Doorway', '#33aacc', false, true)
ON CONFLICT (category, lower(name)) DO NOTHING;

INSERT INTO floorplan_palettes (name, description)
VALUES ('Starter', 'Void, Wall and Doorway - the quick-selection set a new floorplan starts with.')
ON CONFLICT (lower(name)) DO NOTHING;

INSERT INTO floorplan_palette_types (palette_id, type_id)
SELECT p.id, t.id
FROM floorplan_palettes p
JOIN floorplan_object_types t
  ON (t.category = 'cell' AND t.name = 'Void')
  OR (t.category = 'edge' AND t.name IN ('Wall', 'Doorway'))
WHERE lower(p.name) = 'starter'
ON CONFLICT DO NOTHING;

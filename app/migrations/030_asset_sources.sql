-- 030_asset_sources.sql - editable sources per asset (docs/PLAN.md §53).
-- A source is a non-image editing artifact (a Piskel .piskel file) that
-- belongs to one asset's final slot. The bytes live in the library under
-- sources/<asset>.piskel, the column is the DB's pointer to the current one:
-- replacing the final versions it exactly like the image pair, so a source
-- never drifts from the final it was exported from.

ALTER TABLE assets ADD COLUMN source_path text;   -- library-relative, nullable

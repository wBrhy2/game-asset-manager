-- 025_object_links.sql — cross-object obj_ref relationship map (PLAN §42).
--
-- Extracts every {"obj_id": "<uuid>"} reference from capability payloads and
-- resolves the target (tab / subtab / asset). Read-only derived view, no stored
-- copy (PLAN §0: no denormalized copies). One query answers "what links to
-- what" across the whole library.
--
-- Covers all capability types (Event targets and any custom obj_ref field).
-- "dangling" is true when the referenced id no longer resolves to a row.

CREATE OR REPLACE FUNCTION gam_extract_obj_refs(payload jsonb)
RETURNS SETOF text
LANGUAGE sql
STABLE
AS $$
  SELECT value->>'obj_id'
  FROM jsonb_path_query(COALESCE(payload, '{}'::jsonb),
                        '$.** ? (@.obj_id.type() == "string")') AS value
  WHERE jsonb_typeof(value) = 'object'
    AND (SELECT count(*) FROM jsonb_object_keys(value)) = 1
    AND (value->>'obj_id') <> '';
$$;

CREATE OR REPLACE VIEW object_links AS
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
  CASE
    WHEN ta.id IS NOT NULL THEN 'asset'
    WHEN ts.id IS NOT NULL THEN 'subtab'
    WHEN tt.id IS NOT NULL THEN 'tab'
    ELSE NULL
  END              AS target_kind,
  COALESCE(ta_tab.id, ts_tab.id, tt.id)     AS target_tab_id,
  COALESCE(ta_tab.name, ts_tab.name, tt.name) AS target_tab_name,
  COALESCE(ta_sub.id, ts.id)                AS target_subtab_id,
  COALESCE(ta_sub.name, ts.name)             AS target_subtab_name,
  COALESCE(ta_sub.kind, ts.kind)             AS target_subtab_kind,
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
CROSS JOIN LATERAL gam_extract_obj_refs(cv.payload) AS x(obj_id)
LEFT JOIN assets ta     ON ta.id::text = x.obj_id
LEFT JOIN subtabs ta_sub ON ta_sub.id = ta.subtab_id
LEFT JOIN tabs ta_tab   ON ta_tab.id = ta_sub.tab_id
LEFT JOIN subtabs ts    ON ts.id::text = x.obj_id AND ta.id IS NULL
LEFT JOIN tabs ts_tab   ON ts_tab.id = ts.tab_id
LEFT JOIN tabs tt       ON tt.id::text = x.obj_id AND ta.id IS NULL AND ts.id IS NULL;

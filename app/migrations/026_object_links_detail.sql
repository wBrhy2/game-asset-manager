-- 026_object_links_detail.sql — enrich the §42 relationship map with edge
-- provenance (docs/PLAN.md §42 addendum). Migration 025 was applied to a
-- verification DB, so it is frozen: this file replaces the extractor and
-- the view through DROP/CREATE inside one transaction.
--
-- gam_extract_obj_refs gains three columns alongside obj_id:
--   field_key    - the payload key holding the ref (usually 'target')
--   field_path   - dotted/index path, e.g. segments[2].children[0].target
--   segment_kind - nearest enclosing object's 'kind' when present
--                  (effect / requirement / choice / ... for Event flows),
--                  NULL for a plain custom obj_ref field.
-- The recursive plpgsql walk replaces 025's jsonb_path_query: same single-key
-- {"obj_id": "..."} shape discipline as refs.iter_obj_refs, plus context.

DROP VIEW IF EXISTS object_links;
DROP FUNCTION IF EXISTS gam_extract_obj_refs(jsonb);

CREATE FUNCTION gam_walk_obj_refs(node jsonb, p text, kctx text, fkey text)
RETURNS TABLE(obj_id text, field_key text, field_path text, segment_kind text)
LANGUAGE plpgsql STABLE AS $$
DECLARE
    k    text;
    v    jsonb;
    i    int;
    sub  text;
BEGIN
    IF node IS NULL THEN RETURN; END IF;
    IF jsonb_typeof(node) = 'object' THEN
        -- the ref itself: exactly one key, a non-empty string obj_id
        IF (SELECT count(*) FROM jsonb_object_keys(node)) = 1
           AND node ? 'obj_id'
           AND jsonb_typeof(node->'obj_id') = 'string'
           AND (node->>'obj_id') <> '' THEN
            obj_id := node->>'obj_id';
            field_key := fkey;
            field_path := p;
            segment_kind := kctx;
            RETURN NEXT;
            RETURN;
        END IF;
        sub := CASE WHEN jsonb_typeof(node->'kind') = 'string'
                    THEN node->>'kind' ELSE kctx END;
        FOR k, v IN SELECT * FROM jsonb_each(node) LOOP
            RETURN QUERY SELECT * FROM gam_walk_obj_refs(v, p || '.' || k, sub, k);
        END LOOP;
    ELSIF jsonb_typeof(node) = 'array' THEN
        FOR v, i IN SELECT value, ordinality - 1
                    FROM jsonb_array_elements(node) WITH ORDINALITY AS t(value, ordinality) LOOP
            RETURN QUERY SELECT * FROM gam_walk_obj_refs(v, p || '[' || i || ']', kctx, fkey);
        END LOOP;
    END IF;
END
$$;

CREATE FUNCTION gam_extract_obj_refs(payload jsonb)
RETURNS TABLE(obj_id text, field_key text, field_path text, segment_kind text)
LANGUAGE sql STABLE AS $$
    SELECT * FROM gam_walk_obj_refs(COALESCE(payload, '{}'::jsonb), '$', NULL, '');
$$;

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
LEFT JOIN tabs tt       ON tt.id::text = x.obj_id AND ta.id IS NULL AND ts.id IS NULL;

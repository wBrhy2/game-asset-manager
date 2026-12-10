-- 012_structured_to_blank.sql — product rename: subtab kind 'structured'
-- becomes 'blank' (PLAN §2 kinds; §15/§16 wording). The value is stored in
-- three CHECK'd text columns and inside capability_types.shows_on jsonb
-- arrays (built-in seeds and user-saved types alike). Tabs carry a vestigial
-- kind column; update it too so the CHECK can only ever see the new trio.
-- Order per table: DROP old CHECK, rewrite rows, ADD new CHECK (validates).

ALTER TABLE tabs DROP CONSTRAINT tabs_kind_check;
UPDATE tabs SET kind = 'blank' WHERE kind = 'structured';
ALTER TABLE tabs ADD CONSTRAINT tabs_kind_check
    CHECK (kind IN ('image','text','blank'));

ALTER TABLE subtabs DROP CONSTRAINT subtabs_kind_check;
UPDATE subtabs SET kind = 'blank' WHERE kind = 'structured';
ALTER TABLE subtabs ADD CONSTRAINT subtabs_kind_check
    CHECK (kind IN ('image','text','blank'));

ALTER TABLE subtab_templates DROP CONSTRAINT subtab_templates_kind_check;
UPDATE subtab_templates SET kind = 'blank' WHERE kind = 'structured';
ALTER TABLE subtab_templates ADD CONSTRAINT subtab_templates_kind_check
    CHECK (kind IN ('image','text','blank'));

ALTER TABLE capability_types
    ALTER COLUMN shows_on SET DEFAULT '["image","text","blank"]'::jsonb;
UPDATE capability_types
   SET shows_on = (
       SELECT COALESCE(jsonb_agg(
                  CASE WHEN t = '"structured"'::jsonb
                       THEN '"blank"'::jsonb ELSE t END),
                '[]'::jsonb)
       FROM jsonb_array_elements(shows_on) t
   )
 WHERE shows_on @> '["structured"]'::jsonb;

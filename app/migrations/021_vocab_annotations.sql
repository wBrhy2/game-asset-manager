-- 021_vocab_annotations.sql — namespace descriptions + per-value notes
-- (docs/PLAN.md §29). The Values screen cards ("tables") and their value
-- rows get a human comment each: what the namespace is for / what points
-- at it, and what an individual variable means.

-- One optional comment row per namespace. No FK: a namespace is a text
-- key, not a table (vocab_entries holds the rows; declared_by is derived
-- from schemas). A non-empty description row KEEPS A CARD ALIVE in the
-- GET /api/vocab listing even before the first value exists, so creating
-- a namespace on the Values screen works by describing it. Clearing the
-- description (PUT with "") deletes the row; a namespace with no values,
-- no declaring schema and no description then stops being listed.
CREATE TABLE vocab_descriptions (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    vocab       text UNIQUE NOT NULL,
    description text NOT NULL DEFAULT '',
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- Per-value comment ("coins = player money, spent in shops"). Lives on
-- the entry itself: it belongs to the (vocab, value) row, so rename
-- keeps it for free and no second table is warranted.
ALTER TABLE vocab_entries ADD COLUMN note text NOT NULL DEFAULT '';

-- Seed the five namespaces the product ships with, phrased so the
-- "what points at this" answer is part of the comment (a manual skimmer
-- learns the vocabulary mechanic right on the card).
INSERT INTO vocab_descriptions (vocab, description) VALUES
 ('game_var', 'variables that events act on / have effects; the event flow''s Variable dropdown reads this list'),
 ('event_segment_kind', 'the row kinds offered by the event flow editor; capability schemas with a vocab field named event_segment_kind point here'),
 ('play_direction', 'built-in dropdown options for sprite strip / clip playback direction (app machinery, not game data)'),
 ('text_format', 'built-in format options for text bodies (app machinery, not game data)'),
 ('tags', 'free vocabulary for tag fields: the Tags capability dropdown and every tags-type field without an explicit vocab name mints and picks here');

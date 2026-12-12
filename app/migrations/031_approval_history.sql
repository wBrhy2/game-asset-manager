-- 031_approval_history.sql - review decisions over time (docs/PLAN.md §54).
-- Append-only. Entity and grouping references go SET NULL on delete so the
-- history outlives the rows it describes: per-period counts stay exact, while
-- grouping a deleted row reads as "(deleted)". actor is the username that made
-- the decision (NULL on system paths such as a bulk un-verify). file_role and
-- cap_type_id are the event's own type context, captured when it happened.

CREATE TABLE approval_events (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    at          timestamptz NOT NULL DEFAULT now(),
    actor       text,
    measure     text NOT NULL CHECK (measure IN ('asset','file','capability')),
    entity_id   uuid NOT NULL,
    approved    boolean NOT NULL,
    tab_id      uuid REFERENCES tabs(id) ON DELETE SET NULL,
    subtab_id   uuid REFERENCES subtabs(id) ON DELETE SET NULL,
    asset_id    uuid REFERENCES assets(id) ON DELETE SET NULL,
    cap_type_id uuid REFERENCES capability_types(id) ON DELETE SET NULL,
    file_role   text,
    backfilled  boolean NOT NULL DEFAULT false
);
CREATE INDEX approval_events_at ON approval_events (at);
CREATE INDEX approval_events_tab ON approval_events (tab_id, at);
CREATE INDEX approval_events_subtab ON approval_events (subtab_id, at);
CREATE INDEX approval_events_type ON approval_events (cap_type_id, at);
CREATE INDEX approval_events_actor ON approval_events (actor, at);
CREATE INDEX approval_events_entity ON approval_events (measure, entity_id, at);

-- Backfill one synthetic event per currently approved row, at its last change,
-- marked backfilled so reports can include, exclude or isolate it. Before this
-- migration only the latest state existed, so a backfilled event is the best
-- available guess and never a real decision trail.
INSERT INTO approval_events
       (at, actor, measure, entity_id, approved, tab_id, subtab_id, asset_id,
        backfilled)
SELECT a.updated_at, a.done_by, 'asset', a.id, true, s.tab_id, a.subtab_id,
       a.id, true
FROM assets a JOIN subtabs s ON s.id = a.subtab_id
WHERE a.done;

INSERT INTO approval_events
       (at, actor, measure, entity_id, approved, tab_id, subtab_id, asset_id,
        file_role, backfilled)
SELECT f.updated_at, f.approved_by, 'file', f.id, true, s.tab_id, a.subtab_id,
       f.asset_id, f.role, true
FROM files f JOIN assets a ON a.id = f.asset_id
JOIN subtabs s ON s.id = a.subtab_id
WHERE f.approved;

INSERT INTO approval_events
       (at, actor, measure, entity_id, approved, tab_id, subtab_id, asset_id,
        cap_type_id, backfilled)
SELECT cv.updated_at, cv.approved_by, 'capability', cv.id, true, s.tab_id,
       a.subtab_id, cv.asset_id, cv.type_id, true
FROM capability_values cv JOIN assets a ON a.id = cv.asset_id
JOIN subtabs s ON s.id = a.subtab_id
WHERE cv.approved;

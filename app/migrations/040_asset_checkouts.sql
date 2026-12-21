-- 040_asset_checkouts.sql - advisory edit locks (docs/PLAN.md §66).
-- One soft lock per asset while someone edits it in an image editor or
-- holds it from the row. A heartbeat expires after the TTL, and any
-- files.write account may cancel it after a UI confirmation. Runtime
-- state only: it never enters manifests, exports or db-dumps' restore.

CREATE TABLE asset_checkouts (
    asset_id     uuid PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
    user_id      uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    acquired_at  timestamptz NOT NULL DEFAULT now(),
    heartbeat_at timestamptz NOT NULL DEFAULT now()
);

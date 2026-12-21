"""Asset checkouts (docs/PLAN.md §66): an advisory soft lock shown while an
asset is being edited, in an image editor or from the asset row.

Advisory by design: one row per asset (`asset_checkouts`), a heartbeat that
expires after TTL_SECONDS, and any files.write account may cancel it (the UI
confirms first). It is runtime state, never library content - it does not
enter manifests, exports or db-dumps' restore path.
"""

TTL_SECONDS = 120

# The assets payload carries the live lock (never a stale one). TTL is an
# int constant, so the interval literal is safe.
CHECKOUT_LATERAL = f"""
    LEFT JOIN LATERAL (
        SELECT json_build_object('username', u.username,
                                 'since', ac.acquired_at) AS co
        FROM asset_checkouts ac JOIN users u ON u.id = ac.user_id
        WHERE ac.asset_id = a.id
          AND ac.heartbeat_at > now() - interval '{TTL_SECONDS} seconds'
    ) ck ON TRUE"""


def acquire(cur, asset_id: str, user_id: str) -> dict | None:
    """Take or renew the checkout. Returns {username, since} on success, or
    None when someone else holds a fresh one (the caller answers 409)."""
    cur.execute(
        f"""INSERT INTO asset_checkouts (asset_id, user_id)
            VALUES (%s, %s)
            ON CONFLICT (asset_id) DO UPDATE
              SET user_id = EXCLUDED.user_id,
                  heartbeat_at = now(),
                  acquired_at = CASE WHEN asset_checkouts.user_id = EXCLUDED.user_id
                                THEN asset_checkouts.acquired_at ELSE now() END
              WHERE asset_checkouts.heartbeat_at
                      < now() - interval '{TTL_SECONDS} seconds'
                 OR asset_checkouts.user_id = EXCLUDED.user_id
            RETURNING acquired_at""",
        (asset_id, user_id))
    row = cur.fetchone()
    if row is None:
        return None
    cur.execute("SELECT username FROM users WHERE id = %s", (user_id,))
    return {"username": cur.fetchone()[0], "since": row[0]}


def holder(cur, asset_id: str) -> str | None:
    """Username of the fresh checkout's holder, if any."""
    cur.execute(
        f"""SELECT u.username FROM asset_checkouts ac
            JOIN users u ON u.id = ac.user_id
            WHERE ac.asset_id = %s
              AND ac.heartbeat_at > now() - interval '{TTL_SECONDS} seconds'""",
        (asset_id,))
    row = cur.fetchone()
    return row[0] if row else None


def release(cur, asset_id: str) -> str | None:
    """Drop the checkout (confirmed in the UI). Returns the holder's name."""
    cur.execute("SELECT user_id FROM asset_checkouts WHERE asset_id = %s",
                (asset_id,))
    row = cur.fetchone()
    if not row:
        return None
    cur.execute("DELETE FROM asset_checkouts WHERE asset_id = %s", (asset_id,))
    cur.execute("SELECT username FROM users WHERE id = %s", (row[0],))
    return cur.fetchone()[0]

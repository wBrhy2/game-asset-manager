"""One write path for review decisions (docs/PLAN.md §54).

Every approval flip - asset done, file approved, capability approved - lands
in `approval_events` with its timestamp, actor and grouping context. The
current flags stay authoritative for "what is approved now"; this log only
answers "when, by whom, in which direction".

Call sites record INSIDE the transaction that changed the flag, so a rolled
back decision leaves no event. Content paths that invalidate an approval
(replacing a final, restoring a version, adopting a preview) record the
resulting revoke with a NULL actor: nobody reviewed, the bytes changed.
Repairs (rebuild adopting disk state) are deliberately NOT decisions and are
not recorded.
"""


def record(cur, measure, entity_id, approved, actor, *, tab_id=None,
           subtab_id=None, asset_id=None, cap_type_id=None, file_role=None,
           backfilled=False):
    """Append one decision. `cur` is an open cursor on the changing tx."""
    cur.execute(
        """INSERT INTO approval_events
               (actor, measure, entity_id, approved, tab_id, subtab_id,
                asset_id, cap_type_id, file_role, backfilled)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (actor, measure, entity_id, bool(approved), tab_id, subtab_id,
         asset_id, cap_type_id, file_role, backfilled))


def revoke_file_if_approved(cur, file_id):
    """Content replaced an approved file: log the implicit revoke.

    Re-uploading a final, restoring a version or adopting a preview changes
    the bytes a reviewer signed off on. Nobody made a review decision, so the
    actor is NULL; the grouping context comes from the live rows. A file that
    was not approved writes nothing.
    """
    cur.execute(
        """INSERT INTO approval_events
               (actor, measure, entity_id, approved, tab_id, subtab_id,
                asset_id, file_role)
           SELECT NULL, 'file', f.id, false, s.tab_id, a.subtab_id,
                  f.asset_id, f.role
           FROM files f JOIN assets a ON a.id = f.asset_id
           JOIN subtabs s ON s.id = a.subtab_id
           WHERE f.id = %s AND f.approved""", (file_id,))


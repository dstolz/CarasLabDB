"""Read tools for the IACUC protocols: the protocols, who is on which, and how many.

Only the per-tool docstrings reach the calling LLM, so the envelope and
None-filter notes are repeated in each one rather than stated once here.
"""

from .. import db
from . import READ_ONLY, OptText


def register(app):
    @app.tool(annotations=READ_ONLY)
    def get_protocols(
        code: OptText = None,
        limit: int = db.DEFAULT_LIMIT,
    ) -> dict:
        """List the IACUC protocols (lab.protocol), ordered by code.

        Each row: code (e.g. "R-JUN-22-31"), title, description,
        approved_on, expires_on (dates; null when not recorded), created_at,
        created_by (the person named as creator), created_login (the
        database login that added it), and is_expired -- the database's answer now
        (lab.fn_protocol_expired): a protocol is in force through its
        expires_on date, and expired from the day after, by the calendar
        date in America/New_York whatever the time zone of the session;
        null when expires_on is not recorded (an unrecorded date is never
        taken as passed).

        The approved number of animals per species, and how many have been
        used: get_protocol_usage. Who is on a protocol now:
        get_protocol_assignments(protocol_code=...).

        code is matched exactly, case included. A filter left out (or null)
        is not applied -- it never means "IS NULL". Returns {"row_count",
        "limit", "truncated", "rows"}; `truncated` true means more rows
        matched than were returned (raise `limit`, max 1000).
        """
        where, params = ("", []) if code is None else (" WHERE p.code = %s", [code])
        sql = ("SELECT p.*, lab.fn_protocol_expired(p.expires_on) AS is_expired "
               f"FROM lab.protocol p{where} ORDER BY p.{db.DEFAULT_ORDER_BY['lab.protocol']}")
        return db.fetch_limited(sql, params, limit=limit)

    @app.tool(annotations=READ_ONLY)
    def get_protocol_assignments(
        subject_id: OptText = None,
        protocol_code: OptText = None,
        current_only: bool = True,
        limit: int = db.DEFAULT_LIMIT,
        cursor: OptText = None,
    ) -> dict:
        """List which IACUC protocol each subject is on, or the whole assignment log.

        Which protocol an animal is on is an append-only log
        (lab.protocol_assignment): moving an animal to another protocol adds
        a row, and an assignment entered in error is withdrawn by a separate
        row, never deleted.

        current_only=True (the default) reads
        lab.protocol_assignment_current: ONE row per subject, its protocol
        now -- its latest assignment, in the order the database took them,
        that has not been withdrawn. It hides every earlier assignment and
        every withdrawn one; subjects that were never assigned are not
        listed. protocol_code then answers "who is on this protocol now".
        Endpointed (dead) animals are listed too; get_subject_current says
        which are.

        current_only=False reads lab.protocol_assignment_history: every
        assignment ever made, withdrawn ones included, each with
        is_withdrawn, is_current (it is the subject's protocol now) and, for
        a withdrawn one, withdrawal_id, withdrawal_reason, withdrawn_at,
        withdrawn_by, withdrawn_login. A withdrawn row is not in force:
        never read it as the subject's protocol.

        Each row also has assignment_id, subject_id, protocol_code,
        assigned_on (the date the record gives; null means the record gives
        no date, e.g. rows imported from the Master Log -- not "today"),
        note, attributes (where the row came from), assigned_at (when the
        database took it), assigned_by (person_id) and assigned_login.

        subject_id and protocol_code are matched exactly, case included. A
        filter left out (or null) is not applied -- it never means "IS
        NULL". Ordered by subject_id, then assignment_id (oldest first).
        Returns {"row_count", "limit", "truncated", "next_cursor", "rows"}.
        `truncated` true means more rows matched than were returned: call
        again with the same arguments and cursor=<next_cursor> for the next
        page (null when nothing is left); `limit` (max 1000) caps each page.
        """
        table = ("lab.protocol_assignment_current" if current_only
                 else "lab.protocol_assignment_history")
        return db.select_from(table, {"subject_id": subject_id, "protocol_code": protocol_code},
                              limit=limit, paged=True, cursor=cursor)

    @app.tool(annotations=READ_ONLY)
    def get_protocol_usage(
        protocol_code: OptText = None,
        species_code: OptText = None,
        limit: int = db.DEFAULT_LIMIT,
    ) -> dict:
        """How each IACUC protocol is used, per species (lab.protocol_usage).

        One row per (protocol, species) that has an approved number or an
        animal assigned; a protocol with neither has no row. Columns:
        protocol_code, species_code; approved_n -- the number of animals of
        the species the protocol is approved for, as typed in from the
        approval letter, null when none is recorded for that species;
        n_ever_assigned -- the distinct subjects of the species ever
        assigned to the protocol and not withdrawn, alive or dead, on it now
        or moved on (what approved_n counts; a subject assigned twice counts
        once); n_current_alive -- those whose protocol now is this one and
        that are not endpointed (no active endpoint event); n_remaining --
        approved_n minus n_ever_assigned, negative when the protocol has
        more animals than approved, null without approved_n; limit_note.

        The species is the subject's species_code. Subjects with no species
        recorded are a row of their own with species_code null, which no
        approved number can apply to; a species_code filter does not match
        that row. get_integrity_report reports a protocol over its approved
        number (protocol_limit_exceeded, error) and subjects of a species
        with no approved number recorded (protocol_limit_exceeded, warning).

        protocol_code and species_code are matched exactly. A filter left
        out (or null) is not applied -- it never means "IS NULL". Ordered by
        protocol_code, then species_code (null last). Returns {"row_count",
        "limit", "truncated", "rows"}; `truncated` true means more rows
        matched than were returned (raise `limit`, max 1000).
        """
        return db.select_from("lab.protocol_usage", {
            "protocol_code": protocol_code, "species_code": species_code,
        }, limit=limit)

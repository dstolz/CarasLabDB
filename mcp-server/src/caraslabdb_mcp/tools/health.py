"""Read tool for the database's own integrity report."""

from .. import db
from . import READ_ONLY


def register(app):
    @app.tool(annotations=READ_ONLY)
    def get_integrity_report(limit: int = db.DEFAULT_LIMIT) -> dict:
        """Run lab.fn_check_integrity(), the database's health check.

        An empty result means healthy. Each row is (severity, check_name,
        subject, detail): severity is "error" or "warning", and subject is the
        id (or storage_root:path, or protocol code) of the offending row.
        The 20 checks (protocol_limit_exceeded has two severities):

        - event_missing_detail (error): a typed event with no detail row.
        - artifact_verification_failed (error): the latest checksum check of
          a present artifact's file was "missing" or "mismatch". By file,
          not by row: the check follows the file across corrections. A
          file recorded as replaced, moved or deleted (see
          get_artifact_dispositions) is not present and is not reported.
        - tag_cardinality_violation (error): an entity has more than one
          current tag in a single-valued namespace.
        - event_missing_subject (warning): a non-analysis event with no
          subject (rows predating that rule).
        - event_recorded_before_occurred (warning): occurred_at is more than a
          day after recorded_at, usually a client clock or time-zone bug.
        - artifact_never_verified (warning): the file of a present artifact
          has never been checked (again by file).
        - artifact_producer_superseded (warning): an active artifact still
          attached to an event that has been corrected.
        - artifact_producer_retracted (warning): an active artifact whose
          producing event (in its current version) was retracted; the
          detail gives the retraction reason.
        - artifact_event_mismatch (warning): an active artifact filed under
          a different subject or session than the event that produced it.
        - tag_not_carried_forward (warning): a correction whose predecessor
          has current tags that were never copied onto it.
        - input_not_carried_forward (warning): a correction that declares no
          inputs although the event it replaced consumed artifacts, so
          lineage through it stops.
        - input_retracted (warning): an active event that consumed an
          artifact (in its current version) since retracted.
        - duplicate_active_path (warning): two present artifacts at one
          path; usually a file overwritten without a "replaced" disposition.
        - disposed_file_found (warning): a file recorded as replaced, moved
          or deleted that a later checksum check found at its path, intact.
        - observation_invalid (warning): an active form entry (an
          observation event) whose current values break the rules of the
          form version it was made on, e.g. a required value unset since.
        - form_variable_retired (warning): a version of a form that subject
          forms use has a field stored under a retired variable, so new
          entries with that field are refused; subject is the form and its
          version.
        - scan_directory_overlap (warning): two directories of the NAS
          search list (get_scan_directories), neither switched off, that
          are the same directory or lie one inside the other; their files
          would be read under two layouts.
        - birth_parents_disagree_with_litter (warning): an active birth
          event whose dam or sire is not the one of the breeder pair its
          litter is of (see get_litters, get_breeder_pairs); a parent one
          side does not record is not a disagreement.
        - protocol_limit_exceeded (error): more distinct subjects of a
          species have been assigned to an IACUC protocol (and not
          withdrawn) than it is approved for; subject is the protocol code,
          one row per species (see get_protocol_usage).
        - protocol_limit_exceeded (warning): subjects assigned to a
          protocol that has no approved number recorded for their species,
          or whose species is not recorded: the count cannot be checked.
        - subject_protocol_expired (error): a subject that is not
          endpointed whose protocol now has expired (in force through its
          expires_on date, by the date in America/New_York).

        Errors are listed first, then by check_name and subject. Returns
        {"row_count", "limit", "truncated", "rows"}; `truncated` true means
        more problems exist than were returned (raise `limit`, max 1000).
        """
        sql = (
            "SELECT severity, check_name, subject, detail "
            "FROM lab.fn_check_integrity() "
            "ORDER BY (severity = 'error') DESC, check_name, subject, detail"
        )
        return db.fetch_limited(sql, [], limit=limit)

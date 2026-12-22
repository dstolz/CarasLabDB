"""Read tools for artifacts (files on the NAS) and their consumption/verification records."""

import re
from typing import Optional

from .. import db
from . import READ_ONLY, OptText

# The white space lab.fn_normalized_path trims: space, tab, LF, CR, FF, VT.
_PATH_SPACE = " \t\n\r\f\x0b"


def normalized_path(value):
    """VALUE spelled as lab.fn_normalized_path spells a path, step for step:
    backslashes to '/', the white space at either end trimmed, runs of '/'
    made one, '.' segments removed, a trailing '/' removed. The integration
    tests hold it equal to the database's function."""
    value = value.replace("\\", "/").strip(_PATH_SPACE)
    value = re.sub(r"/{2,}", "/", value)
    value = re.sub(r"^(\./)+", "", value)
    value = re.sub(r"/\.(?=/|\Z)", "", value)
    return re.sub(r"/\Z", "", value)


def _path(value, name, prefix=False):
    """A path filter as the database stores paths (lab.fn_normalized_path).

    A prefix only has its backslashes made '/' and its ends trimmed: removing
    its trailing '/' would widen the match ("G-1/" to "G-1", which matches
    "G-10/"). A blank path is refused: as a prefix it would match every file.
    """
    if value is None:
        return None
    if prefix:
        value = value.replace("\\", "/").strip(_PATH_SPACE)
    else:
        value = normalized_path(value)
    if not value:
        raise ValueError(f"{name} must not be empty; leave it out to apply no filter.")
    return value


def register(app):
    @app.tool(annotations=READ_ONLY)
    def get_artifacts(
        artifact_id: OptText = None,
        produced_by_event_id: OptText = None,
        subject_id: OptText = None,
        session_id: OptText = None,
        role: OptText = None,
        checksum: OptText = None,
        supersedes: OptText = None,
        storage_root_id: Optional[int] = None,
        relative_path: OptText = None,
        relative_path_prefix: OptText = None,
        format: OptText = None,
        created_from: OptText = None,
        created_before: OptText = None,
        tags: Optional[list[str]] = None,
        any_tags: Optional[list[str]] = None,
        none_tags: Optional[list[str]] = None,
        active_only: bool = True,
        present_only: bool = False,
        limit: int = db.DEFAULT_LIMIT,
        cursor: OptText = None,
    ) -> dict:
        """List artifacts (checksummed files on the NAS produced by an event).

        By default reads lab.artifact_active: current rows only, i.e.
        artifacts that no correction has replaced and that have not been
        retracted (withdrawn as registered in error; see get_retractions).
        With active_only=False it reads lab.artifact_version, the full
        history, and every row then carries `is_current` (false for a row
        that was corrected away or retracted), `superseded_by` (the
        artifact_id of the correction that replaced it, else null) and
        `is_retracted` -- never treat a row with is_current=false as the
        current facts. Each row's own `supersedes` is the artifact_id it
        replaced; to find the correction of artifact X use supersedes=X with
        active_only=False. Ordered newest-first by created_at, then
        artifact_id.

        present_only=True keeps only files that are where their row says
        (lab.artifact_present): active rows whose file has not been recorded
        as replaced, moved or deleted since (see get_artifact_dispositions).
        Use it to answer "where is this file now"; an active row that is not
        present is still a true record of what was produced, and analyses
        that read it still point at it. present_only needs active_only=True.

        "Which artifact is this file?": a file is identified by
        storage_root_id (see get_storage_roots) plus relative_path, the path
        under that root with forward slashes and no leading slash, e.g.
        "SUBJ-ID-0421/sess01/raw.dat". relative_path is matched exactly, case
        included, after backslashes are turned into forward slashes and
        surrounding whitespace is removed (the database stores paths that
        way, so a Windows path such as "SUBJ-ID-0421\\sess01\\raw.dat" can be
        passed as is -- but strip the storage root's own part, e.g. the
        drive or share, first). relative_path_prefix lists everything under
        a folder ("SUBJ-ID-0421/sess01/"); it is normalised the same way and
        matched literally ("_" and "%" are ordinary characters, not
        wildcards). format is the file-format code ("dat", "npy", ...),
        matched exactly. Or pass the file's checksum.

        checksum is a hex digest; case and surrounding whitespace are
        ignored (the database stores checksums lower-case), so the output of
        any hashing tool can be passed as is. subject_id and role are matched
        exactly, case included.

        created_from (inclusive) and created_before (exclusive) bound
        created_at, the time the file was registered. Each is an ISO-8601
        date or timestamp; a value without a UTC offset is read in the
        database session's time zone.

        A filter left out (or null) is simply not applied -- it does not
        mean "where this column IS NULL".

        Tag filters (current tags only; see get_tag_namespaces / get_tags):
        `tags` = the artifact must have ALL of these, `any_tags` = at least
        ONE of these, `none_tags` = NONE of these. A tag is `namespace:value`,
        lowercase (e.g. ["stage:raw", "qc:pass"]); a bare tag with no colon
        means `tag:<x>`; "namespace:*" matches any tag in that namespace
        (none_tags=["qc:*"] = not yet QC'd). Unset or empty lists are not
        applied. A tag that is not registered, or whose namespace does not
        exist or does not apply to artifacts, is an error naming the tag --
        never an empty or unfiltered result.

        Returns {"row_count", "limit", "truncated", "next_cursor", "rows"}.
        `truncated` true means more rows matched than were returned: to get
        the next page call again with the same arguments and
        cursor=<next_cursor> (null when nothing is left); `limit` (max 1000)
        caps each page. For counts and total sizes use
        get_counts(question="artifacts_by_role").
        """
        if checksum is not None:
            # Stored lower-case (trg_artifact_normalize); PowerShell's
            # Get-FileHash, for one, prints upper-case.
            checksum = checksum.strip().lower()
        relative_path = _path(relative_path, "relative_path")
        relative_path_prefix = _path(relative_path_prefix, "relative_path_prefix", prefix=True)
        if present_only and not active_only:
            raise ValueError("present_only=True needs active_only=True: only a current "
                             "row's file can be present.")
        table = "lab.artifact_active" if active_only else "lab.artifact_version"
        if present_only:
            table = "lab.artifact_present"
        return db.select_from(table, {
            "artifact_id": artifact_id, "produced_by_event_id": produced_by_event_id,
            "subject_id": subject_id, "session_id": session_id,
            "role": role, "checksum": checksum, "supersedes": supersedes,
            "storage_root_id": storage_root_id, "relative_path": relative_path,
            "format": format,
        }, limit=limit, order_by=db.ORDER_BY_ARTIFACT,
            time_ranges={"created_at": (created_from, created_before)},
            prefix_filters={"relative_path": relative_path_prefix},
            tag_filters=("artifact", tags, any_tags, none_tags), paged=True, cursor=cursor)

    @app.tool(annotations=READ_ONLY)
    def get_event_inputs(
        event_id: OptText = None,
        artifact_id: OptText = None,
        limit: int = db.DEFAULT_LIMIT,
    ) -> dict:
        """List event<->artifact consumption edges (what artifacts an event read).

        Reads lab.event_input exactly as recorded, superseded and retracted rows included:
        there is no active_only toggle. An edge names the event and artifact
        rows that existed when it was written, so after a correction the
        edges of the superseded event remain next to those re-declared on
        its correction (the same consumption then appears under both event
        ids), and an edge may point at an artifact row that has since been
        corrected. Looking up the current row's id can therefore return
        nothing. For "what did this come from / what was made from this"
        use get_artifact_lineage, which follows corrections; use this tool
        for the edges as written, and get_events / get_artifacts with
        active_only=False to see whether an id is current.
        recorded_login and recorded_at are the login that added the edge and
        when, both set by the database (on the edges of a correction, the
        correction's own).

        A filter left out (or null) is simply not applied -- it does not
        mean "where this column IS NULL". Ordered by event_id, artifact_id.
        Calling with neither id set walks the whole consumption table, so
        results are capped; see `truncated` in the returned {"row_count",
        "limit", "truncated", "rows"} envelope.
        """
        return db.select_from("lab.event_input", {
            "event_id": event_id, "artifact_id": artifact_id,
        }, limit=limit)

    @app.tool(annotations=READ_ONLY)
    def get_artifact_verifications(
        artifact_id: OptText = None,
        latest_per_file: bool = False,
        limit: int = db.DEFAULT_LIMIT,
        cursor: OptText = None,
    ) -> dict:
        """List checksum verifications of artifacts (status ok/missing/mismatch).

        By default this is the verification log
        (lab.artifact_verification_history), newest first by verified_at
        (then verification_id), each row recorded against one artifact row:
        one row per change of a file's result, `verified_at` /
        `verified_by` when and by whom the result was first found. A check
        that finds the file's latest result again adds no row; it is
        counted as a repeat of that result: `n_checks` is how many checks
        found it, and `last_verified_at` / `last_verified_by` /
        `last_verified_login` the latest of them (the row's own when it was
        never repeated). A
        check belongs to the file, though, and a correction gives the same
        file a new artifact row -- so the log for the current row's id can
        be empty although the file was checked.

        latest_per_file=True answers "what is the latest check of this
        file" instead (lab.artifact_verification_latest): one row per
        artifact whose file has ever been checked, taken across every
        artifact row describing the same file (same storage root, path and
        checksum), with `verified_artifact_id` naming the row the check was
        recorded against, `verified_at` / `verified_by` the latest check that
        found the current result, `result_since` when it was first found and
        `n_checks` how many checks found it. An artifact with no row there has
        never been verified. Ordered by artifact_id.

        artifact_id left out (or null) means "do not filter" -- i.e. every
        artifact. Returns {"row_count", "limit", "truncated", "next_cursor",
        "rows"}: `truncated` true means more rows matched than were
        returned; call again with the same arguments and
        cursor=<next_cursor> for the next page (`limit`, max 1000, caps each
        page).
        """
        if latest_per_file:
            return db.select_from("lab.artifact_verification_latest", {
                "artifact_id": artifact_id,
            }, limit=limit, paged=True, cursor=cursor)
        return db.select_from("lab.artifact_verification_history", {
            "artifact_id": artifact_id,
        }, limit=limit, order_by=db.ORDER_BY_VERIFICATION, paged=True, cursor=cursor)

    @app.tool(annotations=READ_ONLY)
    def get_artifact_dispositions(
        artifact_id: OptText = None,
        disposition: OptText = None,
        latest_per_file: bool = False,
        limit: int = db.DEFAULT_LIMIT,
        cursor: OptText = None,
    ) -> dict:
        """List what became of registered files: replaced, moved, deleted, restored.

        An artifact row is a permanent record that a file with these bytes
        was produced at this path. When the file is later overwritten (a
        step run again: "replaced"), moved elsewhere ("moved") or removed
        ("deleted"), a disposition records it (lab.artifact_disposition);
        "restored" says the same bytes are back. The artifact row stays
        active -- it is neither a correction nor a retraction, and lineage
        through it is unchanged -- but it leaves get_artifacts(
        present_only=True). successor_artifact_id names the row for the new
        bytes at the same path (replaced) or for the same bytes at the new
        path (moved). Rows carry disposition_id, artifact_id, disposition,
        successor_artifact_id, occurred_at (when it happened to the file),
        recorded_at, recorded_by (person_id), note, attributes and
        recorded_login.

        A disposition belongs to the file (storage root, path, checksum),
        and a correction gives the same file a new artifact row, so the log
        for the current row's id can be empty although its file was moved.
        latest_per_file=True answers "what is the state of this file now"
        instead (lab.artifact_disposition_latest): one row per artifact whose
        file has a disposition, taken across every row describing the file,
        with disposed_artifact_id naming the row it was recorded against.
        An artifact with no row there has never been disposed of.

        disposition is one of "replaced", "moved", "deleted", "restored"
        (anything else is an error). A filter left out (or null) is not
        applied. The log is ordered newest first by disposition_id;
        latest_per_file by artifact_id. Returns {"row_count", "limit",
        "truncated", "next_cursor", "rows"}; for the next page call again
        with cursor=<next_cursor> (`limit`, max 1000, caps each page).
        """
        if disposition is not None and disposition not in (
                "replaced", "moved", "deleted", "restored"):
            raise ValueError(
                f"disposition must be 'replaced', 'moved', 'deleted' or 'restored', "
                f"got {disposition!r}.")
        if latest_per_file:
            return db.select_from("lab.artifact_disposition_latest", {
                "artifact_id": artifact_id, "disposition": disposition,
            }, limit=limit, paged=True, cursor=cursor)
        return db.select_from("lab.artifact_disposition", {
            "artifact_id": artifact_id, "disposition": disposition,
        }, limit=limit, order_by=db.ORDER_BY_DISPOSITION, paged=True, cursor=cursor)

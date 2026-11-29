"""The directories tools/import_nas_files.py searches for new files, and its logs."""

from __future__ import annotations

import re
from typing import Any

from . import _values as V
from ._errors import CarasLabDBError
from ._reference import _apply_clear, _set
from ._rows import Rows

_MODES = ("off", "report", "register")
_WINDOW_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _scan_window(start: Any, end: Any) -> tuple[str | None, str | None]:
    """Check a directory's search window before anything is sent.

    Both or neither; each a time of day written HH:mm, 00:00 to 23:59, and
    not the same time. Returned trimmed, as the text the time columns are
    sent. Raises "invalidWindow".
    """
    start, end = V.as_text(start, "window_start"), V.as_text(end, "window_end")
    if (start is None) != (end is None):
        raise CarasLabDBError(
            "invalidWindow",
            "Give both window_start and window_end, or neither: the window is [start, end) "
            "in the directory's time zone.")
    if start is None:
        return None, None
    start, end = start.strip(), end.strip()
    for name, value in (("window_start", start), ("window_end", end)):
        if not _WINDOW_RE.fullmatch(value):
            raise CarasLabDBError(
                "invalidWindow",
                f"{name} must be a time of day written HH:mm, 00:00 to 23:59 (got '{value}').")
    if start == end:
        raise CarasLabDBError(
            "invalidWindow",
            f"window_start and window_end are both {start}, which leaves no time to search. "
            "For any time of day give neither.")
    return start, end


class Scans:
    """Mixin: lab.scan_directory and the scan logs."""

    def get_scan_layouts(self) -> Rows:
        """The layouts a listed directory can have (lab.scan_layout): code, label."""
        return self._select_from("scan_layout", order_by="code")

    def can_edit_scan_directories(self) -> dict:
        """Whether this login may add / change listed directories.

        Returns a dict: insert (INSERT on lab.scan_directory), update
        (UPDATE on it) and login (the role the answer is for: current_user,
        whose privileges PostgreSQL checks when a statement runs).
        design_docs/grants.sql withholds both from lab_rw; a member reads
        the list all the same.
        """
        table = self._t("scan_directory")
        row = self._fetch(
            "SELECT has_table_privilege(current_user, %s, 'INSERT') AS can_insert, "
            "has_table_privilege(current_user, %s, 'UPDATE') AS can_update, "
            "current_user::text AS login", [table, table])[0]
        return {"insert": row["can_insert"], "update": row["can_update"], "login": row["login"]}

    def get_scan_directories(self, *, scan_directory_id: int | None = None,
                             storage_root_id: int | None = None,
                             mode: str | None = None) -> Rows:
        """The directories searched for new files, with their schedule.

        Reads lab.scan_directory_status: one row per listed directory, as
        lab.fn_scan_status gives it at the database's now() (due_at, is_due,
        is_overdue, is_running, n_pending, n_held, the latest run ...). The
        window comes back as 'HH:mm' text (window_start_text,
        window_end_text). No client does arithmetic on the schedule.
        Ordered by storage root name, path and id.
        """
        V.check_member(mode, _MODES, "mode")
        return self._select_from(
            "scan_directory_status",
            {"scan_directory_id": V.as_integer(scan_directory_id, "scan_directory_id"),
             "storage_root_id": V.as_integer(storage_root_id, "storage_root_id"),
             "mode": mode},
            order_by="storage_root, relative_path, scan_directory_id")

    def add_scan_directory(self, *, storage_root_id: int, relative_path: str, layout: str,
                           time_zone: str, scan_interval_min: int,
                           window_start: str | None = None, window_end: str | None = None,
                           min_age_min: int | None = None, mode: str | None = None,
                           rig: str | None = None, pair_with: int | None = None,
                           notes: str | None = None, created_by: str | None = None) -> int:
        """List a directory to be searched for new files; returns its scan_directory_id.

        Only the schema owner, or a login the owner grants INSERT on
        lab.scan_directory to, may do this (can_edit_scan_directories); for
        anyone else the database refuses it. layout is a code of
        lab.scan_layout; time_zone a name the server knows
        ("America/New_York"); scan_interval_min whole minutes between
        searches; window_start / window_end the hours it may be searched as
        "HH:mm" text, both or neither; min_age_min the minutes a group must
        be seen unchanged; mode "off", "report" (the default) or "register".

        The window, the mode and the whole-minute numbers are checked here.
        The rest is the database's: a directory equal to or nested with
        another one of the root that is not 'off', an unknown time zone,
        layout or root.
        """
        V.check_member(mode, _MODES, "mode")
        start, end = _scan_window(window_start, window_end)
        values = {
            "storage_root_id": V.as_integer(storage_root_id, "storage_root_id"),
            "relative_path": V.as_text(relative_path, "relative_path"),
            "layout": V.as_text(layout, "layout"),
            "time_zone": V.as_text(time_zone, "time_zone"),
            "scan_interval_min": V.as_integer(scan_interval_min, "scan_interval_min",
                                              minimum=1)}
        for name, value in values.items():
            if value is None:
                raise V.invalid(f"{name} is required.")
        _set(values, "window_start", start)
        _set(values, "window_end", end)
        _set(values, "min_age_min", V.as_integer(min_age_min, "min_age_min", minimum=0))
        _set(values, "mode", mode)
        _set(values, "rig", V.as_text(rig, "rig"))
        _set(values, "pair_with", V.as_integer(pair_with, "pair_with"))
        _set(values, "notes", V.as_text(notes, "notes"))
        _set(values, "created_by", self._by(created_by, "created_by"))
        return self._insert_returning("scan_directory", values, "scan_directory_id")

    def update_scan_directory(self, scan_directory_id: int, *,
                              storage_root_id: int | None = None,
                              relative_path: str | None = None, layout: str | None = None,
                              time_zone: str | None = None,
                              scan_interval_min: int | None = None,
                              window_start: str | None = None, window_end: str | None = None,
                              min_age_min: int | None = None, mode: str | None = None,
                              rig: str | None = None, pair_with: int | None = None,
                              notes: str | None = None, clear: Any = None) -> None:
        """Change a listed directory in place (lab.row_history records the change).

        Only the arguments supplied are changed. clear= names what to set to
        NULL, any of "window" (both window times: search at any time of
        day), "rig", "pair_with", "notes". Once the directory has been
        searched, its storage root, path, layout and time zone are frozen:
        the database refuses to change them. An id that matches no directory
        raises "scanDirectoryNotFound".
        """
        V.check_member(mode, _MODES, "mode")
        start, end = _scan_window(window_start, window_end)
        clearable = ("window", "rig", "pair_with", "notes")
        to_clear = V.unique_in_order(V.as_list(clear))
        if any(c not in clearable for c in to_clear):
            raise V.invalid("clear must name columns from: " + ", ".join(clearable) + ".")
        columns = []
        for name in to_clear:
            columns.extend(("window_start", "window_end") if name == "window" else (name,))

        values: dict = {}
        _set(values, "storage_root_id", V.as_integer(storage_root_id, "storage_root_id"))
        _set(values, "relative_path", V.as_text(relative_path, "relative_path"))
        _set(values, "layout", V.as_text(layout, "layout"))
        _set(values, "time_zone", V.as_text(time_zone, "time_zone"))
        _set(values, "scan_interval_min",
             V.as_integer(scan_interval_min, "scan_interval_min", minimum=1))
        _set(values, "window_start", start)
        _set(values, "window_end", end)
        _set(values, "min_age_min", V.as_integer(min_age_min, "min_age_min", minimum=0))
        _set(values, "mode", mode)
        _set(values, "rig", V.as_text(rig, "rig"))
        _set(values, "pair_with", V.as_integer(pair_with, "pair_with"))
        _set(values, "notes", V.as_text(notes, "notes"))
        _apply_clear(values, columns, ("window_start", "window_end", "rig", "pair_with", "notes"))
        scan_directory_id = V.as_integer(scan_directory_id, "scan_directory_id")
        if self._update("scan_directory", values, "scan_directory_id", scan_directory_id) == 0:
            raise CarasLabDBError(
                "scanDirectoryNotFound", f"No scan directory with id {scan_directory_id}.")

    def get_scan_runs(self, *, scan_directory_id: int | None = None,
                      limit: int | None = 100) -> Rows:
        """The runs of the directory search, each with its result, newest first.

        Reads lab.scan_run (one row when a run of one directory starts) with
        its lab.scan_run_result (one row when it ends). has_result says
        whether the run has ended; is_running that it has no result yet and
        started less than 24 hours ago; the result columns are None for a
        run that has none. details is JSON text. limit caps the number of
        rows (default 100; None or 0 = no cap).
        """
        params: list = []
        where = ""
        if V.is_provided(scan_directory_id):
            where = " WHERE r.scan_directory_id = %s"
            params.append(V.as_integer(scan_directory_id, "scan_directory_id"))
        sql = (
            "SELECT r.scan_run_id, r.scan_directory_id, r.command, r.mode, r.due_at, "
            "r.started_at, r.tool_version, r.host, r.run_login, "
            "(x.scan_run_id IS NOT NULL) AS has_result, "
            "(x.scan_run_id IS NULL AND r.started_at > now() - make_interval(mins => 24 * 60)) "
            "AS is_running, "
            "x.finished_at, x.outcome, x.files_listed, x.files_unchanged, x.files_pending, "
            "x.files_registered, x.files_known, x.files_held, x.files_ignored, x.files_cleared, "
            "x.groups_registered, x.groups_waiting, x.groups_held, x.bytes_read, x.message, "
            "x.details::text AS details "
            f"FROM {self._t('scan_run')} r LEFT JOIN {self._t('scan_run_result')} x "
            f"ON x.scan_run_id = r.scan_run_id{where} ORDER BY r.scan_run_id DESC")
        limit = V.as_integer(limit, "limit", minimum=0)
        if limit:
            sql += f" LIMIT {limit}"
        return self._fetch(sql, params)

    def get_scan_files(self, *, storage_root_id: int | None = None,
                       path_prefix: str | None = None, status: str | None = None,
                       scan_run_id: int | None = None, latest_per_file: bool = True) -> Rows:
        """The scan memory: what the directory search last saw of each file.

        With latest_per_file=True (the default) reads lab.scan_file_latest:
        one row per (storage root, path), its latest row. With False reads
        the whole log, lab.scan_file. status is 'pending', 'registered',
        'known', 'held' or 'cleared'; reason_code and reason say why a file
        is held. path_prefix keeps paths that start with that text, compared
        exactly. mtime_ns comes back as text, as in the MATLAB class.
        Ordered by storage root, path and scan_file_id.
        """
        V.check_member(status, ("pending", "registered", "known", "held", "cleared"), "status")
        clauses, params = [], []
        if V.is_provided(storage_root_id):
            clauses.append("f.storage_root_id = %s")
            params.append(V.as_integer(storage_root_id, "storage_root_id"))
        if V.is_provided(path_prefix):
            # starts_with, never LIKE: '_' and '%' are ordinary characters in a path.
            clauses.append("starts_with(f.relative_path, %s)")
            params.append(V.as_text(path_prefix, "path_prefix"))
        if V.is_provided(status):
            clauses.append("f.status = %s")
            params.append(status)
        if V.is_provided(scan_run_id):
            clauses.append("f.scan_run_id = %s")
            params.append(V.as_integer(scan_run_id, "scan_run_id"))
        source = self._t("scan_file_latest" if V.flag_or(latest_per_file, True) else "scan_file")
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        return self._fetch(
            "SELECT f.scan_file_id, f.scan_run_id, f.storage_root_id, f.relative_path, "
            "f.size_bytes, f.mtime_ns::text AS mtime_ns, f.group_key, f.status, f.reason_code, "
            "f.reason, f.artifact_id, r.scan_directory_id, r.started_at AS seen_at "
            f"FROM {source} f JOIN {self._t('scan_run')} r ON r.scan_run_id = f.scan_run_id"
            f"{where} ORDER BY f.storage_root_id, f.relative_path, f.scan_file_id", params)

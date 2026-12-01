"""Status files of the scheduled tasks, for the dashboard.

A tool given --status-dir DIR writes DIR/<task>.json when it finishes,
whatever the outcome (a usage error and an unexpected exception included,
with the exit code the tool then exits with). Without --status-dir nothing
is written. The file is one UTF-8 JSON object with exactly these keys:

    format             "caraslabdb-task-status/1"
    task               the task's name (DEFAULT_STALE_HOURS lists them)
    host               socket.gethostname()
    started_at         UTC, ISO 8601 with microseconds and +00:00
    finished_at        the same form
    exit_code          the process's exit code
    ok                 true exactly when exit_code is 0
    summary            one line of plain text, at most 500 characters
    stale_after_hours  after how many hours without a new file the task
                       counts as not running (--status-stale-hours H, a
                       whole number > 0, else the task's default)

It is written atomically: DIR/.<task>.json.<pid>.tmp, flushed and fsynced,
then os.replace onto DIR/<task>.json, so a reader sees the old file or the
new one, never part of one. DIR must exist (it is not created). A file that
cannot be written is a warning on stderr; it never changes the exit code.
The folder holds no secrets: the summaries name files, counts and errors.

Use, in a tool run as `python tools/<tool>.py` (a sibling import):

    import task_status

    def body(run, argv):
        parser = argparse.ArgumentParser(...)
        task_status.add_arguments(parser)
        args = run.parse_args(parser, argv)   # notes --status-dir; a usage
                                               # error becomes the summary
        ...
        run.summary = "what a person needs to know"
        return 0                               # the exit code

    def main(argv=None):
        return task_status.run_task("backup", body, argv)

A tool that leaves with sys.exit(code) is recorded with that code; raise
task_status.Exit(code, summary) to leave with a summary as well. A tool
that only needs the file can call write_status() itself. Standard library
only.
"""

import argparse
import datetime
import json
import os
import re
import socket
import sys
import time

FORMAT = "caraslabdb-task-status/1"
SUMMARY_MAX = 500

# Task names and after how many hours without a new status file each counts
# as stale. Shared with the dashboard and the other tools: add, never rename.
DEFAULT_STALE_HOURS = {
    "backup": 26,
    "backup_check": 26,
    "verify_artifacts": 192,
    "base_backup": 192,
    "wal_check": 26,
    "forms_csv_rebuild": 26,
    "schema_drift": 26,
}

_TASK_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


def utc_now():
    """The current time, zoned UTC."""
    return datetime.datetime.now(datetime.timezone.utc)


def iso_utc(moment):
    """MOMENT (a zoned datetime) as UTC ISO 8601 with microseconds and +00:00."""
    if moment.tzinfo is None:
        raise ValueError("a status time must be zoned")
    return moment.astimezone(datetime.timezone.utc).isoformat(timespec="microseconds")


def one_line(text):
    """TEXT as one line of plain text of at most SUMMARY_MAX characters:
    control characters and runs of white space become one space."""
    text = re.sub(r"[\x00-\x1f\x7f-\x9f\s]+", " ", str(text)).strip()
    if len(text) > SUMMARY_MAX:
        text = text[:SUMMARY_MAX - 3].rstrip() + "..."
    return text


def stale_hours(value):
    """argparse type of --status-stale-hours: a whole number > 0."""
    if not re.fullmatch(r"\s*[0-9]+\s*", value or "") or int(value) < 1:
        raise argparse.ArgumentTypeError("needs a whole number of hours > 0, not %r" % value)
    return int(value)


def add_arguments(parser):
    """Add --status-dir and --status-stale-hours to PARSER."""
    parser.add_argument("--status-dir", metavar="DIR",
                        help="when finished, write DIR/<task>.json for the dashboard "
                             "(the folder must exist)")
    parser.add_argument("--status-stale-hours", type=stale_hours, metavar="H",
                        help="hours after which the dashboard counts the task as stale "
                             "(whole number > 0; default: the task's own)")


def status_document(task, started_at, exit_code, summary, stale_after_hours=None,
                    finished_at=None, host=None):
    """The status object (a dict in the contract's key order)."""
    if not _TASK_NAME.match(task or ""):
        raise ValueError("task name %r: use lower-case letters, digits and _" % task)
    if stale_after_hours is None:
        if task not in DEFAULT_STALE_HOURS:
            raise ValueError("task %r has no default stale_after_hours; give one" % task)
        stale_after_hours = DEFAULT_STALE_HOURS[task]
    if isinstance(stale_after_hours, bool) or int(stale_after_hours) != stale_after_hours \
            or stale_after_hours < 1:
        raise ValueError("stale_after_hours must be a whole number > 0")
    exit_code = int(exit_code)
    if finished_at is None:
        finished_at = utc_now()
    # Both times come from the wall clock, which can step back during a task
    # (NTP, by hand): a file never says it finished before it started.
    if iso_utc(finished_at) < iso_utc(started_at):
        finished_at = started_at
    return {
        "format": FORMAT,
        "task": task,
        "host": host if host is not None else socket.gethostname(),
        "started_at": iso_utc(started_at),
        "finished_at": iso_utc(finished_at),
        "exit_code": exit_code,
        "ok": exit_code == 0,
        "summary": one_line(summary),
        "stale_after_hours": int(stale_after_hours),
    }


def _fsync_directory(path):
    if os.name == "nt":
        return                    # Windows cannot open a directory to sync it
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def write_status(status_dir, task, started_at, exit_code, summary, stale_after_hours=None,
                 finished_at=None):
    """Write STATUS_DIR/<task>.json atomically. Returns its path, or None when
    STATUS_DIR is None or the file could not be written (a warning on stderr
    then). Never raises."""
    if not status_dir:
        return None
    try:
        document = status_document(task, started_at, exit_code, summary, stale_after_hours,
                                   finished_at)
    except (TypeError, ValueError) as exc:
        print("task_status: WARNING: no status file written: %s" % exc, file=sys.stderr)
        return None
    final = os.path.join(status_dir, task + ".json")
    temp = os.path.join(status_dir, ".%s.json.%d.tmp" % (task, os.getpid()))
    data = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    try:
        if not os.path.isdir(status_dir):
            raise OSError("%s is not a folder (it is not created)" % status_dir)
        with open(temp, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        # On Windows a reader holding the file open makes the replace fail
        # for a moment: try again briefly before giving up.
        for attempt in range(10):
            try:
                os.replace(temp, final)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 9:
                    raise
                time.sleep(0.2)
        _fsync_directory(status_dir)
        return final
    except OSError as exc:
        try:
            os.remove(temp)
        except OSError:
            pass
        print("task_status: WARNING: could not write the status file %s: %s" % (final, exc),
              file=sys.stderr)
        return None


class Exit(SystemExit):
    """Leave the tool with CODE, and SUMMARY as the status file's summary."""

    def __init__(self, code, summary):
        super().__init__(code)
        self.summary = summary


class Run:
    """One run of a task: when it started, where its status goes, its summary."""

    def __init__(self, task):
        self.task = task              # may be changed once the arguments are read
        self.started_at = utc_now()
        self.summary = ""
        self.status_dir = None
        self.stale_after_hours = None

    def parse_args(self, parser, argv=None):
        """PARSER.parse_args(ARGV), taking --status-dir and --status-stale-hours
        from it. A usage error (argparse's, or a later PARSER.error call)
        becomes the summary, and the status file is still written when
        --status-dir can be read from ARGV."""
        argv = sys.argv[1:] if argv is None else list(argv)

        def noting(real_error):
            def error(message):
                self.summary = "usage error: %s" % message
                if self.status_dir is None:
                    self.status_dir, self.stale_after_hours = _status_options(argv)
                real_error(message)
            return error

        for each in _with_subparsers(parser):
            each.error = noting(each.error)
        args = parser.parse_args(argv)
        self.status_dir = getattr(args, "status_dir", None)
        self.stale_after_hours = getattr(args, "status_stale_hours", None)
        return args

    def finish(self, exit_code, summary=None):
        """Write the status file (when --status-dir was given)."""
        if self.task is None:
            return None
        text = self.summary or summary or "exited with code %d" % exit_code
        return write_status(self.status_dir, self.task, self.started_at, exit_code, text,
                            self.stale_after_hours)


def _with_subparsers(parser):
    """PARSER and the parsers of its sub-commands, at any depth."""
    found = [parser]
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for sub in action.choices.values():
                found.extend(_with_subparsers(sub))
    return found


def _status_options(argv):
    """--status-dir and --status-stale-hours as ARGV gives them, read leniently
    (for a run whose arguments are otherwise not usable)."""
    lenient = argparse.ArgumentParser(add_help=False)
    lenient.add_argument("--status-dir")
    lenient.add_argument("--status-stale-hours")
    try:
        known, _rest = lenient.parse_known_args(argv)
    except SystemExit:
        return None, None
    try:
        hours = stale_hours(known.status_stale_hours) if known.status_stale_hours else None
    except argparse.ArgumentTypeError:
        hours = None
    return known.status_dir, hours


def _exit_code(code):
    """The process exit code that SystemExit(CODE) gives."""
    if code is None:
        return 0
    if isinstance(code, int):
        return code
    return 1                          # a message: Python prints it and exits 1


def run_task(task, body, argv=None):
    """Run BODY(run, argv), which returns the exit code (None is 0), and write
    the status file whatever happens. Returns the exit code; a SystemExit or
    an exception from BODY is raised again after the file is written."""
    run = Run(task)
    try:
        code = body(run, argv)
    except SystemExit as stop:
        code = _exit_code(stop.code)
        if isinstance(stop, Exit) and stop.summary:
            run.summary = stop.summary
        elif not run.summary and isinstance(stop.code, str):
            run.summary = stop.code
        run.finish(code)
        raise
    except KeyboardInterrupt:
        run.summary = "interrupted"
        run.finish(130)
        raise
    except BaseException as exc:
        run.summary = "unexpected error: %s: %s" % (type(exc).__name__, exc)
        run.finish(1)
        raise
    code = 0 if code is None else int(code)
    run.finish(code)
    return code

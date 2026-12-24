"""Status files of the scheduled tasks, for the dashboard.

A tool given --status-dir DIR writes DIR/<task>.json when it finishes,
whatever the outcome (a usage error and an unexpected exception included,
with the exit code the tool then exits with). Without --status-dir nothing
is written. The file is one UTF-8 JSON object with exactly these keys:

    format             "caraslabdb-task-status/1"
    task               the task's name (DEFAULT_STALE_HOURS and
                       OPTIONAL_STALE_HOURS list them)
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

A task may also leave DIR/<task>.detail.json, what the dashboard's Backups
page shows of it beyond the one line (set run.detail to a dict; it is written
after the status file, the same way, and only by a run that set it, so the
file is of the latest run that had something to tell: its started_at says
which). One UTF-8 JSON object with exactly these keys:

    format      "caraslabdb-task-detail/1"
    task        the task's name
    host        socket.gethostname()
    started_at  the run's started_at, as in its status file
    written_at  UTC, the same form
    facts       an object: each value text, a whole number (within 2**53),
                true, false, null, or a list or object of the same; never a
                fraction (a size is its bytes, an age the two times)

It judges nothing and holds no secrets either: names, sizes, counts, times.

Use, in a tool run as `python tools/<tool>.py` (a sibling import):

    import task_status

    def body(run, argv):
        parser = argparse.ArgumentParser(...)
        task_status.add_arguments(parser)
        args = run.parse_args(parser, argv)   # notes --status-dir; a usage
                                               # error becomes the summary
        ...
        run.summary = "what a person needs to know"
        run.detail = {"set": "lab_20261224_023000", "rows": 1234}   # optional
        return 0                               # the exit code

    def main(argv=None):
        return task_status.run_task("backup", body, argv)

A tool that leaves with sys.exit(code) is recorded with that code; raise
task_status.Exit(code, summary) to leave with a summary as well. A tool
that only needs the file can call write_status() itself. Standard library
only.

Run as a program, it reads the files back and says which task needs somebody
(a scheduled task of its own, best on another computer that can read the
folder, since a server that is down reports nothing):

    python tools/task_status.py check --status-dir DIR [--expect TASK ...]
        [--mail-to ADDR --smtp HOST[:PORT] [--mail-from ADDR] [--starttls]
         [--mail-always]]

One line per task expected (--expect, naming the tasks this deployment runs;
without it every task of DEFAULT_STALE_HOURS): ok, failed (with its exit code and summary), stale (no
new file for stale_after_hours), missing, or unreadable. With --mail-to the
report is sent by plain SMTP, without authentication, only when something is
wrong; with --mail-always also when every task is ok (run that one weekly:
a report that stops coming says that the check itself, or the mail, no longer
works, which a check that writes only about failures never can). Exit status
0: every expected task is ok; 1: one is not, or a report with --mail-always
could not be sent (said on stderr); 2: usage error. It writes no status file.
The dashboard and forms servers write none either, so this cannot see that
they are down.
"""

import argparse
import datetime
import json
import os
import re
import smtplib
import socket
import ssl
import sys
import time
from email.message import EmailMessage

FORMAT = "caraslabdb-task-status/1"
SUMMARY_MAX = 500
DETAIL_FORMAT = "caraslabdb-task-detail/1"
DETAIL_MAX_BYTES = 262144         # what the dashboard server reads of one

# Task names and after how many hours without a new status file each counts
# as stale. Shared with the dashboard and the other tools: add, never rename.
DEFAULT_STALE_HOURS = {
    "backup": 26,
    "backup_check": 26,
    # backup_lab.py --check --second-copy: the copy on other storage.
    "backup_copy_check": 26,
    # restore_lab.py --drill, weekly: a set restored and compared.
    "restore_drill": 192,
    "verify_artifacts": 192,
    "base_backup": 192,
    "wal_check": 26,
    "forms_csv_rebuild": 26,
    "schema_drift": 26,
    # The NAS search wakes every 15 minutes, but a first search of a large tree
    # runs for hours and writes its file only when it ends.
    "nas_search": 26,
    "nas_search_check": 26,
    "integrity_check": 26,
}
# Tasks a deployment runs for a time only: known names that are not expected
# by default, here or by the dashboard. One that runs them names them with
# --expect, together with the others it expects.
OPTIONAL_STALE_HOURS = {
    # tools/sync_master_log.py, while the master log is still kept (the
    # transition of design_docs/master-log-sync.md).
    "master_log_sync": 26,
    # backup_lab.py --pull-from, on another computer under another account:
    # a copy of the sets that the server cannot change.
    "backup_pull": 26,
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
    control characters and runs of white space become one space, and a
    character UTF-8 cannot hold (a file name that is not UTF-8) is written as
    its \\udcxx escape, so that the file can always be written."""
    text = str(text).encode("utf-8", "backslashreplace").decode("utf-8")
    text = re.sub(r"[\x00-\x1f\x7f-\x9f\s]+", " ", text).strip()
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
        stale_after_hours = {**DEFAULT_STALE_HOURS, **OPTIONAL_STALE_HOURS}.get(task)
        if stale_after_hours is None:
            raise ValueError("task %r has no default stale_after_hours; give one" % task)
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
    data = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    try:
        return _replace_atomically(status_dir, task + ".json", data)
    except OSError as exc:
        print("task_status: WARNING: could not write the status file %s: %s" % (final, exc),
              file=sys.stderr)
        return None


def detail_problem(value, where="facts", top=True):
    """Why VALUE cannot be a detail file's facts, or None."""
    if top and not isinstance(value, dict):
        return "%s is not an object" % where
    if value is None or isinstance(value, (bool, str)):
        return None
    if isinstance(value, int):
        return None if abs(value) < 2 ** 53 else "%s is beyond 2**53" % where
    if isinstance(value, list):
        for index, item in enumerate(value):
            problem = detail_problem(item, "%s[%d]" % (where, index), False)
            if problem:
                return problem
        return None
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                return "%s has a key that is not text" % where
            problem = detail_problem(item, "%s.%s" % (where, key), False)
            if problem:
                return problem
        return None
    return "%s is a %s (text, whole numbers, true, false and null only)" % (
        where, type(value).__name__)


def _replace_atomically(status_dir, name, data):
    """Write DATA as STATUS_DIR/NAME through a temporary file; the path."""
    final = os.path.join(status_dir, name)
    temp = os.path.join(status_dir, ".%s.%d.tmp" % (name, os.getpid()))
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
    except OSError:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise


def write_detail(status_dir, task, started_at, facts):
    """Write STATUS_DIR/<task>.detail.json atomically. Returns its path, or
    None when STATUS_DIR is None or the file could not be written (a warning
    on stderr then). Never raises."""
    if not status_dir:
        return None
    final = os.path.join(status_dir, "%s.detail.json" % task)
    try:
        if not _TASK_NAME.match(task or ""):
            raise ValueError("task name %r: use lower-case letters, digits and _" % task)
        problem = detail_problem(facts)
        if problem:
            raise ValueError(problem)
        document = {"format": DETAIL_FORMAT, "task": task, "host": socket.gethostname(),
                    "started_at": iso_utc(started_at), "written_at": iso_utc(utc_now()),
                    "facts": facts}
        data = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode(
            "utf-8", "backslashreplace")
        if len(data) > DETAIL_MAX_BYTES:
            raise ValueError("it would be %d bytes, more than %d" % (len(data), DETAIL_MAX_BYTES))
        return _replace_atomically(status_dir, "%s.detail.json" % task, data)
    except (TypeError, ValueError, OSError) as exc:
        print("task_status: WARNING: could not write the detail file %s: %s" % (final, exc),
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
        self.detail = None            # facts for <task>.detail.json, when the run has some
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
        written = write_status(self.status_dir, self.task, self.started_at, exit_code, text,
                               self.stale_after_hours)
        if self.detail is not None:
            write_detail(self.status_dir, self.task, self.started_at, self.detail)
        return written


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


# ---------------------------------------------------------------------------
# check: read the files back
# ---------------------------------------------------------------------------
def judge(status_dir, task, now):
    """(ok, line) for TASK from STATUS_DIR/<task>.json, as of NOW (zoned)."""
    path = os.path.join(status_dir, task + ".json")
    try:
        with open(path, "rb") as src:
            doc = json.loads(src.read().decode("utf-8"))
    except FileNotFoundError:
        return False, "%s: missing: there is no %s" % (task, path)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return False, "%s: unreadable: %s: %s" % (task, path, one_line(exc))
    problem = None
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        problem = "not a %s file" % FORMAT
    elif doc.get("task") != task:
        problem = "it is the file of task %r" % doc.get("task")
    elif type(doc.get("exit_code")) is not int or not isinstance(doc.get("summary"), str):
        problem = "no usable exit_code and summary"
    elif type(doc.get("stale_after_hours")) is not int or doc["stale_after_hours"] < 1:
        problem = "no usable stale_after_hours"
    else:
        try:
            finished = datetime.datetime.fromisoformat(doc["finished_at"])
            age = now - finished            # TypeError: a time without a zone
        except (KeyError, TypeError, ValueError):
            problem = "no usable finished_at"
    if problem:
        return False, "%s: unreadable: %s: %s" % (task, path, problem)
    hours = age.total_seconds() / 3600
    stale = age > datetime.timedelta(hours=doc["stale_after_hours"])
    late = ("no new file for %.1f h (stale after %d h)" % (hours, doc["stale_after_hours"])
            if stale else None)
    if doc["exit_code"] != 0:
        return False, "%s: failed with exit code %d%s: %s" % (
            task, doc["exit_code"], ", and " + late if late else "", one_line(doc["summary"]))
    if late:
        return False, "%s: stale: %s" % (task, late)
    return True, "%s: ok, %.1f h ago" % (task, hours)


def smtp_address(value):
    """argparse type of --smtp: HOST[:PORT] -> (host, port)."""
    match = re.fullmatch(r"(\[[^\]]+\]|[^:\[\]]+)(?::([0-9]+))?", value or "")
    port = int(match.group(2) or 25) if match else 0
    if not 0 < port < 65536:
        raise argparse.ArgumentTypeError("needs HOST[:PORT], not %r" % value)
    return match.group(1).strip("[]"), port


def send_mail(address, starttls, sender, recipients, subject, body):
    message = EmailMessage()
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    message["Subject"] = subject
    message.set_content(body)
    with smtplib.SMTP(address[0], address[1], timeout=60) as server:
        if starttls:
            server.starttls(context=ssl.create_default_context())
        server.send_message(message)


def main(argv=None):
    """`check`; returns the exit code (argparse exits 2 on a usage error)."""
    parser = argparse.ArgumentParser(prog="task_status", allow_abbrev=False,
                                     description="Read the scheduled tasks' status files.")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", allow_abbrev=False,
                                help="say which task needs somebody")
    check.add_argument("--status-dir", required=True, metavar="DIR")
    check.add_argument("--expect", action="extend", nargs="+", metavar="TASK",
                       help="the tasks that must report (default: %s)"
                            % ", ".join(DEFAULT_STALE_HOURS))
    check.add_argument("--mail-to", action="append", metavar="ADDR",
                       help="send the report here when something is wrong (repeatable)")
    check.add_argument("--smtp", type=smtp_address, metavar="HOST[:PORT]",
                       help="the mail server (port 25 unless given)")
    check.add_argument("--mail-from", metavar="ADDR",
                       help="the sender (default: caraslabdb@<this computer>)")
    check.add_argument("--starttls", action="store_true",
                       help="encrypt the connection to the mail server, verifying it")
    check.add_argument("--mail-always", action="store_true",
                       help="send the report when every task is ok too (a weekly sign that "
                            "the check and the mail work)")
    args = parser.parse_args(argv)
    if bool(args.mail_to) != bool(args.smtp):
        check.error("--mail-to and --smtp go together")
    if args.mail_always and not args.mail_to:
        check.error("--mail-always needs --mail-to and --smtp")
    tasks = list(dict.fromkeys(args.expect or DEFAULT_STALE_HOURS))
    for task in tasks:
        if not _TASK_NAME.match(task):
            check.error("task name %r: use lower-case letters, digits and _" % task)

    now = utc_now()
    judged = [judge(args.status_dir, task, now) for task in tasks]
    for _ok, line in judged:
        print(line)
    wrong = sum(1 for ok, _line in judged if not ok)
    sent = True
    if args.mail_to and (wrong or args.mail_always):
        host = socket.gethostname()
        subject = ("CarasLabDB: %d scheduled task(s) need attention" % wrong if wrong else
                   "CarasLabDB: all %d scheduled task(s) are ok" % len(judged))
        lead = ("%d of %d task(s) are not ok" % (wrong, len(judged)) if wrong else
                "All %d task(s) are ok" % len(judged))
        try:
            send_mail(args.smtp, args.starttls, args.mail_from or "caraslabdb@" + host,
                      args.mail_to, subject,
                      "%s (status folder %s, read on %s):\n\n%s\n"
                      % (lead, args.status_dir, host,
                         "\n".join(line for _ok, line in judged)))
        except (OSError, smtplib.SMTPException, ValueError) as exc:
            sent = False
            print("task_status: ERROR: the report could not be sent to %s: %s"
                  % (", ".join(args.mail_to), one_line(exc)), file=sys.stderr)
    return 1 if wrong or not sent else 0


if __name__ == "__main__":
    sys.exit(main())

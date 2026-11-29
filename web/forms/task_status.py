"""A scheduled task's status file, under the shared contract caraslabdb-task-status/1.

This is the forms server's own small writer for that contract (the tools in
tools/ have a shared one; the forms server lives in web/forms/ and needs
nothing from there). It follows the contract exactly; change the contract,
not this file alone:

- The file is <status dir>/<task>.json, written when the task finishes,
  whatever the outcome (an unexpected exception included, with the exit
  code the task then exits with).
- It is written atomically: <status dir>/.<task>.json.<pid>.tmp, flushed
  and fsync'ed, then os.replace'd over the file.
- Its content is exactly one JSON object with these keys:
    format             "caraslabdb-task-status/1"
    task               the task's name ("forms_csv_rebuild")
    host               socket.gethostname()
    started_at         UTC, ISO 8601 with microseconds and +00:00
    finished_at        the same
    exit_code          the task's exit code (int)
    ok                 true exactly when exit_code == 0
    summary            one line, at most 500 characters
    stale_after_hours  hours after finished_at past which a monitor treats
                       the file as stale (int; default 26, a whole number
                       more than 0)
- A failure to write it prints a warning to stderr and never changes the
  task's exit code.

Standard library only.
"""

import datetime as _dt
import json
import os
import socket
import sys

FORMAT = "caraslabdb-task-status/1"
DEFAULT_STALE_HOURS = 26
MAX_SUMMARY = 500


def utc_now():
    return _dt.datetime.now(_dt.timezone.utc)


def stamp(moment):
    """MOMENT (an aware datetime) in UTC, ISO 8601 with microseconds and +00:00."""
    return moment.astimezone(_dt.timezone.utc).isoformat(timespec="microseconds")


def one_line(text):
    """TEXT on one line (every run of white space a single space), cut to
    MAX_SUMMARY characters."""
    line = " ".join(str(text).split())
    return line if len(line) <= MAX_SUMMARY else line[:MAX_SUMMARY - 3] + "..."


def status_document(task, started_at, finished_at, exit_code, summary, stale_after_hours):
    exit_code = int(exit_code)
    return {"format": FORMAT, "task": task, "host": socket.gethostname(),
            "started_at": stamp(started_at), "finished_at": stamp(finished_at),
            "exit_code": exit_code, "ok": exit_code == 0, "summary": one_line(summary),
            "stale_after_hours": int(stale_after_hours)}


def write_status(directory, task, started_at, finished_at, exit_code, summary,
                 stale_after_hours=DEFAULT_STALE_HOURS):
    """Write DIRECTORY/<TASK>.json. Returns True when it is written; otherwise
    prints a warning to stderr and returns False. Never raises."""
    tmp = None
    try:
        doc = status_document(task, started_at, finished_at, exit_code, summary,
                              stale_after_hours)
        data = (json.dumps(doc, indent=1) + "\n").encode("utf-8")
        path = os.path.join(directory, task + ".json")
        tmp = os.path.join(directory, ".%s.json.%d.tmp" % (task, os.getpid()))
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        tmp = None
        return True
    except Exception as exc:
        try:
            sys.stderr.write("warning: the status file of %s could not be written in %s (%s: %s)\n"
                             % (task, directory, exc.__class__.__name__, exc))
            sys.stderr.flush()
        except Exception:
            pass
        return False
    finally:
        if tmp is not None:
            try:
                os.remove(tmp)
            except OSError:
                pass

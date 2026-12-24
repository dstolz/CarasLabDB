#!/usr/bin/env python3
"""Live backend for the Caras Lab metadata dashboard.

Serves the static dashboard page (web/live/lab-dashboard-live.html) and a
single JSON endpoint, ``/api/data``, that runs ``lab_data.sql`` against the
live Postgres database and returns the whole ``LAB_DATA`` payload the
dashboard expects. Everything the browser needs comes from the same origin,
so there are no CORS concerns.

The payload is lab_data.sql's JSON with three more keys:

``integrity``
    the summary of lab.fn_check_integrity() that lab_integrity.sql computes.
    That query costs about as much as the whole export on a large database
    (about 2 s each at 50,000 events and 50,000 artifacts), so it has its own
    cache: a result is reused for INTEGRITY_CACHE_SECONDS (5 min), and once it
    is older the next export starts a refresh in the background and ships the
    previous result meanwhile (the page shows when it was computed), but
    never one older than INTEGRITY_MAX_AGE_SECONDS (1 h): past that, as for
    the very first export, the export waits for the refresh, and the queries
    then run side by side.
``status``
    the System status panel's data: ``database``, what lab_status.sql
    reports (WAL archiving from pg_stat_archiver, the NAS search from
    lab.scan_directory_status), on a cache of DB_STATUS_CACHE_SECONDS; and
    ``tasks``, the status files the scheduled tools write into the folder
    given with ``--status-dir`` (one ``<task>.json`` per task, format
    caraslabdb-task-status/1, see read_task_status), read on a cache of
    TASK_STATUS_CACHE_SECONDS (5 min). Both are cheap to read, so neither
    is ever shipped older than its cache time: once one has expired, the next
    export reads it again and waits for that, however long the server sat
    unused (a backup that failed on Saturday is failed on Monday's first
    load). Every expected task (all of them,
    or those of ``--expect``) is listed, its file there or not; a file that is absent, unreadable, malformed or of
    another format is listed with what is wrong with it, never left out. The
    page judges each one (ok / failed / overdue / not reporting).
``links``
    the lab's other web tools, for the Overview's links: the data-entry forms
    page (``--forms-url``, by default ``forms/``, the path the deployment
    guide's reverse proxy serves it at, relative to the dashboard) and any
    ``--link LABEL=URL``.

A finished answer is reused for CACHE_SECONDS (5 s), counted from the moment
it finished, so page loads and refreshes inside that window share it however
long the query took, and ask the database nothing. After that the server asks
only whether the database has changed (TOKEN_SQL): while it has not, the
export of lab_data.sql is used again, with ``NOW`` and the three keys above
brought up to date; a change, the lab's date (America/New_York) moving on, a
restart of PostgreSQL, or an export older than EXPORT_MAX_AGE_SECONDS (1 h)
runs it again. Requests that arrive while an export is running wait for that
one instead of starting their own. The export runs in a READ ONLY
transaction that is rolled back, with a connect timeout and a statement
timeout; a request never waits longer than those two together, and an export
that still has not returned by then is abandoned so that the next request
starts a fresh one rather than queueing behind it for ever. The response is
gzip-compressed for clients that accept it.

Only the page itself and /api/data are served; any other path is a 404, so
nothing else in this directory (source files, or a stray .env / .pgpass) is
ever published. Database errors are logged to stderr and answered with a
fixed message, so host and user names in a driver error never reach the
browser.

There is no authentication. Run it bound to 127.0.0.1 (the default) behind a
reverse proxy that provides HTTPS and login, as a database login that
inherits ``lab_ro`` (see README.md).

Database connection settings are taken from the standard libpq environment
variables:

    PGHOST      (default: local socket / localhost)
    PGPORT      (default: 5432)
    PGDATABASE  (default: lab)
    PGUSER      (default: OS user)
    PGPASSWORD  (or a ~/.pgpass entry)
    PGCONNECT_TIMEOUT                   (default: 10 s)
    LAB_DASHBOARD_STATEMENT_TIMEOUT     (seconds, default: 120)

Data access uses psycopg (v3) or psycopg2 if importable, otherwise it shells
out to ``psql`` (which reads the same PG* variables) -- so no Python package
install is strictly required as long as psql is on PATH.

Usage:
    # from the repo root, with the schema applied to database "lab":
    PGDATABASE=lab python web/live/server.py --port 8778
    # then open http://127.0.0.1:8778/

    # with the scheduled tools' status files:
    PGDATABASE=lab python web/live/server.py --status-dir C:\\ProgramData\\CarasLabDB\\status
    # (--expect TASK ... names the tasks this deployment runs; default: all)

    # or write the payload the page would get to a file and exit:
    PGDATABASE=lab python web/live/server.py --dump > lab-data.json
"""

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import zlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
SQL_PATH = os.path.join(HERE, "lab_data.sql")
INTEGRITY_SQL_PATH = os.path.join(HERE, "lab_integrity.sql")
STATUS_SQL_PATH = os.path.join(HERE, "lab_status.sql")
PAGE = "/lab-dashboard-live.html"
CACHE_SECONDS = 5.0
# Whether the database changed since an export, read before every export and,
# past CACHE_SECONDS, before an export is used again. The snapshot names
# exactly the transactions whose work a query sees, for the whole cluster: a
# commit in any database changes it (another database's costs one needless
# export), one still committing is listed in it until it can be seen, and
# every login may read it. (The WAL position moves as soon as the commit
# record is written, which can be before the commit is visible: an export
# made in between would miss it and still be taken for current.) A restart,
# after which transaction ids may repeat (a restore), changes the start time.
# Of what lab_data.sql computes, only NOW and protocols[].is_expired depend on
# the clock: NOW is replaced each time, and is_expired changes with the lab's
# date (lab.fn_protocol_expired: America/New_York), which is part of the key.
TOKEN_SQL = """SELECT json_build_object(
    'started', pg_postmaster_start_time()::text,
    'snapshot', pg_current_snapshot()::text,
    'lab_date', (now() AT TIME ZONE 'America/New_York')::date::text,
    'now', (extract(epoch FROM now()) * 1000)::bigint)::text;
"""
# An export is not used for longer than this, whatever TOKEN_SQL says: the
# bound for anything it does not cover.
EXPORT_MAX_AGE_SECONDS = 3600.0
# lab_data.sql's first member, taken off a kept export (see _Export.data).
NOW_MEMBER = re.compile(r'\A\s*\{\s*"NOW"\s*:\s*(\d+)\s*,')
# After a failed export, answer from the failure for this long instead of
# making every queued request wait out its own connect timeout.
ERROR_RETRY_SECONDS = 2.0
# The integrity summary is reused this long (see the module docstring), and
# after a failure it is not retried for INTEGRITY_ERROR_RETRY_SECONDS.
INTEGRITY_CACHE_SECONDS = 300.0
INTEGRITY_ERROR_RETRY_SECONDS = 30.0
# The oldest integrity summary an export ships while its refresh runs. One
# older than this is not shipped: the export waits for the refresh, as the
# first one does (a server nobody asked since Friday would otherwise answer
# Monday's first load with Friday's summary).
INTEGRITY_MAX_AGE_SECONDS = 3600.0
# What the payload carries when no integrity summary is available: the
# query failed (the cause is in the server log) and no earlier one exists.
INTEGRITY_UNAVAILABLE = json.dumps({
    "computed_at": None, "example_limit": None, "checks": None,
    "error": "The integrity report could not be computed. The dashboard "
             "server's log has the cause.",
})
# The database's part of the status panel (lab_status.sql) is cheap, but it
# is not needed fresher than this, and it is never shipped older (an expired
# one is read again before the answer is sent); a failure is retried after
# DB_STATUS_ERROR_RETRY_SECONDS, and meanwhile the payload carries this:
DB_STATUS_CACHE_SECONDS = 60.0
DB_STATUS_ERROR_RETRY_SECONDS = 30.0
DB_STATUS_UNAVAILABLE = json.dumps({
    "computed_at": None, "archive": None, "scan_directories": None,
    "error": "The database status could not be read. The dashboard server's log "
             "has the cause.",
})
# The scheduled tools' status files (--status-dir) are read again after this,
# before the answer is sent: the payload's are never older.
TASK_STATUS_CACHE_SECONDS = 300.0
CONNECT_TIMEOUT = 10        # seconds; PGCONNECT_TIMEOUT overrides
STATEMENT_TIMEOUT = 120     # seconds; LAB_DASHBOARD_STATEMENT_TIMEOUT overrides

# lab_data.sql renders timestamps in UTC; the session zone only affects the
# offsets inside per-event `detail` objects, but pinning it keeps the payload
# identical whichever zone the server or the login defaults to. It is set on
# the connection rather than in the SQL file, which keeps that file a single
# statement.
SESSION_TIME_ZONE = "UTC"


def code_version():
    """The code version of this checkout: the file VERSION at its root, like
    27A (tools/code_version.py). "unknown" when the file cannot be read."""
    try:
        with open(os.path.join(os.path.dirname(os.path.dirname(HERE)), "VERSION"),
                  encoding="ascii") as f:
            return f.read().strip() or "unknown"
    except (OSError, ValueError):
        return "unknown"


def _env_seconds(name, default):
    """A positive number of seconds from the environment, else the default."""
    try:
        value = float(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if value > 0 else default


def connect_timeout():
    return max(1, int(_env_seconds("PGCONNECT_TIMEOUT", CONNECT_TIMEOUT)))


def statement_timeout():
    return _env_seconds("LAB_DASHBOARD_STATEMENT_TIMEOUT", STATEMENT_TIMEOUT)


def export_deadline():
    """The longest a request waits for an export, and the age at which a
    still-running export is given up on: both timeouts plus a margin for
    compressing and handing over a large payload."""
    return connect_timeout() + statement_timeout() + 15.0


# --------------------------------------------------------------------------
# The scheduled tools' status files (--status-dir).
#
# The contract, shared with the tools that write them (tools/): the folder
# holds one file per task, <task>.json, each one UTF-8 JSON object with
# exactly these keys:
#
#   format             "caraslabdb-task-status/1"
#   task               the task's name: the file's name without .json
#   host               the computer it ran on
#   started_at,        UTC ISO 8601 with microseconds and +00:00
#   finished_at        (2026-11-29T03:15:00.123456+00:00)
#   exit_code          the tool's exit code, a whole number
#   ok                 true exactly when exit_code is 0
#   summary            one line, at most 500 characters
#   stale_after_hours  a whole number: the task is overdue when it has not
#                      finished for longer than this
#
# Nothing here judges a task: read_task_status lists every expected task and
# every other <name>.json in the folder, each with the object it holds when
# that object keeps the contract, else with what is wrong (problem). The page
# judges: failed when exit_code is not 0, overdue when read_at - finished_at
# is more than stale_after_hours, not reporting when there is a problem.
# --------------------------------------------------------------------------
STATUS_TASKS = ("backup", "backup_check", "backup_copy_check", "restore_drill",
                "verify_artifacts", "base_backup",
                "wal_check", "forms_csv_rebuild", "schema_drift", "nas_search",
                "nas_search_check", "integrity_check")
# The tasks this deployment runs (--expect); without it, all of them.
EXPECTED_TASKS = STATUS_TASKS
TASK_NAME = re.compile(r"^[a-z][a-z0-9_]*$")    # as tools/task_status.py has it
STATUS_FORMAT = "caraslabdb-task-status/1"
STATUS_KEYS = ("format", "task", "host", "started_at", "finished_at", "exit_code", "ok",
               "summary", "stale_after_hours")
STATUS_FILE_MAX_BYTES = 65536
# A task's detail file, <task>.detail.json (tools/task_status.py): what the
# Backups page shows of a task beyond its one line. One UTF-8 JSON object
# with exactly the keys DETAIL_KEYS; facts is an object whose values are
# text, whole numbers within 2**53, true, false, null, or lists and objects
# of the same. It is passed on as written when it keeps that, else with what
# is wrong; nothing in it is judged here.
DETAIL_SUFFIX = ".detail.json"
DETAIL_FORMAT = "caraslabdb-task-detail/1"
DETAIL_KEYS = ("format", "task", "host", "started_at", "written_at", "facts")
DETAIL_FILE_MAX_BYTES = 262144
STATUS_SUMMARY_MAX = 500
STATUS_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}\+00:00$")
# where str.splitlines() splits: a summary with any of these is not one line
LINE_BREAKS = "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"


def utc_now_text():
    """Now, in the status files' form: UTC with microseconds and +00:00."""
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="microseconds")


def _shown(value, limit=80):
    """A JSON value as it is written, cut short for a message."""
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + "..."


def _os_reason(err):
    """An OSError's reason without the path (which can name the account)."""
    return err.strerror or type(err).__name__


def _unique_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("the key %s appears more than once" % _shown(key))
        out[key] = value
    return out


def _no_constant(name):
    raise ValueError("%s is not a JSON number" % name)


def _whole(value):
    """A whole number the browser reads exactly (within 2**53)."""
    return isinstance(value, int) and not isinstance(value, bool) and abs(value) < 2 ** 53


def _status_time_problem(key, value):
    if not isinstance(value, str) or not STATUS_TIME.match(value):
        return ("%s is %s, not a UTC time with microseconds "
                "(YYYY-MM-DDTHH:MM:SS.ffffff+00:00)" % (key, _shown(value)))
    try:
        datetime.datetime.fromisoformat(value)
    except ValueError:
        return "%s is %s, which is not a date and time" % (key, _shown(value))
    return None


def status_problems(obj, task):
    """What keeps OBJ (the parsed file of TASK) from the contract: a list of
    sentences, empty when it keeps it."""
    if not isinstance(obj, dict):
        return ["the file holds JSON but not one object"]
    if "format" not in obj:
        return ['the file has no "format": it is not a %s file' % STATUS_FORMAT]
    if obj["format"] != STATUS_FORMAT:
        return ["the file is of another format, %s (this dashboard reads %s)"
                % (_shown(obj["format"]), STATUS_FORMAT)]
    out = []
    missing = [k for k in STATUS_KEYS if k not in obj]
    extra = sorted(k for k in obj if k not in STATUS_KEYS)
    if missing:
        out.append("keys missing: " + ", ".join(missing))
    if extra:
        out.append("keys the format does not have: " + ", ".join(_shown(k) for k in extra))
    if "task" in obj and obj["task"] != task:
        out.append("task is %s, not %s (the file's name)" % (_shown(obj["task"]), _shown(task)))
    if "host" in obj and not isinstance(obj["host"], str):
        out.append("host is %s, not text" % _shown(obj["host"]))
    times_ok = True
    for key in ("started_at", "finished_at"):
        if key in obj:
            problem = _status_time_problem(key, obj[key])
            if problem:
                out.append(problem)
                times_ok = False
        else:
            times_ok = False
    # both in one fixed form, so the text compares as the times do
    if times_ok and obj["finished_at"] < obj["started_at"]:
        out.append("finished_at is before started_at")
    if "exit_code" in obj and not _whole(obj["exit_code"]):
        out.append("exit_code is %s, not a whole number (within 2**53)" % _shown(obj["exit_code"]))
    if "ok" in obj:
        if not isinstance(obj["ok"], bool):
            out.append("ok is %s, not true or false" % _shown(obj["ok"]))
        elif _whole(obj.get("exit_code")) and obj["ok"] != (obj["exit_code"] == 0):
            out.append("ok is %s but exit_code is %d"
                       % ("true" if obj["ok"] else "false", obj["exit_code"]))
    if "summary" in obj:
        summary = obj["summary"]
        if not isinstance(summary, str):
            out.append("summary is %s, not text" % _shown(summary))
        else:
            if any(c in LINE_BREAKS for c in summary):
                out.append("summary is more than one line")
            if len(summary) > STATUS_SUMMARY_MAX:
                out.append("summary is %d characters, more than %d"
                           % (len(summary), STATUS_SUMMARY_MAX))
    if "stale_after_hours" in obj:
        hours = obj["stale_after_hours"]
        if not _whole(hours) or hours < 1:
            out.append("stale_after_hours is %s, not a whole number of 1 or more (within 2**53)"
                       % _shown(hours))
    return out


def read_status_file(path, name, task, expected):
    """One entry of read_task_status: the file NAME (at PATH) of TASK."""
    entry = {"task": task, "file": name, "expected": expected, "problem": None,
             "status": None, "modified_at": None}
    try:
        with open(path, "rb") as fh:
            st = os.fstat(fh.fileno())
            data = fh.read(STATUS_FILE_MAX_BYTES + 1)
    except FileNotFoundError:
        entry["problem"] = "no file"
        return entry
    except OSError as err:
        sys.stderr.write("status file %s could not be read: %s\n" % (path, err))
        entry["problem"] = "the file could not be read (%s)" % _os_reason(err)
        return entry
    entry["modified_at"] = datetime.datetime.fromtimestamp(
        st.st_mtime, datetime.timezone.utc).isoformat(timespec="microseconds")
    if len(data) > STATUS_FILE_MAX_BYTES:
        entry["problem"] = "the file is larger than %d bytes" % STATUS_FILE_MAX_BYTES
        return entry
    if not data.strip():
        entry["problem"] = "the file is empty"
        return entry
    if data.startswith(b"\xef\xbb\xbf"):
        entry["problem"] = ("the file starts with a byte-order mark; the format is UTF-8 "
                            "JSON without one")
        return entry
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        entry["problem"] = "the file is not UTF-8 text"
        return entry
    try:
        obj = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_no_constant)
    except ValueError as err:
        entry["problem"] = "the file is not valid JSON: %s" % err
        return entry
    problems = status_problems(obj, task)
    if problems:
        entry["problem"] = "; ".join(problems)
    else:
        entry["status"] = {k: obj[k] for k in STATUS_KEYS}
    return entry


def _facts_problem(value, where="facts", top=True):
    """Why VALUE is not what a detail file's facts may hold, or None."""
    if top and not isinstance(value, dict):
        return "facts is not an object"
    if value is None or isinstance(value, (bool, str)):
        return None
    if isinstance(value, int):
        return None if _whole(value) else "%s is not within 2**53" % where
    if isinstance(value, list):
        for index, item in enumerate(value):
            problem = _facts_problem(item, "%s[%d]" % (where, index), False)
            if problem:
                return problem
        return None
    if isinstance(value, dict):
        for key, item in value.items():
            problem = _facts_problem(item, "%s.%s" % (where, key), False)
            if problem:
                return problem
        return None
    return "%s is %s, not text, a whole number, true, false or null" % (where, _shown(value))


def detail_problems(obj, task):
    """What keeps OBJ (the parsed detail file of TASK) from its contract."""
    if not isinstance(obj, dict):
        return ["the file holds JSON but not one object"]
    if obj.get("format") != DETAIL_FORMAT:
        return ["the file is of another format, %s (this dashboard reads %s)"
                % (_shown(obj.get("format")), DETAIL_FORMAT)]
    out = []
    missing = [k for k in DETAIL_KEYS if k not in obj]
    extra = sorted(k for k in obj if k not in DETAIL_KEYS)
    if missing:
        out.append("keys missing: " + ", ".join(missing))
    if extra:
        out.append("keys the format does not have: " + ", ".join(_shown(k) for k in extra))
    if "task" in obj and obj["task"] != task:
        out.append("task is %s, not %s (the file's name)" % (_shown(obj["task"]), _shown(task)))
    if "host" in obj and not isinstance(obj["host"], str):
        out.append("host is %s, not text" % _shown(obj["host"]))
    for key in ("started_at", "written_at"):
        if key in obj:
            problem = _status_time_problem(key, obj[key])
            if problem:
                out.append(problem)
    if "facts" in obj:
        problem = _facts_problem(obj["facts"])
        if problem:
            out.append(problem)
    return out


def read_detail_file(path, name, task):
    """One entry of read_task_status's details: the file NAME (at PATH) of TASK."""
    entry = {"task": task, "file": name, "problem": None, "detail": None}
    try:
        with open(path, "rb") as fh:
            data = fh.read(DETAIL_FILE_MAX_BYTES + 1)
    except OSError as err:
        sys.stderr.write("detail file %s could not be read: %s\n" % (path, err))
        entry["problem"] = "the file could not be read (%s)" % _os_reason(err)
        return entry
    if len(data) > DETAIL_FILE_MAX_BYTES:
        entry["problem"] = "the file is larger than %d bytes" % DETAIL_FILE_MAX_BYTES
        return entry
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object,
                         parse_constant=_no_constant, parse_float=_no_fraction)
    except UnicodeDecodeError:
        entry["problem"] = "the file is not UTF-8 text"
        return entry
    except ValueError as err:
        entry["problem"] = "the file is not valid JSON: %s" % err
        return entry
    problems = detail_problems(obj, task)
    if problems:
        entry["problem"] = "; ".join(problems)
    else:
        entry["detail"] = {k: obj[k] for k in DETAIL_KEYS}
    return entry


def _no_fraction(text):
    raise ValueError("%s is a fraction; a detail file holds whole numbers" % text)


def read_task_status(status_dir):
    """The ``tasks`` part of the status panel, read now.

    configured  whether a folder was given (--status-dir)
    read_at     when the files were read (the page judges "overdue" at it)
    problem     why the folder could not be listed, or null
    expected    the tasks the panel always lists
    files       one entry per expected task, then one per other .json file
                in the folder, by name: {task, file, expected, problem,
                status, modified_at}; status is the file's object when it
                keeps the contract (problem null), else null
    details     one entry per <task>.detail.json in the folder, by name:
                {task, file, problem, detail}; detail is the file's object
                when it keeps its contract (problem null), else null
    """
    out = {"configured": status_dir is not None, "read_at": None, "problem": None,
           "expected": list(EXPECTED_TASKS), "files": [], "details": []}
    if status_dir is None:
        return out
    out["read_at"] = utc_now_text()
    try:
        names = os.listdir(status_dir)
    except OSError as err:
        sys.stderr.write("status folder %s could not be listed: %s\n" % (status_dir, err))
        out["problem"] = "the status folder could not be listed (%s)" % _os_reason(err)
        out["files"] = [{"task": t, "file": t + ".json", "expected": True,
                         "problem": "the status folder could not be listed", "status": None,
                         "modified_at": None} for t in EXPECTED_TASKS]
        return out
    own = {os.path.normcase(t + ".json") for t in EXPECTED_TASKS}
    for task in EXPECTED_TASKS:
        name = task + ".json"
        out["files"].append(read_status_file(os.path.join(status_dir, name), name, task, True))
    others = sorted(n for n in names
                    if n.lower().endswith(".json") and not n.lower().endswith(DETAIL_SUFFIX)
                    and os.path.normcase(n) not in own)
    for name in others:
        out["files"].append(read_status_file(os.path.join(status_dir, name), name,
                                              name[:-len(".json")], False))
    for name in sorted(n for n in names if n.lower().endswith(DETAIL_SUFFIX)):
        task = name[:-len(DETAIL_SUFFIX)]
        if TASK_NAME.match(task):
            out["details"].append(read_detail_file(os.path.join(status_dir, name), name, task))
    return out


def tool_links(forms_url="forms/", extra=()):
    """The ``links`` part of the payload: the data-entry forms page (unless
    FORMS_URL is empty) and every (label, url) of EXTRA."""
    out = []
    if forms_url:
        out.append({"kind": "forms", "label": "Data-entry forms", "href": forms_url,
                    "description": "Enter a session of a subject on a form, and build the "
                                   "form templates (web/forms)."})
    for label, url in extra:
        out.append({"kind": "link", "label": label, "href": url, "description": None})
    return out


def link_problem(url):
    """Why URL cannot be a link of the page, or None: only a relative path or
    an http(s) address is one (never javascript:, file: or //host)."""
    if not url or url != url.strip() or any(c in url for c in '"<>\\') \
            or any(ord(c) < 32 or ord(c) == 127 for c in url):
        return "not a plain URL"
    scheme = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*):", url)
    if scheme:
        name = scheme.group(1).lower()
        if name not in ("http", "https") or not url.lower().startswith(name + "://"):
            return "only an http(s) address or a relative path can be a link"
        return None
    if url.startswith("//"):
        return "an address that starts with // is not allowed; give http(s)://"
    return None


# Where the page's Help links lead: the lab's wiki, unless --help-url names
# another copy of its pages; "" switches the links off. The page adds
# "/<Page>#<heading>" to it.
DEFAULT_HELP_URL = "https://github.com/dstolz/CarasLabDB/wiki"


def help_url_problem(url):
    """Why URL cannot be --help-url, or None: empty (no help links), an
    https:// address or a relative path, without a query or a fragment."""
    if not url:
        return None
    if link_problem(url) or "?" in url or "#" in url or " " in url:
        return "not a plain URL without a query or a fragment"
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", url) and not re.match(r"(?i)https://[^/]", url):
        return "only an https:// address or a relative path can be the help address"
    return None


# The server's configuration: main() sets it; --dump and the tests use it as
# it is (no status folder, the default forms link).
STATUS_DIR = None
LINKS = tool_links()
HELP_URL = DEFAULT_HELP_URL


# --------------------------------------------------------------------------
# Data access -- three interchangeable backends, tried in order of niceness.
# Each runs the export in one READ ONLY transaction that is rolled back.
# --------------------------------------------------------------------------
def _load_sql(path=SQL_PATH):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _fetch_via_psycopg(sql):
    """psycopg v3 or v2, using libpq env vars for connection settings."""
    conn = None
    is_v3 = True
    try:
        import psycopg  # noqa: F401  (psycopg 3)

        conn = psycopg.connect(connect_timeout=connect_timeout())
    except ImportError:
        import psycopg2  # psycopg 2

        is_v3 = False
        conn = psycopg2.connect(connect_timeout=connect_timeout())
    try:
        # Take the json column as the text Postgres sent. Parsing 100 MB into
        # Python objects only to serialise it again doubles the export time,
        # and the round trip rewrites numbers (75.00 -> 75.0).
        try:
            if is_v3:
                from psycopg.types.json import set_json_loads

                set_json_loads(lambda data: data, conn)
            else:
                from psycopg2.extras import register_default_json

                register_default_json(conn_or_curs=conn, loads=lambda data: data)
        except Exception:  # an older driver: fall back to parse + dump below
            pass
        conn.autocommit = False
        with conn.cursor() as cur:
            # The driver opens the transaction with the first statement, and
            # READ ONLY has to be set before any query runs in it.
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = %d" % int(statement_timeout() * 1000))
            cur.execute("SET LOCAL TIME ZONE '%s'" % SESSION_TIME_ZONE)
            cur.execute(sql)
            value = cur.fetchone()[0]
        if isinstance(value, (dict, list)):
            return json.dumps(value)
        if isinstance(value, (bytes, bytearray, memoryview)):
            return bytes(value).decode("utf-8")
        return value
    finally:
        try:
            conn.rollback()
        except Exception:
            pass
        conn.close()


def psql_lines(stdout):
    """The non-empty lines of psql's unaligned output, one per result row.

    Split at the line feed only (psql on Windows may end a line with CR LF).
    str.splitlines() also splits at U+2028, U+2029, U+0085 and the other
    separators Python knows, which PostgreSQL writes as they are inside a
    JSON string: one note holding such a character would cut the payload in
    two and the last piece would be taken for the whole. For the same
    reason only the line's end is trimmed, and only of CR, space and tab.
    """
    lines = (ln.rstrip("\r \t") for ln in stdout.split("\n"))
    return [ln for ln in lines if ln]


def _fetch_via_psql(sql):
    """Fallback: pipe the query through the psql CLI (reads PG* env vars)."""
    env = dict(os.environ)
    env.setdefault("PGDATABASE", "lab")
    # libpq sets the session time zone from PGTZ; override any inherited value.
    env["PGTZ"] = SESSION_TIME_ZONE
    # Both directions are UTF-8 whatever the machine's locale says: without
    # this a Windows code page mangles every non-ASCII character in the data
    # and fails outright on some (a curly quote in a note is enough).
    env["PGCLIENTENCODING"] = "UTF8"
    env["PGCONNECT_TIMEOUT"] = str(connect_timeout())
    # -q keeps psql from echoing a command-status tag in front of the JSON.
    # The query text comes in on stdin so this backend and the psycopg one run
    # exactly the same SQL string, inside the same kind of transaction.
    script = ("BEGIN TRANSACTION READ ONLY;\n"
              "SET LOCAL statement_timeout = %d;\n" % int(statement_timeout() * 1000)
              + sql.rstrip() + "\nROLLBACK;\n")
    proc = subprocess.run(
        ["psql", "-tAXq", "-v", "ON_ERROR_STOP=1"],
        input=script, capture_output=True, text=True, encoding="utf-8", env=env,
        timeout=export_deadline(),
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "psql failed")
    # Belt and braces: the payload is the single result tuple, so take the last
    # non-empty line rather than trusting stdout to hold nothing else.
    lines = psql_lines(proc.stdout)
    if not lines:
        raise RuntimeError("psql returned no rows")
    return lines[-1]


def fetch_lab_data(sql):
    """Return the LAB_DATA payload as a JSON string, or raise on failure."""
    try:
        import psycopg  # noqa: F401
        return _fetch_via_psycopg(sql)
    except ImportError:
        pass
    try:
        import psycopg2  # noqa: F401
        return _fetch_via_psycopg(sql)
    except ImportError:
        pass
    return _fetch_via_psql(sql)


def status_json(database_json, tasks_json):
    """The payload's ``status`` object from its two parts, as JSON text."""
    return '{"database":' + database_json.strip() + ',"tasks":' + tasks_json.strip() + "}"


def merge_payload(data_json, integrity_json, status_text, links_json):
    """lab_data.sql's JSON object with ``integrity``, ``status`` and
    ``links`` added.

    Every part is JSON text and stays text: the payload is spliced, not
    parsed and re-serialised (see _fetch_via_psycopg).
    """
    return _open_object(data_json) + payload_tail(integrity_json, status_text, links_json)


def _open_object(data_json):
    """lab_data.sql's JSON object without its closing brace."""
    body = data_json.rstrip()
    if not body.endswith("}"):
        raise ValueError("lab_data.sql did not return a JSON object")
    return body[:-1]


def payload_tail(integrity_json, status_text, links_json):
    """What follows lab_data.sql's members in the payload."""
    return (',"integrity":' + integrity_json.strip()
            + ',"status":' + status_text.strip() + ',"links":' + links_json.strip()
            + ',"help_url":' + json.dumps(HELP_URL) + "}")


def _fetch_or(sql, unavailable, what):
    try:
        return fetch_lab_data(sql)
    except Exception:
        sys.stderr.write("%s failed:\n%s" % (what, traceback.format_exc()))
        return unavailable


def fetch_payload():
    """The whole payload, every part read now and uncached (``--dump`` and
    tests/check_lab_data.py). A summary whose query fails is its fixed
    *_UNAVAILABLE object."""
    data = fetch_lab_data(SQL)
    integrity = _fetch_or(INTEGRITY_SQL, INTEGRITY_UNAVAILABLE, "integrity summary")
    database = _fetch_or(STATUS_SQL, DB_STATUS_UNAVAILABLE, "database status")
    tasks = json.dumps(read_task_status(STATUS_DIR))
    return merge_payload(data, integrity, status_json(database, tasks), json.dumps(LINKS))


# --------------------------------------------------------------------------
# The summaries' own, longer-lived caches: the integrity summary, the
# database's status and the task status files.
# --------------------------------------------------------------------------
class _Job:
    def __init__(self):
        self.started = time.monotonic()
        self.done = threading.Event()
        self.raw = None


class _SummaryCache:
    """One part of the payload computed apart from the export, as JSON text.

    get() starts a refresh when the cached one is older than TTL seconds (or
    there is none). A cached one that is no older than MAX_AGE seconds is
    returned at once, while the refresh runs. With nothing cached, or only
    one older than MAX_AGE, get() waits up to wait_seconds for the refresh
    and returns UNAVAILABLE if that fails or is late: a text older than
    MAX_AGE is never returned, whatever happens to the refresh. After a
    failure no refresh starts for RETRY seconds.

    MAX_AGE equal to TTL (the default) means an expired text is never
    served: right for what is cheap to read. A larger MAX_AGE is
    stale-while-refresh with a bound, for what is expensive.
    """

    def __init__(self, name, compute, ttl, retry, unavailable, max_age=None):
        self.name, self.compute = name, compute
        self.ttl, self.retry, self.unavailable = ttl, retry, unavailable
        self.max_age = ttl if max_age is None else max(ttl, max_age)
        self.lock = threading.Lock()
        self.at = self.raw = self.failed_at = self.job = None

    def _run(self, job):
        try:
            job.raw = self.compute()
        except Exception:
            sys.stderr.write("%s failed:\n%s" % (self.name, traceback.format_exc()))
        with self.lock:
            if self.job is job:
                self.job = None
                if job.raw is None:
                    self.failed_at = time.monotonic()
                else:
                    self.at, self.raw, self.failed_at = time.monotonic(), job.raw, None
        job.done.set()

    def get(self, wait_seconds):
        with self.lock:
            now = time.monotonic()
            age = None if self.at is None else now - self.at
            fresh = age is not None and age < self.ttl
            resting = self.failed_at is not None and now - self.failed_at < self.retry
            job = self.job
            if not fresh and not resting and (job is None or now - job.started > export_deadline()):
                job = self.job = _Job()
                threading.Thread(target=self._run, args=(job,), name="lab-" + self.name,
                                 daemon=True).start()
            raw = self.raw if age is not None and age < self.max_age else None
        if raw is not None:
            return raw
        if job is not None and wait_seconds > 0 and job.done.wait(wait_seconds) and job.raw:
            return job.raw
        return self.unavailable


_integrity = _SummaryCache("integrity summary", lambda: fetch_lab_data(INTEGRITY_SQL),
                           INTEGRITY_CACHE_SECONDS, INTEGRITY_ERROR_RETRY_SECONDS,
                           INTEGRITY_UNAVAILABLE, max_age=INTEGRITY_MAX_AGE_SECONDS)
_db_status = _SummaryCache("database status", lambda: fetch_lab_data(STATUS_SQL),
                           DB_STATUS_CACHE_SECONDS, DB_STATUS_ERROR_RETRY_SECONDS,
                           DB_STATUS_UNAVAILABLE)
# Reading the files does not fail (what is wrong with a file is said in its
# entry); the fallback is for an error in the reader itself.
def tasks_unavailable():
    """What the payload's ``tasks`` says when the reader itself failed."""
    return json.dumps({"configured": True, "read_at": None,
                       "problem": "the status files could not be read; the dashboard server's "
                                  "log has the cause",
                       "expected": list(EXPECTED_TASKS), "files": []})


_task_status = _SummaryCache(
    "task status files", lambda: json.dumps(read_task_status(STATUS_DIR)),
    TASK_STATUS_CACHE_SECONDS, 30.0, tasks_unavailable())


def integrity_json(wait_seconds):
    """The integrity summary as JSON text for the next payload."""
    return _integrity.get(wait_seconds)


# --------------------------------------------------------------------------
# Short-lived payload cache, shared by all request threads.
# --------------------------------------------------------------------------
class ExportFailed(Exception):
    """The export raised; the cause is in the server log."""


class ExportBusy(Exception):
    """The export did not finish within export_deadline()."""


class _Data:
    """One run of lab_data.sql, kept while the database does not change.

    ``head`` is its JSON object without NOW and without the closing brace,
    ``gz_head`` what the compressor has put out for it so far, and
    ``compressor`` that compressor, never fed again, only copied: each answer
    compresses its own few kilobytes onto a copy, not the whole export.
    """

    def __init__(self, key, data_json):
        now = NOW_MEMBER.match(data_json)
        if now is None:
            raise ValueError("lab_data.sql's object does not begin with NOW")
        self.key, self.now = key, int(now.group(1))
        self.built_at = _clock()
        self.head = ("{" + _open_object(data_json[now.end():])).encode("utf-8")
        self.compressor = zlib.compressobj(6, zlib.DEFLATED, 31)    # 31: a gzip stream
        self.gz_head = self.compressor.compress(self.head)


class _Payload:
    """One answer: a kept export and what was read for it."""

    def __init__(self, data, tail):
        self.data, self.tail = data, tail.encode("utf-8")

    def raw(self):
        return self.data.head + self.tail

    def gz(self):
        compressor = self.data.compressor.copy()
        return b"".join((self.data.gz_head, compressor.compress(self.tail), compressor.flush()))


class _Export:
    """One preparation of the answer, and the event its waiters block on."""

    def __init__(self):
        self.started = time.monotonic()
        self.done = threading.Event()
        self.payload = None
        self.failed = False


_clock = time.monotonic       # the age of a kept export (a test replaces it)
_lock = threading.Lock()      # guards the three below; never held across a query
_cache = {"at": None, "payload": None, "failed_at": None}
_data = None                  # the _Data of the last good export
_inflight = None


def _current_data(job):
    """(the export to answer with, its NOW): the kept one while TOKEN_SQL says
    nothing changed, else a new one."""
    global _data
    # Read BEFORE the export: what is committed while the export runs makes
    # the next comparison differ.
    token = json.loads(fetch_lab_data(TOKEN_SQL))
    key = (token["started"], token["snapshot"], token["lab_date"])
    with _lock:
        data = _data
    if (data is not None and data.key == key
            and _clock() - data.built_at < EXPORT_MAX_AGE_SECONDS):
        return data, token["now"]
    with _lock:
        if _inflight is job:    # let the old one go before the new one is read
            _data, data = None, None
            _cache.update(at=None, payload=None)
    data = _Data(key, fetch_lab_data(SQL))
    return data, data.now


def _run_export(job):
    global _data, _inflight
    try:
        for part in (_integrity, _db_status, _task_status):
            part.get(0)         # start a refresh, if one is due, alongside the export
        # Below, each part is asked again once the export has returned: one
        # whose cached text may still be shipped answers at once, and one
        # that has none, or only one too old to ship, is waited for.
        data, now = _current_data(job)

        def left():
            return max(1.0, export_deadline() - (time.monotonic() - job.started))

        job.payload = _Payload(data, ',"NOW":%d' % now + payload_tail(
            _integrity.get(left()),
            status_json(_db_status.get(left()), _task_status.get(left())),
            json.dumps(LINKS)))
    except Exception:  # DB down, bad creds, missing schema, timeout, ...
        # The driver's message can name the host, port and login; it stays in
        # the server log.
        sys.stderr.write("/api/data export failed:\n" + traceback.format_exc())
        job.failed = True
    with _lock:
        # An export that was given up on (see cached_payload) still ends up
        # here if it ever returns; its result is older than whatever replaced
        # it, so only its own waiters see it.
        if _inflight is job:
            _inflight = None
            if job.failed:
                _cache["failed_at"] = time.monotonic()
            else:
                # Stamped when the export FINISHED: stamping the start would
                # make any export slower than CACHE_SECONDS stale on arrival,
                # i.e. no caching at all exactly when it matters most.
                _data = job.payload.data
                _cache.update(at=time.monotonic(), payload=job.payload, failed_at=None)
    job.done.set()


def cached_payload():
    """The answer to /api/data, as a _Payload at most CACHE_SECONDS old.

    Concurrent callers share one export. Raises ExportFailed if it failed and
    ExportBusy if it has not finished within export_deadline().
    """
    global _inflight
    deadline = export_deadline()
    with _lock:
        now = time.monotonic()
        if _cache["at"] is not None and now - _cache["at"] < CACHE_SECONDS:
            return _cache["payload"]
        if _cache["failed_at"] is not None and now - _cache["failed_at"] < ERROR_RETRY_SECONDS:
            raise ExportFailed()
        job = _inflight
        if job is None or now - job.started > deadline:
            # Nothing running, or what is running has outlived both timeouts
            # (a connection that hangs without erroring): start afresh and
            # leave the old thread to die on its own.
            job = _inflight = _Export()
            threading.Thread(target=_run_export, args=(job,), name="lab-export",
                             daemon=True).start()
    if not job.done.wait(deadline):
        raise ExportBusy()
    if job.failed:
        raise ExportFailed()
    return job.payload


def accepts_gzip(header):
    """Whether an Accept-Encoding header allows gzip: named with q > 0, or
    covered by ``*`` with q > 0 and not itself refused (``gzip;q=0``)."""
    named = None
    star = None
    for part in (header or "").split(","):
        bits = [b.strip() for b in part.split(";")]
        coding = bits[0].lower()
        if not coding:
            continue
        q = 1.0
        for bit in bits[1:]:
            if bit.lower().startswith("q="):
                try:
                    q = float(bit[2:])
                except ValueError:
                    q = 0.0
        if coding in ("gzip", "x-gzip"):
            named = q
        elif coding == "*":
            star = q
    if named is not None:
        return named > 0
    return bool(star)


# --------------------------------------------------------------------------
# HTTP handler: the page itself + the /api/data endpoint, nothing else.
# --------------------------------------------------------------------------
class Handler(SimpleHTTPRequestHandler):
    server_version = "CarasLabDashboard"
    sys_version = ""            # do not advertise the Python version

    def __init__(self, *args, **kwargs):
        self._is_page = False
        super().__init__(*args, directory=HERE, **kwargs)

    def _route(self):
        """Map the request path to PAGE or "/api/data"; None for anything else."""
        path = self.path.split("?", 1)[0].split("#", 1)[0]
        if path in ("/", "", PAGE):
            return PAGE
        if path == "/api/data":
            return path
        return None

    def end_headers(self):
        # On every response, errors included. The page is metadata about
        # unpublished experiments: it must not be framed by another site, and
        # a browser must not second-guess the declared content types.
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        if self._is_page:
            # Revalidate each time, so an upgraded page is picked up at once.
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def guess_type(self, path):
        ctype = super().guess_type(path)
        return ctype + "; charset=utf-8" if ctype == "text/html" else ctype

    def _handle(self, send_body):
        route = self._route()
        if route == "/api/data":
            self.handle_api_data(send_body)
        elif route == PAGE:
            self.path = PAGE
            self._is_page = True
            if send_body:
                super().do_GET()
            else:
                super().do_HEAD()
        else:
            self.send_error(404)

    def do_GET(self):
        self._handle(send_body=True)

    def do_HEAD(self):
        self._handle(send_body=False)

    def _send(self, status, body, extra_headers=(), send_body=True):
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in extra_headers:
            self.send_header(name, value)
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def handle_api_data(self, send_body=True):
        try:
            payload = cached_payload()
        except ExportBusy:
            body = json.dumps({
                "error": "The database export is taking too long.",
                "detail": "The database export has not finished yet. Try again in a "
                          "moment; the dashboard server's log has more.",
                "help_url": HELP_URL,
            }).encode("utf-8")
            self._send(503, body, [("Retry-After", "30")], send_body)
            return
        except Exception:  # ExportFailed, or anything unexpected in the cache
            body = json.dumps({
                "error": "Could not read the database.",
                "detail": "Could not read the database. The dashboard server's "
                          "log has the cause.",
                "help_url": HELP_URL,
            }).encode("utf-8")
            self._send(503, body, [("Retry-After", "5")], send_body)
            return
        if accepts_gzip(self.headers.get("Accept-Encoding", "")):
            self._send(200, payload.gz(),
                       [("Content-Encoding", "gzip"), ("Vary", "Accept-Encoding")], send_body)
        else:
            self._send(200, payload.raw(), [("Vary", "Accept-Encoding")], send_body)

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))


SQL = _load_sql()
INTEGRITY_SQL = _load_sql(INTEGRITY_SQL_PATH)
STATUS_SQL = _load_sql(STATUS_SQL_PATH)


def _link_arg(text):
    label, sep, url = text.partition("=")
    if not sep or not label.strip() or not url:
        raise argparse.ArgumentTypeError("%r is not LABEL=URL" % text)
    problem = link_problem(url)
    if problem:
        raise argparse.ArgumentTypeError("%r: %s" % (url, problem))
    return label.strip(), url


def _forms_url_arg(text):
    problem = link_problem(text) if text else None
    if problem:
        raise argparse.ArgumentTypeError("%r: %s" % (text, problem))
    return text


def _help_url_arg(text):
    problem = help_url_problem(text)
    if problem:
        raise argparse.ArgumentTypeError("%r: %s" % (text, problem))
    return text


def _task_arg(text):
    if not TASK_NAME.match(text):
        raise argparse.ArgumentTypeError("task name %r: use lower-case letters, digits and _"
                                         % text)
    return text


def main():
    global STATUS_DIR, LINKS, EXPECTED_TASKS, HELP_URL
    ap = argparse.ArgumentParser(description="Live Caras Lab dashboard server.")
    ap.add_argument("--version", action="version",
                    version="caraslabdb dashboard " + code_version(),
                    help="print the code version of this checkout and exit")
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8778, help="HTTP port (default 8778)")
    ap.add_argument("--db", help="database name (overrides/sets PGDATABASE)")
    ap.add_argument("--status-dir", metavar="DIR",
                    help="the folder the scheduled tools write their status files "
                         "(<task>.json) to; without it the System status panel says the "
                         "folder is not configured")
    ap.add_argument("--expect", action="extend", nargs="+", type=_task_arg, metavar="TASK",
                    help="the tasks this deployment runs, listed whether their file is there "
                         "or not (repeatable; default: %s)" % ", ".join(STATUS_TASKS))
    ap.add_argument("--forms-url", type=_forms_url_arg, default="forms/", metavar="URL",
                    help="the data-entry forms page, relative to the dashboard or an "
                         "http(s) address (default forms/, where the deployment guide's "
                         "proxy serves it); an empty value leaves the link out")
    ap.add_argument("--help-url", type=_help_url_arg, default=DEFAULT_HELP_URL, metavar="URL",
                    help="where the page's Help links lead: a copy of the lab's wiki, as an "
                         "https:// address or a relative path (default: the wiki on GitHub); "
                         "an empty value leaves every help link out")
    ap.add_argument("--link", type=_link_arg, action="append", default=[],
                    metavar="LABEL=URL",
                    help="another lab web tool to link from the Overview (repeatable)")
    ap.add_argument("--dump", action="store_true",
                    help="write the /api/data payload to stdout and exit")
    args = ap.parse_args()

    STATUS_DIR = args.status_dir
    EXPECTED_TASKS = tuple(dict.fromkeys(args.expect or STATUS_TASKS))
    _task_status.unavailable = tasks_unavailable()
    LINKS = tool_links(args.forms_url, args.link)
    HELP_URL = args.help_url
    if args.db:
        os.environ["PGDATABASE"] = args.db
    os.environ.setdefault("PGDATABASE", "lab")
    if args.dump:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdout.write(fetch_payload() + "\n")
        return

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    url = "http://%s:%d/" % (args.host, args.port)
    print("Caras Lab live dashboard serving at %s" % url)
    print("  version  : %s" % code_version())
    print("  database : %s" % os.environ.get("PGDATABASE"))
    print("  data API : %sapi/data" % url)
    print("  timeouts : connect %d s, export %d s" % (connect_timeout(), statement_timeout()))
    print("  caches   : payload %g s, export %g s at most while the database is unchanged, "
          "integrity summary %g s (never older than %g s), database status %g s, "
          "status files %g s"
          % (CACHE_SECONDS, EXPORT_MAX_AGE_SECONDS, INTEGRITY_CACHE_SECONDS,
             INTEGRITY_MAX_AGE_SECONDS, DB_STATUS_CACHE_SECONDS, TASK_STATUS_CACHE_SECONDS))
    print("  status   : %s" % (STATUS_DIR or "no --status-dir (the panel says so)"))
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("  WARNING  : listening on %s with no authentication and no TLS -- "
              "anyone who can reach this port can read the whole database export."
              % args.host)
    print("Press Ctrl+C to stop.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()

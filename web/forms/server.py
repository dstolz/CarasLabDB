#!/usr/bin/env python3
"""Forms server: data entry for one session of one subject (design_docs/forms.md).

Serves the page (forms.html, forms.js, forms.css) and a JSON API under
/api/ that reads and writes the lab database through the SQL functions made
for it: lab.fn_publish_form (templates), lab.fn_add_subject_form (a template
put to use for a subject in a project), lab.fn_record_observation (an entry,
or its correction), lab.fn_set_entry_note, lab.fn_set_entry_tags,
lab.fn_retract and lab.fn_set_variable (a subject's baseline weight,
/api/baseline). An entry takes existing tags only; a new tag is registered
where forms are designed (a template's own tags, or /api/tag/register). After every
change to a subject's entries it regenerates that subject's CSV for the
project (csv_export.py) under --csv-root. /api/series is the read behind the
page's plot: one field over the sessions of a subject, and of the other
subjects on the same template.

Every lab member signs in with their own database login. The server opens a
connection as that login and keeps it, in memory only, for the browser
session that signed in (an HttpOnly, SameSite=Strict cookie names it). The
server keeps no copy of the password; the database client library (libpq)
keeps it inside that connection, in this process's memory, until the
connection is closed. So every row an entry writes
carries the member's own login, as it would from a client, and the database's
privileges -- not this server -- decide what the member may do. There is
never a shared writing login. A session ends at sign-out, after
--idle-minutes without a request, after --max-hours in all, or when its
connection is lost.

Requests that change something must be POSTs carrying the header
X-CarasLab-Forms: 1 and, when the browser sends one, an Origin among
--public-origin (or the request's own host). A POST that needs a session
also names, in X-CarasLab-Login (percent-encoded), the login the page shows
(for an entry sent from the outbox, its author's): a browser has one cookie,
so after a sign-in in another tab the cookie may be another member's, and
such a request is answered 401 signed_out with nothing done. Bodies are
JSON, at most 1 MiB,
and may not contain a JSON number with a fraction or exponent: a value is
sent as the text the user typed, and the database stores that text.

Every JSON answer also says whether the browser has a live session and how
many seconds it has left (X-CarasLab-Session-Login, -Expires-In): the page
keeps the last statement, and while this server cannot be reached it lets
entries into its outbox only for that login and only until then. The
service worker forms-sw.js, served with the SHA-256 of each file it keeps
written into it, keeps a copy of the page (never an answer of /api/), so that
the page opens while this server cannot be reached.

Run it bound to 127.0.0.1 (the default) behind the reverse proxy that gives
the lab HTTPS and its campus sign-in (design_docs/deployment-windows.md);
the cookie is marked Secure unless --insecure-cookie is given for testing
on http://localhost.

CSV files the server could not write (on Windows, a file open in Excel is
locked) are retried every minute. Those retries, and --rebuild-csv, read
the database as the login in the PG* environment variables: a login that
inherits lab_ro (lab_forms in the deployment guide). Without one, a pending
file waits for the next change to that subject. The server and
--rebuild-csv take the same lock on the CSV root (csv_export.root_lock), so
the rebuild can run while the server does.

The times in the CSV files are in --csv-time-zone or, without it, in the
zone the database gives the login when it connects (its ALTER DATABASE or
ALTER ROLE setting, else the server's timezone). Every connection the server
opens then sets its own session to UTC, which is what the JSON API answers
in.

Connection settings for every login come from the libpq environment
(PGHOST, PGPORT, PGDATABASE, PGSSLMODE, ...); a member's login and password
come from the sign-in form. Requires psycopg 3.

Usage:
    PGDATABASE=lab python web/forms/server.py --csv-root D:\\LabForms
    # then open http://127.0.0.1:8779/  (with --insecure-cookie when testing over http)

    # regenerate every subject's CSV and exit (as the PG* login), leaving a
    # status file (caraslabdb-task-status/1, tools/task_status.py) for monitoring:
    PGDATABASE=lab PGUSER=lab_forms python web/forms/server.py --csv-root D:\\LabForms --rebuild-csv
        --status-dir C:\\ProgramData\\CarasLabDB\\status
"""

import argparse
import datetime as _dt
import decimal
import hashlib
import json
import os
import re
import secrets
import sys
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import csv_export  # noqa: E402


def _load_task_status():
    """tools/task_status.py of this checkout, the one writer of the status
    files (caraslabdb-task-status/1), loaded by its path so that tools/ is not
    put on sys.path."""
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.dirname(HERE)), "tools", "task_status.py")
    spec = importlib.util.spec_from_file_location("caraslabdb_task_status", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


task_status = _load_task_status()


def code_version():
    """The code version of this checkout: the file VERSION at its root, like
    27A (tools/code_version.py). "unknown" when the file cannot be read."""
    try:
        with open(os.path.join(os.path.dirname(os.path.dirname(HERE)), "VERSION"),
                  encoding="ascii") as f:
            return f.read().strip() or "unknown"
    except (OSError, ValueError):
        return "unknown"


SCHEMA_VERSION = 1
MAX_BODY = 1 << 20
# A session's date and time with its UTC offset: a date alone, or a time
# without an offset, would be read in the database session's zone.
ZONED = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?"
                   r"(Z|[+-][0-9]{2}(:?[0-9]{2})?)")
# The header a POST names the page's login in (percent-encoded).
LOGIN_HEADER = "X-CarasLab-Login"
CONNECT_TIMEOUT = 10
STATEMENT_TIMEOUT_MS = 30000
LIST_LIMIT = 50
# The most entries api/entries lists, newest first; it says when there are more.
ENTRY_LIMIT = 500
TAG_LIMIT = 5000
# The most entries one plot reads. A request for more is refused, never cut
# short: a mean over part of the subjects would be a wrong number.
SERIES_LIMIT = 20000
# The mean of a number field is rounded to this many more decimals than the
# values it is the mean of have.
MEAN_EXTRA_PLACES = 2
CSV_RETRY_SECONDS = 60
FAILED_LOGIN_LIMIT = 5
FAILED_LOGIN_PAUSE = 30.0

STATIC = {
    "/": ("forms.html", "text/html; charset=utf-8"),
    "/forms.html": ("forms.html", "text/html; charset=utf-8"),
    "/forms.js": ("forms.js", "text/javascript; charset=utf-8"),
    "/forms.css": ("forms.css", "text/css; charset=utf-8"),
}
# The service worker (forms-sw.js) keeps a copy of the page so that it opens
# while this server cannot be reached. It is served from the page's own
# folder, so its scope is the page's folder (/forms/ behind the proxy). The
# server writes into it, in place of WORKER_MANIFEST_SLOT, the SHA-256 of each
# file it keeps, as this server would serve them now: a changed file changes
# the worker's bytes, so the browser installs it again and the worker keeps
# the new copy, in a cache of its own version, checked against those hashes.
WORKER = "/forms-sw.js"
WORKER_FILE = "forms-sw.js"
WORKER_MANIFEST_SLOT = b"/*CARASLAB-FORMS-MANIFEST*/null"
# The files the worker keeps, by the address relative to the page's folder
# ("./" is the page itself).
WORKER_KEEPS = (("./", "forms.html"), ("forms.js", "forms.js"), ("forms.css", "forms.css"))
CSP = ("default-src 'self'; script-src 'self'; worker-src 'self'; style-src 'self'; "
       "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'none'; frame-ancestors 'none'")
# Every JSON answer says whether this browser has a live session, and until
# when, as the server sees it now: the login (percent-encoded) and the
# whole seconds left before the session ends (the earlier of --idle-minutes
# after its last request and --max-hours after its sign-in). Without the
# two, the browser has none. The page keeps the last such statement, and
# while the server cannot be reached it lets entries be made only for that
# login and only until then (design_docs/forms.md §7, §8).
SESSION_LOGIN_HEADER = "X-CarasLab-Session-Login"
SESSION_EXPIRES_HEADER = "X-CarasLab-Session-Expires-In"

# The SQLSTATEs whose message is written by the schema for people to read
# (lab.fn_* RAISE EXCEPTION, constraint and privilege errors). Anything else
# is answered with a fixed message and logged.
READABLE_SQLSTATE_CLASSES = ("22", "23", "P0", "CL")


def _log(msg):
    sys.stderr.write("[%s] %s\n" % (_dt.datetime.now().isoformat(timespec="seconds"), msg))
    sys.stderr.flush()


def _psycopg():
    try:
        import psycopg
    except ImportError:
        sys.exit("forms server: psycopg 3 is required (python -m pip install \"psycopg[binary]\")")
    return psycopg


def _json_default(value):
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, (uuid.UUID, decimal.Decimal)):
        return str(value)
    raise TypeError("cannot send %r" % type(value))


def _no_float(text):
    raise ValueError("a JSON number with a fraction or exponent: send values as text")


class ApiError(Exception):
    """An error answered to the browser as {"error": message, ...extra}."""

    def __init__(self, status, message, **extra):
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra


# --------------------------------------------------------------------------
# Sessions: one database connection per signed-in browser session.
# --------------------------------------------------------------------------
class Session:
    def __init__(self, conn, login, person_id, person_name, can_write):
        self.conn = conn
        self.login = login
        self.person_id = person_id
        self.person_name = person_name
        self.can_write = can_write
        self.lock = threading.Lock()
        self.created = time.monotonic()
        self.last_used = self.created
        self.ended = False

    def close(self):
        """End the session. Its connection is never closed under a request
        of it that holds self.lock on another thread: that request closes it
        when it is done (with_conn), and none starts on it after this."""
        self.ended = True
        if self.lock.acquire(blocking=False):
            try:
                self.close_conn()
            finally:
                self.lock.release()

    def close_conn(self):
        try:
            self.conn.close()       # a second call does nothing
        except Exception:
            pass


class SessionStore:
    def __init__(self, idle_seconds, max_seconds, max_sessions=200):
        self.idle_seconds = idle_seconds
        self.max_seconds = max_seconds
        self.max_sessions = max_sessions
        self._sessions = {}
        self._lock = threading.Lock()
        self._failures = {}
        self.clock = time.monotonic     # of the failed sign-ins (a test may set it)

    @staticmethod
    def _key(token):
        return hashlib.sha256(token.encode("ascii", "replace")).hexdigest()

    def add(self, session):
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._expire_locked()
            if len(self._sessions) >= self.max_sessions:
                oldest = min(self._sessions, key=lambda k: self._sessions[k].last_used)
                self._sessions.pop(oldest).close()
            self._sessions[self._key(token)] = session
        return token

    def get(self, token):
        if not token:
            return None
        with self._lock:
            self._expire_locked()
            s = self._sessions.get(self._key(token))
            if s is not None:
                s.last_used = time.monotonic()
            return s

    def peek(self, token):
        """The live session TOKEN names, or None; unlike get, not a use of
        it (its idle time is not reset)."""
        if not token:
            return None
        with self._lock:
            self._expire_locked()
            return self._sessions.get(self._key(token))

    def expires_in(self, session):
        """Seconds until SESSION ends if nothing uses it meanwhile: the
        earlier of its idle limit and its maximum age."""
        now = time.monotonic()
        return max(0.0, min(session.last_used + self.idle_seconds,
                            session.created + self.max_seconds) - now)

    def remove(self, token):
        with self._lock:
            s = self._sessions.pop(self._key(token), None)
        if s is not None:
            s.close()

    def _expire_locked(self):
        now = time.monotonic()
        for k, s in list(self._sessions.items()):
            if now - s.last_used > self.idle_seconds or now - s.created > self.max_seconds \
                    or s.conn.closed:
                self._sessions.pop(k).close()

    def expire(self):
        with self._lock:
            self._expire_locked()

    # Repeated failed sign-ins for one login are slowed down: after
    # FAILED_LOGIN_LIMIT failures, each less than FAILED_LOGIN_PAUSE after the
    # one before, sign-ins are refused until FAILED_LOGIN_PAUSE has passed
    # since the last. Then the count starts again, so a failure now and then
    # cannot keep a member out.
    def check_failures(self, login):
        with self._lock:
            n, last = self._failures.get(login, (0, 0.0))
            if n >= FAILED_LOGIN_LIMIT and self.clock() - last < FAILED_LOGIN_PAUSE:
                return False
            return True

    def record_failure(self, login, failed):
        with self._lock:
            now = self.clock()
            # A count whose pause has passed is forgotten (also keeps the table small).
            for k, (_, last) in list(self._failures.items()):
                if now - last >= FAILED_LOGIN_PAUSE:
                    del self._failures[k]
            if failed:
                n, _ = self._failures.get(login, (0, 0.0))
                self._failures[login] = (n + 1, now)
            else:
                self._failures.pop(login, None)


# --------------------------------------------------------------------------
# SQL. Every identifier is fixed here; requests supply values only.
# --------------------------------------------------------------------------
SQL_WHOAMI = """
SELECT session_user::text,
       pg_has_role(session_user, 'lab_rw', 'MEMBER') AS can_write,
       (SELECT rolsuper FROM pg_roles WHERE rolname = session_user) AS is_super,
       lab.fn_current_person() AS person_id,
       (SELECT full_name FROM lab.person WHERE person_id = lab.fn_current_person()) AS person_name,
       (SELECT max(version) FROM lab.schema_version) AS schema_version
"""

SQL_FORMS = """
SELECT f.name, f.label, f.description, f.retired_at, f.created_at,
       (SELECT max(v.version) FROM lab.form_version v WHERE v.form_name = f.name) AS latest_version,
       (SELECT count(*) FROM lab.subject_form sf WHERE sf.form_name = f.name) AS n_subject_forms,
       (SELECT count(*) FROM lab.observation_event o WHERE o.form_name = f.name) AS n_entries
FROM lab.form f
ORDER BY f.retired_at IS NOT NULL, lower(f.label), f.name
"""

SQL_FORM = "SELECT name, label, description, retired_at, created_at FROM lab.form WHERE name = %s"
SQL_FORM_VERSIONS = """
SELECT v.version, v.note, v.created_at, v.created_login, p.full_name AS created_by_name
FROM lab.form_version v LEFT JOIN lab.person p ON p.person_id = v.created_by
WHERE v.form_name = %s ORDER BY v.version
"""
SQL_FORM_VERSION = """
SELECT version, definition::text AS definition FROM lab.form_version
WHERE form_name = %s AND version = coalesce(%s, (SELECT max(version) FROM lab.form_version
                                                 WHERE form_name = %s))
"""
SQL_VARIABLES_NAMED = """
SELECT name, label, description, units, value_type, applies_to, retired_at
FROM lab.variable WHERE name = ANY(%s::text[])
"""
SQL_VARIABLE_SEARCH = """
SELECT name, label, description, units, value_type, applies_to, retired_at
FROM lab.variable
WHERE name <> 'entry note'
  AND (%s = '' OR name ILIKE '%%' || %s || '%%' OR label ILIKE '%%' || %s || '%%')
ORDER BY retired_at IS NOT NULL, name LIMIT %s
"""
# The tags that can be put on an entry (an event), retired ones marked, with
# the policy of their namespace; and the namespaces themselves, for the
# places where a new tag may be made.
SQL_TAGS = """
SELECT t.tag, t.namespace, t.value,
       CASE WHEN t.namespace = 'tag' THEN t.value ELSE t.tag END AS display,
       t.description, t.retired_at IS NOT NULL AS retired,
       n.mutability, n.cardinality
FROM lab.tag t JOIN lab.tag_namespace n ON n.namespace = t.namespace
WHERE 'event' = ANY (n.applies_to)
ORDER BY t.namespace <> 'tag', t.namespace, t.value
LIMIT %s
"""
SQL_TAG_NAMESPACES = """
SELECT n.namespace, n.description, n.mutability, n.cardinality, n.open_vocabulary
FROM lab.tag_namespace n
WHERE 'event' = ANY (n.applies_to)
ORDER BY n.namespace <> 'tag', n.namespace
"""
SQL_TAG_CHECK = """
SELECT lab.fn_canonical_tag(%s) AS tag, lab.fn_tag_problem('event', %s) AS problem,
       EXISTS (SELECT 1 FROM lab.tag t WHERE t.tag = lab.fn_canonical_tag(%s)) AS is_registered
"""
SQL_SUBJECT_SEARCH = """
SELECT s.subject_id, p.name AS project, sp.common_name AS species, s.sex,
       sc.is_endpointed
FROM lab.subject s
JOIN lab.project p ON p.project_id = s.project_id
LEFT JOIN lab.species sp ON sp.code = s.species_code
JOIN lab.subject_current sc ON sc.subject_id = s.subject_id
WHERE %s = '' OR s.subject_id ILIKE '%%' || %s || '%%'
ORDER BY sc.is_endpointed, s.subject_id LIMIT %s
"""
SQL_PROJECTS = """
SELECT project_id, name, is_active FROM lab.project ORDER BY NOT is_active, lower(name)
"""
SQL_SUBJECT = """
SELECT s.subject_id, s.project_id, p.name AS project, pb.svg AS project_badge,
       s.species_code, sp.common_name AS species,
       s.sex, s.strain, s.genotype, s.source, s.date_of_birth, s.notes,
       sc.latest_weight_g, sc.latest_weight_at, sc.is_endpointed, sc.endpoint_at
FROM lab.subject s
JOIN lab.project p ON p.project_id = s.project_id
LEFT JOIN lab.project_badge pb ON pb.project_id = s.project_id
LEFT JOIN lab.species sp ON sp.code = s.species_code
JOIN lab.subject_current sc ON sc.subject_id = s.subject_id
WHERE s.subject_id = %s
"""
SQL_SUBJECT_FORMS = """
SELECT sf.subject_form_id, sf.subject_id, sf.project_id, p.name AS project,
       pb.svg AS project_badge, sf.form_name,
       f.label AS form_label, sf.form_version,
       (SELECT max(v.version) FROM lab.form_version v WHERE v.form_name = sf.form_name)
           AS latest_version,
       sf.notes, sf.retired_at, f.retired_at AS form_retired_at, sf.created_at,
       (SELECT count(*) FROM lab.observation_active oa
         WHERE oa.subject_form_id = sf.subject_form_id) AS n_entries,
       (SELECT max(oa.occurred_at) FROM lab.observation_active oa
         WHERE oa.subject_form_id = sf.subject_form_id) AS last_entry_at
FROM lab.subject_form sf
JOIN lab.project p ON p.project_id = sf.project_id
LEFT JOIN lab.project_badge pb ON pb.project_id = sf.project_id
JOIN lab.form f ON f.name = sf.form_name
WHERE sf.subject_id = %s
ORDER BY sf.retired_at IS NOT NULL, lower(p.name), sf.created_at, sf.form_name
"""
SQL_SUBJECT_FORM = """
SELECT sf.subject_form_id, sf.subject_id, sf.project_id, p.name AS project,
       pb.svg AS project_badge,
       p.description AS project_description, p.started_on AS project_started_on,
       sf.form_name, f.label AS form_label, f.description AS form_description,
       sf.form_version, sf.retired_at,
       (SELECT max(v.version) FROM lab.form_version v WHERE v.form_name = sf.form_name)
           AS latest_version
FROM lab.subject_form sf
JOIN lab.project p ON p.project_id = sf.project_id
LEFT JOIN lab.project_badge pb ON pb.project_id = sf.project_id
JOIN lab.form f ON f.name = sf.form_name
WHERE sf.subject_form_id = %s
"""
SQL_MEMBERS = """
SELECT p.full_name, m.role FROM lab.project_member m JOIN lab.person p USING (person_id)
WHERE m.project_id = %s ORDER BY m.role = 'PI' DESC, lower(p.full_name)
"""
SQL_SUBJECT_TAGS = """
SELECT display_tag FROM lab.tag_current WHERE entity_kind = 'subject' AND subject_id = %s
ORDER BY tag
"""
SQL_CURRENT_VARIABLES = """
SELECT c.variable, c.label, c.units, c.value_type, c.value, c.set_at
FROM lab.variable_current c
WHERE c.entity_kind = %s AND c.entity_id = %s AND c.variable = ANY(%s::text[])
"""
SQL_LAST_SURGERY = """
SELECT e.occurred_at, s.procedure, s.target_region, s.hemisphere, s.outcome
FROM lab.event_active e JOIN lab.surgery_event s USING (event_id)
WHERE e.subject_id = %s ORDER BY e.occurred_at DESC, e.event_id DESC LIMIT 1
"""
SQL_ENTRIES = """
SELECT oa.event_id, oa.entry_id, oa.supersedes, oa.form_name, oa.form_version, oa.session_label,
       oa.occurred_at, oa.recorded_at, oa.recorded_login, per.full_name AS entered_by,
       oa.field_values::text AS field_values, oa.note, oa.subject_form_id, oa.tags,
       (SELECT max(vv.value_id) FROM lab.variable_value vv
        WHERE vv.event_id = oa.event_id AND vv.variable = 'entry note') AS note_value_id
FROM lab.observation_active oa
LEFT JOIN lab.person per ON per.person_id = oa.recorded_by
WHERE oa.subject_form_id = %s
ORDER BY oa.occurred_at DESC, oa.event_id DESC
LIMIT %s
"""
SQL_NOTE_HISTORY = """
SELECT vv.value_id, vv.op, vv.value_text, vv.set_at, vv.set_login, per.full_name AS set_by
FROM lab.variable_value vv LEFT JOIN lab.person per ON per.person_id = vv.set_by
WHERE vv.event_id = ANY(%s::uuid[]) AND vv.variable = 'entry note'
  AND coalesce(vv.note, '') NOT LIKE 'carried forward from %%'
ORDER BY vv.value_id
"""
# A change of an entry's note names the note it replaces (api/entry/note):
# note_value_id of api/entries, the newest row of the entry's 'entry note'
# log (a set, an unset, or the row a correction carried), or null when the
# entry never had one. The comparison is made under the two locks
# lab.fn_set_entry_note takes, in its order (the entry's, then the one
# lab.fn_variable_value_policy takes for the entry's note), inside the
# transaction that calls it, so no other change of the note comes between
# the comparison and the write.
ENTRY_NOTE_VARIABLE = "entry note"
SQL_ENTRY_LOCK = """
SELECT pg_advisory_xact_lock(hashtextextended(
    concat_ws(':', 'lab.observation', %s::uuid), 0))
"""
SQL_ENTRY_NOTE_LATEST = """
SELECT vv.value_id, CASE WHEN vv.op = 'set' THEN vv.value_text END AS note, vv.set_at,
       vv.set_login, per.full_name AS set_by
FROM lab.variable_value vv LEFT JOIN lab.person per ON per.person_id = vv.set_by
WHERE vv.event_id = %s::uuid AND vv.variable = 'entry note'
ORDER BY vv.value_id DESC LIMIT 1
"""
# Whether the entry takes a note at all: it is an entry, and neither corrected
# nor withdrawn. One that does not is refused by lab.fn_set_entry_note with
# its own reason, which says more than "the note has changed".
SQL_ENTRY_TAKES_NOTE = """
SELECT EXISTS (SELECT 1 FROM lab.observation_event o WHERE o.event_id = %s::uuid)
       AND NOT EXISTS (SELECT 1 FROM lab.event e WHERE e.supersedes = %s::uuid)
       AND NOT EXISTS (SELECT 1 FROM lab.retraction r WHERE r.event_id = %s::uuid) AS takes
"""
SQL_FORM_DEFINITIONS = """
SELECT version, definition::text AS definition FROM lab.form_version
WHERE form_name = %s ORDER BY version
"""
SQL_FORM_PROJECT_COUNT = """
SELECT count(DISTINCT project_id) AS n FROM lab.subject_form WHERE form_name = %s
"""
# One variable over the sessions of a template's subject forms: every active
# entry (lab.observation_active: neither corrected nor withdrawn) with the
# variable's current value as the text stored, NULL when the entry has none.
# session_no is the entry's place among the active entries of its subject
# form, in the CSV's order (session time, then entry id); an entry without a
# value still counts as a session. The two filters take whole subject forms,
# so they do not change the numbering.
SQL_SERIES = """
SELECT oa.subject_form_id, oa.subject_id, p.name AS project, oa.occurred_at, oa.session_label,
       row_number() OVER (PARTITION BY oa.subject_form_id
                          ORDER BY oa.occurred_at, oa.entry_id) AS session_no,
       oa.field_values ->> %s AS value
FROM lab.observation_active oa
JOIN lab.project p ON p.project_id = oa.project_id
WHERE oa.form_name = %s
  AND (%s::uuid IS NULL OR oa.subject_form_id = %s::uuid)
  AND (%s::uuid IS NULL OR oa.project_id = %s::uuid)
ORDER BY oa.subject_id, p.name, oa.subject_form_id, session_no
LIMIT %s
"""
SQL_ENTRY_KEY = """
SELECT sf.subject_form_id, sf.subject_id, sf.project_id
FROM lab.observation_event o JOIN lab.subject_form sf USING (subject_form_id)
WHERE o.event_id = %s
"""
# The subject's baseline weight (design_docs/forms.md §2.3) is the subject
# variable 'baseline weight', the one the forms' header, the husbandry grid
# and the clients' subject cache read. Every value it has had is a row of
# lab.variable_value; the current one is the latest row, by value_id, when
# that row is a 'set' (as lab.variable_current has it).
BASELINE_VARIABLE = "baseline weight"
BASELINE_UNITS = "g"          # the units of a first value, when the variable is not defined yet
SQL_BASELINE_DEFINITION = """
SELECT name, label, units, value_type, applies_to, retired_at FROM lab.variable WHERE name = %s
"""
SQL_BASELINE_HISTORY = """
SELECT vv.value_id, vv.op, coalesce(vv.value_text, vv.value_num::text) AS value, vv.note,
       vv.set_at, vv.set_login, per.full_name AS set_by
FROM lab.variable_value vv LEFT JOIN lab.person per ON per.person_id = vv.set_by
WHERE vv.entity_kind = 'subject' AND vv.subject_id = %s AND vv.variable = %s
ORDER BY vv.value_id DESC
"""
# The subject's latest weight on record (design_docs/forms.md §2.3), which the
# subject's card compares with its baseline weight: the newest by session time
# (then event id, as lab.subject_current breaks ties) of its active husbandry
# weights (weight_g, grams) and of the values of its active form entries in
# the field their template version marks "body_weight", in that variable's
# units. The value is the text stored; an entry without a value in that field
# is not a weight.
SQL_LATEST_WEIGHT = """
SELECT w.source, w.event_id, w.occurred_at, w.value, w.units, w.form_name, w.form_label,
       w.session_label, w.variable
FROM (
    SELECT 'husbandry'::text AS source, e.event_id, e.occurred_at, h.weight_g::text AS value,
           'g'::text AS units, NULL::text AS form_name, NULL::text AS form_label,
           NULL::text AS session_label, NULL::text AS variable
    FROM lab.husbandry_event h
    JOIN lab.event_active e ON e.event_id = h.event_id
    WHERE e.subject_id = %s AND h.weight_g IS NOT NULL
    UNION ALL
    SELECT 'form', oa.event_id, oa.occurred_at, oa.field_values ->> bw.variable, v.units,
           oa.form_name, f.label, oa.session_label, bw.variable
    FROM lab.observation_active oa
    JOIN lab.form_version fv ON fv.form_name = oa.form_name AND fv.version = oa.form_version
    JOIN lab.form f ON f.name = oa.form_name
    CROSS JOIN LATERAL (
        SELECT fl.value ->> 'variable' AS variable
        FROM jsonb_array_elements(fv.definition -> 'sections') sec(value)
        CROSS JOIN LATERAL jsonb_array_elements(sec.value -> 'fields') fl(value)
        WHERE fl.value -> 'body_weight' = 'true'::jsonb
    ) bw
    LEFT JOIN lab.variable v ON v.name = bw.variable
    WHERE oa.subject_id = %s AND oa.field_values ? bw.variable
) w
ORDER BY w.occurred_at DESC, w.event_id DESC
LIMIT 1
"""
# The lock lab.fn_variable_value_policy takes for one (entity, variable): a
# writer that holds it is the only one adding a value for that pair, so a
# check of the latest value and the write after it are one step.
SQL_VARIABLE_LOCK = """
SELECT pg_advisory_xact_lock(hashtextextended(
    concat_ws(':', 'lab.variable', %s::text, %s::text, %s::text), 0))
"""


# --------------------------------------------------------------------------
# The breeding colony and the IACUC protocols (forms.md §2.4). Pairs, litters
# and protocols are mutable records (lab.row_history keeps every change), the
# approved number of a species too; which protocol an animal is on is the
# append-only log written through lab.fn_assign_protocol and
# lab.fn_withdraw_protocol_assignment. Every editable column travels as the
# text PostgreSQL prints for it, so the page sends back exactly what it read
# (the "expect" of a change, compared under the row's lock).
# --------------------------------------------------------------------------
# kind -> (table, key column, [(column, kind)]): the identifiers of the
# statements below, never a name a request gives.
COLONY_KINDS = {
    "pair": ("lab.breeder_pair", "pair_code",
             [("dam_subject_id", "text"), ("sire_subject_id", "text"), ("arrived_on", "date"),
              ("retired_on", "date"), ("notes", "text")]),
    "litter": ("lab.litter", "litter_id",
               [("pair_code", "text"), ("litter_number", "int"), ("born_on", "date"),
                ("n_pups", "int"), ("scheduled_wean_on", "date"), ("claimed_by", "uuid"),
                ("notes", "text")]),
    "protocol": ("lab.protocol", "code",
                 [("title", "text"), ("description", "text"), ("approved_on", "date"),
                  ("expires_on", "date")]),
}
COLONY_CASTS = {"text": "%s", "date": "%s::date", "int": "%s::integer", "uuid": "%s::uuid"}
COLONY_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
COLONY_WHOLE_RE = re.compile(r"^(0|[1-9][0-9]*)$")


def colony_select(kind, lock=False):
    table, key, cols = COLONY_KINDS[kind]
    return "SELECT %s::text AS %s, %s FROM %s WHERE %s = %%s%s" % (
        key, key, ", ".join("%s::text AS %s" % (c, c) for c, _ in cols), table, key,
        " FOR UPDATE" if lock else "")


SQL_COLONY_PAIRS = """
SELECT pair_code, dam_subject_id, sire_subject_id, arrived_on::text AS arrived_on,
       retired_on::text AS retired_on, notes, created_at
FROM lab.breeder_pair ORDER BY pair_code
"""
SQL_COLONY_LITTERS = """
SELECT litter_id, pair_code, litter_number::text AS litter_number, born_on::text AS born_on,
       n_pups::text AS n_pups, scheduled_wean_on::text AS scheduled_wean_on,
       claimed_by::text AS claimed_by, notes, created_at,
       (SELECT count(*) FROM lab.birth_event b JOIN lab.event_active e USING (event_id)
        WHERE b.litter_id = l.litter_id) AS births
FROM lab.litter l ORDER BY pair_code, litter_number, litter_id
"""
SQL_COLONY_PROTOCOLS = """
SELECT code, title, description, approved_on::text AS approved_on,
       expires_on::text AS expires_on, lab.fn_protocol_expired(expires_on) AS is_expired,
       created_at
FROM lab.protocol ORDER BY code
"""
SQL_COLONY_LIMITS = """
SELECT protocol_code, species_code, approved_n::text AS approved_n, note
FROM lab.protocol_species_limit ORDER BY protocol_code, species_code
"""
SQL_COLONY_USAGE = """
SELECT protocol_code, species_code, approved_n, n_ever_assigned, n_current_alive, n_remaining,
       limit_note
FROM lab.protocol_usage ORDER BY protocol_code, species_code NULLS LAST
"""
SQL_COLONY_ASSIGNMENTS = """
SELECT h.assignment_id, h.subject_id, h.protocol_code, h.assigned_on::text AS assigned_on,
       h.note, h.assigned_at, h.assigned_login, p.full_name AS assigned_by_name,
       h.is_current, h.is_withdrawn, h.withdrawal_reason, h.withdrawn_at, h.withdrawn_login,
       sc.is_endpointed
FROM lab.protocol_assignment_history h
LEFT JOIN lab.person p ON p.person_id = h.assigned_by
LEFT JOIN lab.subject_current sc ON sc.subject_id = h.subject_id
ORDER BY h.assignment_id
"""
SQL_COLONY_SPECIES = "SELECT code, common_name FROM lab.species ORDER BY common_name, code"
SQL_COLONY_PROJECTS = """
SELECT project_id::text AS project_id, name FROM lab.project WHERE is_active
ORDER BY lower(name), project_id
"""
# The highest number among the subject ids written SUBJ-ID-0123 (0: none). A
# pup's id is the next one: PUP_ID and four digits, never one below it.
PUP_ID, PUP_ID_LAST = "SUBJ-ID-%04d", 9999
SQL_PUP_ID_HIGHEST = """
SELECT coalesce(max(right(subject_id, 4)::integer), 0) AS highest
FROM lab.subject WHERE subject_id ~ '^SUBJ-ID-[0-9]{4}$'
"""
SQL_LITTER_PUPS_NAMED = """
SELECT DISTINCT e.subject_id FROM lab.birth_event b JOIN lab.event e USING (event_id)
WHERE b.litter_id = %s AND e.subject_id = ANY (%s::text[]) ORDER BY 1
"""
SQL_COLONY_PEOPLE = """
SELECT person_id::text AS person_id, full_name FROM lab.person
WHERE is_active OR person_id IN (SELECT claimed_by FROM lab.litter WHERE claimed_by IS NOT NULL)
ORDER BY full_name, person_id
"""
SQL_COLONY_LIMIT_ROW = """
SELECT approved_n::text AS approved_n, note FROM lab.protocol_species_limit
WHERE protocol_code = %s AND species_code = %s FOR UPDATE
"""

# --------------------------------------------------------------------------
# The plot: which fields can be drawn, and the mean of a number field.
# --------------------------------------------------------------------------
YES_NO = [{"value": "yes", "label": "Yes"}, {"value": "no", "label": "No"}]


def plot_field_list(definitions, variables):
    """The fields a template has had over its versions, for the plot's picker.

    DEFINITIONS are the template's definitions, oldest version first;
    VARIABLES maps a variable name to its lab.variable row. A field is listed
    once, where it first appears, with the label and widget of the newest
    version that has it. kind says how it is drawn: "number" (a number
    variable, on a number axis), "category" (a choice or yes/no, on an axis
    of its options) or None (text, dates and times are not drawn). The
    options of a choice are the newest version's, then any an older version
    had, so that a value entered on an older version still has its place.
    """
    fields, order = {}, []
    for definition in definitions:
        for sec in definition.get("sections", []):
            for f in sec.get("fields", []):
                name = f.get("variable")
                if not name or f.get("widget") in ("heading", "instruction"):
                    continue
                if name not in fields:
                    order.append(name)
                    fields[name] = {"options": []}
                entry = fields[name]
                entry["widget"] = f.get("widget")
                entry["label"] = f.get("label")
                newer = YES_NO if f.get("widget") == "yesno" else (f.get("options") or [])
                seen = {o.get("value") for o in newer}
                entry["options"] = [dict(o) for o in newer] + [
                    o for o in entry["options"] if o.get("value") not in seen]
    out = []
    for name in order:
        entry, var = fields[name], variables.get(name) or {}
        if var.get("value_type") == "number":
            kind = "number"
        elif entry["widget"] in ("choice", "yesno"):
            kind = "category"
        else:
            kind = None
        out.append({"variable": name, "label": entry["label"] or var.get("label") or name,
                    "units": var.get("units"), "widget": entry["widget"], "kind": kind,
                    "options": entry["options"] if kind == "category" else []})
    return out


def mean_text(values, places):
    """The mean of the Decimals VALUES, computed exactly, then rounded to
    PLACES decimals (ties away from zero, as PostgreSQL rounds a numeric) and
    written with all of them: "69.200" says to how many it is known."""
    digits = max(len(v.as_tuple().digits) + abs(v.as_tuple().exponent) for v in values)
    with decimal.localcontext() as ctx:
        ctx.prec = digits + places + len(str(len(values))) + 10
        mean = sum(values, decimal.Decimal(0)) / len(values)
        rounded = mean.quantize(decimal.Decimal(1).scaleb(-places),
                                rounding=decimal.ROUND_HALF_UP)
    return format(abs(rounded) if rounded == 0 else rounded, "f")   # never "-0.00"


# --------------------------------------------------------------------------
# The application: configuration, CSV bookkeeping, request handlers.
# --------------------------------------------------------------------------
class App:
    def __init__(self, csv_root, public_origins, secure_cookie, idle_minutes, max_hours,
                 csv_time_zone=None, service_login=True):
        self.psycopg = _psycopg()
        self.csv_root = os.path.abspath(csv_root) if csv_root else None
        self.public_origins = set(public_origins or ())
        self.secure_cookie = secure_cookie
        self.cookie_name = "__Host-caraslab-forms" if secure_cookie else "caraslab-forms"
        self.sessions = SessionStore(idle_minutes * 60.0, max_hours * 3600.0)
        self.csv_time_zone = csv_time_zone
        self.service_login = service_login
        self._pending = {}
        self._pending_lock = threading.Lock()
        self._service_conn = None
        self._stop = threading.Event()
        self._service_warned = 0.0

    # ---- connections ----
    @staticmethod
    def _utc(conn):
        """Set CONN's session to UTC (the zone the API answers in). It is set
        here, not with a startup option, so that the zone the database gives
        the login stays its reset value: the CSV's default zone
        (csv_export.read_subject_project)."""
        try:
            conn.execute("SET TimeZone = 'UTC'")
        except Exception:
            conn.close()
            raise
        return conn

    def connect_member(self, login, password):
        params = {"user": login, "password": password, "connect_timeout": CONNECT_TIMEOUT,
                  "application_name": "caraslabdb-forms", "autocommit": True,
                  "options": "-c statement_timeout=%d" % STATEMENT_TIMEOUT_MS}
        dbname = os.environ.get("PGDATABASE")
        if dbname:
            params["dbname"] = dbname
        return self._utc(self.psycopg.connect(**params))

    def service_conn(self):
        """The PG* login used for CSV retries; None when it cannot connect."""
        if not self.service_login:
            return None
        conn = self._service_conn
        if conn is not None and not conn.closed:
            return conn
        try:
            conn = self._utc(self.psycopg.connect(connect_timeout=CONNECT_TIMEOUT,
                                                  autocommit=True,
                                                  application_name="caraslabdb-forms-csv"))
        except Exception as exc:
            if time.monotonic() - self._service_warned > 600:
                self._service_warned = time.monotonic()
                _log("CSV retries: cannot connect with the PG* login (%s); pending files "
                     "wait for the next change" % exc.__class__.__name__)
            return None
        self._service_conn = conn
        return conn

    # ---- CSV ----
    def csv_for(self, conn, subject_id, project_id):
        if not self.csv_root:
            return {"status": "disabled", "path": None, "set_aside": [], "message": ""}
        key = (subject_id, str(project_id))
        try:
            status = csv_export.export_subject(conn, self.csv_root, subject_id, project_id,
                                               self.csv_time_zone)
        except Exception:
            _log("CSV %s / %s failed:\n%s" % (subject_id, project_id, traceback.format_exc()))
            status = {"status": "pending", "path": None, "set_aside": [],
                      "message": "the CSV could not be regenerated; it is retried later"}
        with self._pending_lock:
            if status["status"] in ("pending", "conflict"):
                self._pending[key] = status
            else:
                self._pending.pop(key, None)
        if status["status"] != "written" and status["status"] != "unchanged":
            _log("CSV %s / %s: %s %s" % (subject_id, project_id, status["status"],
                                         status["message"]))
        for moved in status.get("set_aside") or ():
            _log("CSV %s / %s: set aside %s" % (subject_id, project_id, moved))
        return status

    def pending_csv(self):
        with self._pending_lock:
            return dict(self._pending)

    def retry_pending(self):
        pending = self.pending_csv()
        if not pending:
            return
        conn = self.service_conn()
        if conn is None:
            return
        for (subject_id, project_id), status in pending.items():
            if status["status"] == "conflict":
                continue
            try:
                self.csv_for(conn, subject_id, project_id)
            except Exception:
                _log("CSV retry failed:\n" + traceback.format_exc())
                try:
                    conn.close()
                except Exception:
                    pass
                return

    def background(self):
        while not self._stop.wait(CSV_RETRY_SECONDS):
            try:
                self.sessions.expire()
                self.retry_pending()
            except Exception:
                _log("background task failed:\n" + traceback.format_exc())

    def rebuild_all(self, conn):
        """Regenerate every subject's CSV; move files no subject form owns any
        more into _moved/. Returns (counts by status, list of moved paths,
        list of the files set aside on the way: renamed .edited-, or moved
        into _moved/ after a project was renamed)."""
        counts, set_aside = {}, []
        with conn.transaction():
            cur = conn.cursor()
            cur.execute("SELECT DISTINCT subject_id, project_id FROM lab.subject_form "
                        "ORDER BY 1, 2")
            keys = cur.fetchall()
        for subject_id, project_id in keys:
            st = self.csv_for(conn, subject_id, project_id)
            counts[st["status"]] = counts.get(st["status"], 0) + 1
            set_aside.extend(st.get("set_aside") or ())
        moved = csv_export.move_stale(self.csv_root, csv_export.stale_entries(conn, self.csv_root))
        return counts, moved, set_aside

    # ---- queries ----
    @staticmethod
    def rows(conn, sql, params=()):
        from psycopg.rows import dict_row
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            return cur.fetchall()

    def one(self, conn, sql, params=()):
        r = self.rows(conn, sql, params)
        return r[0] if r else None

    def variables(self, conn, names):
        out = {}
        for r in self.rows(conn, SQL_VARIABLES_NAMED, [list(names)]):
            out[r["name"]] = r
        return out

    def form_bundle(self, conn, name, version=None):
        form = self.one(conn, SQL_FORM, [name])
        if form is None:
            raise ApiError(404, "There is no form template named %s." % name)
        ver = self.one(conn, SQL_FORM_VERSION, [name, version, name])
        if ver is None:
            raise ApiError(404, "Form %s has no version %s." % (name, version))
        definition = json.loads(ver["definition"])
        names = set()
        for sec in definition.get("sections", []):
            for f in sec.get("fields", []):
                if f.get("variable"):
                    names.add(f["variable"])
        for h in definition.get("header", []):
            if h.get("variable"):
                names.add(h["variable"])
        return {"form": form, "version": ver["version"], "definition": definition,
                "versions": self.rows(conn, SQL_FORM_VERSIONS, [name]),
                "variables": self.variables(conn, names)}

    def subject_context(self, conn, subject_form_id):
        sf = self.one(conn, SQL_SUBJECT_FORM, [subject_form_id])
        if sf is None:
            raise ApiError(404, "That subject form does not exist.")
        bundle = self.form_bundle(conn, sf["form_name"], sf["form_version"])
        subject = self.one(conn, SQL_SUBJECT, [sf["subject_id"]])
        definition = bundle["definition"]
        subj_vars = [h["variable"] for h in definition.get("header", [])
                     if h.get("source") == "subject"] + ["baseline weight"]
        proj_vars = [h["variable"] for h in definition.get("header", [])
                     if h.get("source") == "project"]
        entries = self.entries(conn, subject_form_id, 1)
        return {
            "subject_form": sf,
            "form": bundle,
            "subject": subject,
            "latest_weight": self.latest_weight(conn, sf["subject_id"]),
            "members": self.rows(conn, SQL_MEMBERS, [sf["project_id"]]),
            "subject_tags": [r["display_tag"] for r in
                             self.rows(conn, SQL_SUBJECT_TAGS, [sf["subject_id"]])],
            "subject_variables": {r["variable"]: r for r in self.rows(
                conn, SQL_CURRENT_VARIABLES, ["subject", sf["subject_id"], subj_vars])},
            "project_variables": {r["variable"]: r for r in self.rows(
                conn, SQL_CURRENT_VARIABLES, ["project", str(sf["project_id"]), proj_vars])},
            "last_surgery": self.one(conn, SQL_LAST_SURGERY, [sf["subject_id"]]),
            "previous_entry": entries[0] if entries else None,
            "labels": [r["session_label"] for r in self.rows(
                conn, "SELECT session_label FROM lab.observation_active WHERE subject_form_id = %s",
                [subject_form_id])],
            "csv": self.pending_csv().get((sf["subject_id"], str(sf["project_id"]))),
            "plot": {"fields": self.plot_fields(conn, sf["form_name"]),
                     "n_projects": self.one(conn, SQL_FORM_PROJECT_COUNT,
                                            [sf["form_name"]])["n"]},
        }

    def plot_fields(self, conn, form_name):
        definitions = [json.loads(r["definition"])
                       for r in self.rows(conn, SQL_FORM_DEFINITIONS, [form_name])]
        names = {f.get("variable") for d in definitions for sec in d.get("sections", [])
                 for f in sec.get("fields", []) if f.get("variable")}
        return plot_field_list(definitions, self.variables(conn, names))

    def series(self, conn, subject_form_id, variable, compare, all_projects):
        """One field over the sessions of a subject form and, with COMPARE,
        of every subject form on the same template in its project (in every
        project with ALL_PROJECTS), with the mean per session number."""
        sf = self.one(conn, SQL_SUBJECT_FORM, [subject_form_id])
        if sf is None:
            raise ApiError(404, "That subject form does not exist.")
        field = next((f for f in self.plot_fields(conn, sf["form_name"])
                      if f["variable"] == variable), None)
        if field is None:
            raise ApiError(404, "Form %s has no field stored as %s."
                           % (sf["form_name"], variable))
        if field["kind"] is None:
            raise ApiError(422, "%s is not a number or a choice, so it cannot be plotted."
                           % field["label"])
        if compare and field["kind"] != "number":
            raise ApiError(422, "Subjects can be compared on number fields only; %s is a "
                                "choice." % field["label"])
        only = None if compare else subject_form_id
        project = None if (all_projects or not compare) else sf["project_id"]
        rows = self.rows(conn, SQL_SERIES, [variable, sf["form_name"], only, only, project,
                                            project, SERIES_LIMIT + 1])
        if len(rows) > SERIES_LIMIT:
            raise ApiError(422, "This template has more than %d entries %s, too many to "
                                "plot together." % (SERIES_LIMIT, "in all projects"
                                                    if all_projects else "in this project"))
        series, by_id = [], {}
        by_session, places, with_value = {}, 0, set()
        for r in rows:
            key = str(r["subject_form_id"])
            if key not in by_id:
                by_id[key] = {"subject_form_id": key, "subject_id": r["subject_id"],
                              "project": r["project"], "is_self": key == str(subject_form_id),
                              "points": []}
                series.append(by_id[key])
            by_id[key]["points"].append({"session_no": r["session_no"],
                                         "occurred_at": r["occurred_at"],
                                         "session_label": r["session_label"],
                                         "value": r["value"]})
            if field["kind"] != "number" or r["value"] is None:
                continue
            # the stored text of a number is a plain, finite decimal
            # (variable_value's CHECK allows no NaN and no infinity)
            number = decimal.Decimal(r["value"])
            with_value.add(key)
            by_session.setdefault(r["session_no"], []).append(number)
            places = max(places, -number.as_tuple().exponent)
        out = {"variable": field, "subject_form_id": str(subject_form_id),
               "subject_id": sf["subject_id"], "project": sf["project"],
               "compare": compare, "all_projects": bool(compare and all_projects),
               "series": series, "mean": None}
        if compare:
            places += MEAN_EXTRA_PLACES
            out["mean"] = [{"session_no": n, "n": len(by_session[n]),
                            "mean": mean_text(by_session[n], places)}
                           for n in sorted(by_session)]
            out["mean_places"] = places
            out["mean_series"] = len(with_value)
            out["mean_subjects"] = len({by_id[k]["subject_id"] for k in with_value})
        return out

    def entries(self, conn, subject_form_id, limit):
        out = []
        for r in self.rows(conn, SQL_ENTRIES, [subject_form_id, limit]):
            r["field_values"] = json.loads(r["field_values"])
            out.append(r)
        return out

    def latest_weight(self, conn, subject_id):
        """The subject's latest weight on record (SQL_LATEST_WEIGHT), or None."""
        return self.one(conn, SQL_LATEST_WEIGHT, [subject_id, subject_id])

    def baseline(self, conn, subject_id):
        """The subject's baseline weight: the variable's definition (None when
        it is not defined yet), every value it has had (newest first), the
        current one (None when there is none), the id of the latest row (what
        a change must name as the value it replaces) and, when the page cannot
        set it, why."""
        var = self.one(conn, SQL_BASELINE_DEFINITION, [BASELINE_VARIABLE])
        history = self.rows(conn, SQL_BASELINE_HISTORY, [subject_id, BASELINE_VARIABLE])
        units = var["units"] if var else BASELINE_UNITS
        current = None
        if history and history[0]["op"] == "set":
            h = history[0]
            current = {"variable": BASELINE_VARIABLE, "label": var["label"], "units": units,
                       "value_type": var["value_type"],
                       "value": h["value"], "set_at": h["set_at"], "set_by": h["set_by"],
                       "set_login": h["set_login"], "note": h["note"], "value_id": h["value_id"]}
        problem = None
        if var is not None:
            if var["value_type"] != "number":
                problem = ("The variable %s holds text, not a number, so it cannot be set "
                           "here." % BASELINE_VARIABLE)
            elif "subject" not in var["applies_to"]:
                problem = "The variable %s does not apply to subjects." % BASELINE_VARIABLE
            elif var["retired_at"] is not None:
                problem = "The variable %s is retired and takes no new values." % BASELINE_VARIABLE
        return {"subject_id": subject_id, "variable": var, "units": units, "current": current,
                "history": history,
                "latest_value_id": history[0]["value_id"] if history else None,
                "problem": problem}


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "CarasLabForms"
        sys_version = ""

        # ---- plumbing ----
        def log_message(self, fmt, *args):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

        def _headers(self, status, ctype, length, extra=()):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()

        def _send_json(self, status, obj, extra=()):
            body = json.dumps(obj, default=_json_default).encode("utf-8")
            self._headers(status, "application/json; charset=utf-8", len(body),
                          [("Cache-Control", "no-store")] + self._session_headers()
                          + list(extra))
            self.wfile.write(body)

        def _session_headers(self):
            """The browser's session as it stands now (SESSION_LOGIN_HEADER):
            the cookie's, or the one this request began or ended. Whoever the
            request names, it is the cookie's session that is stated, so that
            a page learns that another login has signed in since."""
            s = app.sessions.peek(getattr(self, "_token", None))
            if s is None:
                return []
            return [(SESSION_LOGIN_HEADER, quote(s.login, safe="")),
                    (SESSION_EXPIRES_HEADER, "%d" % int(app.sessions.expires_in(s)))]

        def _cookie(self):
            raw = self.headers.get("Cookie", "")
            for part in raw.split(";"):
                k, _, v = part.strip().partition("=")
                if k == app.cookie_name:
                    return v
            return None

        def _set_cookie(self, token, clear=False):
            attrs = ["%s=%s" % (app.cookie_name, "" if clear else token), "Path=/", "HttpOnly",
                     "SameSite=Strict"]
            if app.secure_cookie:
                attrs.append("Secure")
            if clear:
                attrs.append("Max-Age=0")
            return ("Set-Cookie", "; ".join(attrs))

        def _origin_ok(self):
            origin = self.headers.get("Origin")
            if origin is None:
                return True
            if origin in app.public_origins:
                return True
            host = self.headers.get("Host", "")
            parts = urlsplit(origin)
            return bool(host) and parts.netloc == host and parts.scheme in ("http", "https")

        def _body(self):
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                raise ApiError(400, "The request has no valid Content-Length.")
            if n < 0:
                raise ApiError(400, "The request has no valid Content-Length.")
            if n > MAX_BODY:
                raise ApiError(413, "The request is larger than 1 MiB.")
            raw = self.rfile.read(n) if n else b"{}"
            try:
                obj = json.loads(raw.decode("utf-8"), parse_float=_no_float,
                                 parse_constant=_no_float)
            except ValueError as exc:
                raise ApiError(400, "The request is not valid JSON (%s)." % exc)
            if not isinstance(obj, dict):
                raise ApiError(400, "The request must be a JSON object.")
            return obj

        def _session(self, write=False):
            s = app.sessions.get(self._cookie())
            if s is None:
                raise ApiError(401, "You are signed out. Sign in again; entries not yet saved "
                                    "are kept in this browser.", signed_out=True)
            if self.command == "POST":
                # A browser has one cookie for every tab: after a sign-in in
                # another tab it names that login's session, while this page
                # still shows (and its outbox item still belongs to) the login
                # in the header. Nothing is done under another login than the
                # one the request names. The session itself is left alone: it
                # is the other tab's.
                named = self.headers.get(LOGIN_HEADER)
                if named is None:
                    raise ApiError(401, "The request does not say which login it is made as "
                                        "(the page is out of date). Reload the page and sign "
                                        "in again; nothing was done, and entries not yet "
                                        "saved are kept in this browser.", signed_out=True)
                if unquote(named) != s.login:
                    raise ApiError(401, "This browser has signed in again since this page did "
                                        "(in another tab or window), as another login, so "
                                        "nothing was done. Sign in again here; entries not "
                                        "yet saved are kept in this browser and are sent "
                                        "while their author is signed in.", signed_out=True)
            if write and not s.can_write:
                raise ApiError(403, "Your login %s may read but not record data." % s.login)
            return s

        # ---- dispatch ----
        def do_GET(self):
            self._token = self._cookie()
            path, _, query = self.path.partition("?")
            if path in STATIC:
                return self._static(*STATIC[path])
            if path == WORKER:
                return self._worker()
            if not path.startswith("/api/"):
                return self._send_json(404, {"error": "Not found."})
            self._api("GET", path, parse_qs(query, keep_blank_values=True))

        def do_POST(self):
            self._token = self._cookie()
            path = self.path.partition("?")[0]
            if not path.startswith("/api/"):
                return self._send_json(404, {"error": "Not found."})
            if self.headers.get("X-CarasLab-Forms") != "1" or not self._origin_ok():
                return self._send_json(403, {"error": "This request did not come from the "
                                                      "forms page."})
            self._api("POST", path, None)

        def _static(self, name, ctype):
            try:
                with open(os.path.join(HERE, name), "rb") as fh:
                    body = fh.read()
            except OSError:
                return self._send_json(404, {"error": "Not found."})
            self._headers(200, ctype, len(body), [("Cache-Control", "no-cache")])
            self.wfile.write(body)

        def _worker(self):
            try:
                body = worker_script()
            except (OSError, ValueError) as exc:
                _log("cannot serve %s: %s" % (WORKER_FILE, exc))
                return self._send_json(404, {"error": "Not found."})
            # no-cache: the browser asks for it again at every check for an
            # update, so a changed page reaches the copy it keeps
            self._headers(200, "text/javascript; charset=utf-8", len(body),
                          [("Cache-Control", "no-cache")])
            self.wfile.write(body)

        def _api(self, method, path, query):
            try:
                self._api_answer(method, path, query)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                # The browser went away (a reload, a closed tab) while it was
                # being answered. What the request did is done, and a sender
                # that did not hear of it sends again (the database knows the
                # entry by its id). Not a failure of the server.
                _log("%s %s: the browser closed the connection before the answer was sent"
                     % (method, path))
                self.close_connection = True

        def _api_answer(self, method, path, query):
            route = ROUTES.get((method, path))
            if route is None:
                return self._send_json(404, {"error": "Not found."})
            psycopg = app.psycopg
            extra = []
            try:
                if method == "POST":
                    body = self._body()
                else:
                    body = {k: v[-1] for k, v in query.items()}
                result = route(self, body, extra)
                self._send_json(200, result, extra)
            except ApiError as exc:
                out = {"error": exc.message}
                out.update(exc.extra)
                self._send_json(exc.status, out, extra)
            except psycopg.OperationalError as exc:
                tok = self._cookie()
                s = app.sessions.get(tok)
                state = getattr(exc, "sqlstate", None) or ""
                if s is not None and not s.conn.closed and not state.startswith("08"):
                    # A statement or lock timeout, a deadlock, a serialization
                    # failure...: the statement failed (and its transaction
                    # was rolled back), but the connection works, so the
                    # member stays signed in and may try again.
                    _log("database error %s on a working connection: %s" % (state, exc))
                    diag = getattr(exc, "diag", None)
                    why = (diag.message_primary if diag else None) or exc.__class__.__name__
                    return self._send_json(503, {"error": "The database did not carry out the "
                                                          "request (%s); nothing was changed. "
                                                          "Try again." % why, "code": state},
                                           extra)
                _log("database connection lost:\n" + traceback.format_exc())
                if tok:
                    app.sessions.remove(tok)
                self._send_json(503, {"error": "The connection to the database was lost. Sign "
                                               "in again; entries not yet saved are kept in "
                                               "this browser.", "signed_out": True},
                                [self._set_cookie("", clear=True)])
            except psycopg.Error as exc:
                self._send_json(*db_error(exc))
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                raise                      # the browser is gone: _api says so
            except Exception:
                _log("%s %s failed:\n%s" % (method, path, traceback.format_exc()))
                self._send_json(500, {"error": "The forms server failed; its log has the cause."})

    # ---- routes ----
    def need(body, key, kind=str):
        v = body.get(key)
        if v is None or (kind is str and not isinstance(v, str)) or \
                (kind is int and (not isinstance(v, int) or isinstance(v, bool))) or \
                (kind is dict and not isinstance(v, dict)):
            raise ApiError(400, "%s is missing or of the wrong type." % key)
        return v

    def opt(body, key, kind=str):
        return None if body.get(key) is None else need(body, key, kind)

    def tag_list(body, required):
        """body["tags"] as a list of texts; None when absent and not REQUIRED."""
        tags = body.get("tags")
        if tags is None and not required:
            return None
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            raise ApiError(400, "tags must be a list of tags, each as text.")
        return tags

    def tag_check(conn, text):
        r = app.one(conn, SQL_TAG_CHECK, [text, text, text])
        r["display"] = csv_export.display_tag(r["tag"] or "")
        return r

    def as_uuid(text, what):
        try:
            return str(uuid.UUID(text))
        except (ValueError, TypeError, AttributeError):
            raise ApiError(400, "%s is not an id." % what)

    def session_limits(s):
        """How SESSION ends, as this server will end it (also in the headers
        of every answer, SESSION_EXPIRES_HEADER)."""
        return {"idle_minutes": app.sessions.idle_seconds / 60.0,
                "max_hours": app.sessions.max_seconds / 3600.0,
                "expires_in": int(app.sessions.expires_in(s))}

    def r_session(h, body, extra):
        s = app.sessions.get(h._cookie())
        if s is None:
            return {"signed_in": False}
        out = {"signed_in": True, "login": s.login, "person_id": s.person_id,
               "person_name": s.person_name, "can_write": s.can_write,
               "csv": app.csv_root is not None}
        out.update(session_limits(s))
        return out

    def r_login(h, body, extra):
        login = need(body, "login").strip()
        password = need(body, "password")
        if not login or not password:
            raise ApiError(400, "Enter your database login and password.")
        if not app.sessions.check_failures(login):
            raise ApiError(429, "Too many failed sign-ins for %s; wait half a minute." % login)
        try:
            conn = app.connect_member(login, password)
        except app.psycopg.OperationalError as exc:
            msg = str(exc)
            if "authentication failed" in msg or "does not exist" in msg \
                    or "not permitted to log in" in msg:
                app.sessions.record_failure(login, True)
                raise ApiError(401, "The login or password is not right.")
            _log("sign-in for %s could not reach the database: %s" % (login, msg))
            raise ApiError(503, "The database cannot be reached; the forms server's log has "
                                "the cause.")
        try:
            who = App.rows(conn, SQL_WHOAMI)[0]
        except Exception:
            conn.close()
            raise
        if who["is_super"]:
            conn.close()
            raise ApiError(403, "Sign in with your own lab login, not an administrator's.")
        if who["schema_version"] != SCHEMA_VERSION:
            conn.close()
            raise ApiError(503, "The database is at schema version %s; this forms server "
                                "expects %s." % (who["schema_version"], SCHEMA_VERSION))
        if not who["can_write"]:
            conn.close()
            app.sessions.record_failure(login, False)
            raise ApiError(403, "Login %s is not a lab member's login (it does not inherit "
                                "lab_rw), so it cannot record data." % login)
        app.sessions.record_failure(login, False)
        session = Session(conn, who["session_user"], who["person_id"], who["person_name"],
                          who["can_write"])
        # The session this browser's cookie named ends now, as at a sign-out:
        # the new cookie replaces it, so nothing could reach it again, and its
        # connection would otherwise stay open until its idle limit.
        old = h._cookie()
        if old:
            app.sessions.remove(old)
        token = app.sessions.add(session)
        h._token = token
        extra.append(h._set_cookie(token))
        out = {"signed_in": True, "login": who["session_user"], "person_id": who["person_id"],
               "person_name": who["person_name"], "can_write": who["can_write"],
               "csv": app.csv_root is not None}
        out.update(session_limits(session))
        if who["person_id"] is None:
            out["warning"] = ("Your login is not mapped to a person in lab.person, so entries "
                              "name no person; ask the database administrator to set your "
                              "db_login.")
        return out

    def r_logout(h, body, extra):
        tok = h._cookie()
        if tok:
            app.sessions.remove(tok)
        h._token = None
        extra.append(h._set_cookie("", clear=True))
        return {"signed_in": False}

    def with_conn(fn):
        def wrapped(h, body, extra, write=False):
            s = h._session(write)
            with s.lock:
                try:
                    if s.ended:
                        # signed out, or in again, since this request found it
                        raise ApiError(401, "You are signed out. Sign in again; entries not "
                                            "yet saved are kept in this browser.",
                                       signed_out=True)
                    if s.conn.closed:
                        raise app.psycopg.OperationalError("connection closed")
                    return fn(h, s, body, extra)
                finally:
                    if s.ended:
                        s.close_conn()      # Session.close found the request running
        return wrapped

    def writes(fn):
        inner = with_conn(fn)

        def wrapped(h, body, extra):
            return inner(h, body, extra, write=True)
        return wrapped

    @with_conn
    def r_forms(h, s, body, extra):
        return {"forms": app.rows(s.conn, SQL_FORMS)}

    @with_conn
    def r_form(h, s, body, extra):
        version = body.get("version")
        if version not in (None, ""):
            try:
                version = int(version)
            except ValueError:
                raise ApiError(400, "version is not a number.")
        else:
            version = None
        return app.form_bundle(s.conn, need(body, "name"), version)

    @with_conn
    def r_variables(h, s, body, extra):
        q = (body.get("q") or "").strip()
        return {"variables": app.rows(s.conn, SQL_VARIABLE_SEARCH, [q, q, q, LIST_LIMIT])}

    @with_conn
    def r_tags(h, s, body, extra):
        return {"tags": app.rows(s.conn, SQL_TAGS, [TAG_LIMIT]),
                "namespaces": app.rows(s.conn, SQL_TAG_NAMESPACES)}

    @with_conn
    def r_tag_check(h, s, body, extra):
        return tag_check(s.conn, need(body, "tag"))

    @writes
    def r_tag_register(h, s, body, extra):
        text = need(body, "tag")
        with s.conn.transaction():
            checked = tag_check(s.conn, text)
            if checked["problem"]:
                raise ApiError(422, checked["problem"])
            if not checked["is_registered"]:
                app.one(s.conn, "SELECT lab.fn_register_tag(%s, %s, lab.fn_current_person()) AS t",
                        [text, (opt(body, "description") or "").strip() or None])
        return {"tag": checked["tag"], "display": checked["display"],
                "is_new": not checked["is_registered"]}

    @with_conn
    def r_subjects(h, s, body, extra):
        q = (body.get("q") or "").strip()
        return {"subjects": app.rows(s.conn, SQL_SUBJECT_SEARCH, [q, q, LIST_LIMIT])}

    @with_conn
    def r_projects(h, s, body, extra):
        return {"projects": app.rows(s.conn, SQL_PROJECTS)}

    @with_conn
    def r_subject(h, s, body, extra):
        sid = need(body, "subject")
        subject = app.one(s.conn, SQL_SUBJECT, [sid])
        if subject is None:
            raise ApiError(404, "There is no subject %s." % sid)
        return {"subject": subject, "subject_forms": app.rows(s.conn, SQL_SUBJECT_FORMS, [sid]),
                "baseline": app.baseline(s.conn, sid),
                "latest_weight": app.latest_weight(s.conn, sid)}

    @with_conn
    def r_baseline(h, s, body, extra):
        sid = need(body, "subject")
        if app.one(s.conn, "SELECT 1 AS x FROM lab.subject WHERE subject_id = %s", [sid]) is None:
            raise ApiError(404, "There is no subject %s." % sid)
        return app.baseline(s.conn, sid)

    @with_conn
    def r_context(h, s, body, extra):
        return app.subject_context(s.conn, as_uuid(need(body, "subject_form"), "subject_form"))

    @with_conn
    def r_entries(h, s, body, extra):
        sfid = as_uuid(need(body, "subject_form"), "subject_form")
        # One more than are listed, to know whether there are more.
        entries = app.entries(s.conn, sfid, ENTRY_LIMIT + 1)
        return {"entries": entries[:ENTRY_LIMIT], "more": len(entries) > ENTRY_LIMIT,
                "limit": ENTRY_LIMIT}

    @with_conn
    def r_series(h, s, body, extra):
        compare = body.get("compare") or "none"
        if compare not in ("none", "project", "all"):
            raise ApiError(400, "compare must be none, project or all.")
        return app.series(s.conn, as_uuid(need(body, "subject_form"), "subject_form"),
                          need(body, "variable"), compare != "none", compare == "all")

    @with_conn
    def r_note_history(h, s, body, extra):
        eid = as_uuid(need(body, "event_id"), "event_id")
        chain = [r["v"] for r in app.rows(
            s.conn, "SELECT v::text AS v FROM lab.fn_event_versions(%s) v", [eid])]
        return {"history": app.rows(s.conn, SQL_NOTE_HISTORY, [chain])}

    @with_conn
    def r_form_validate(h, s, body, extra):
        definition = need(body, "definition", dict)
        problems = app.rows(s.conn, "SELECT ord, path, problem FROM "
                                    "lab.fn_form_definition_problems(%s::jsonb, false)",
                            [json.dumps(definition)])
        return {"problems": problems}

    @writes
    def r_form_publish(h, s, body, extra):
        definition = need(body, "definition", dict)
        with s.conn.transaction():
            r = app.one(s.conn, "SELECT version_number, is_new FROM lab.fn_publish_form("
                                "%s, %s::jsonb, p_label => %s, p_description => %s, "
                                "p_note => %s)",
                        [need(body, "name"), json.dumps(definition), opt(body, "label"),
                         opt(body, "description"), opt(body, "note")])
            name = app.one(s.conn, "SELECT lab.fn_canonical_variable(%s) AS n",
                           [body["name"]])["n"]
        return {"name": name, "version": r["version_number"], "is_new": r["is_new"]}

    @writes
    def r_form_retire(h, s, body, extra):
        retired = body.get("retired")
        if not isinstance(retired, bool):
            raise ApiError(400, "retired must be true or false.")
        with s.conn.transaction():
            n = s.conn.execute("UPDATE lab.form SET retired_at = CASE WHEN %s THEN now() END "
                               "WHERE name = %s", [retired, need(body, "name")]).rowcount
        if n != 1:
            raise ApiError(404, "There is no form template named %s." % body["name"])
        return {"name": body["name"], "retired": retired}

    @writes
    def r_subject_form_add(h, s, body, extra):
        project = opt(body, "project_id")
        with s.conn.transaction():
            r = app.one(s.conn, "SELECT lab.fn_add_subject_form(%s, %s, %s::uuid) AS id",
                        [need(body, "subject_id"), need(body, "form_name"),
                         as_uuid(project, "project_id") if project else None])
        return {"subject_form_id": r["id"]}

    @writes
    def r_subject_form_update(h, s, body, extra):
        sfid = as_uuid(need(body, "subject_form_id"), "subject_form_id")
        sets, params = [], []
        if body.get("form_version") is not None:
            sets.append("form_version = %s")
            params.append(need(body, "form_version", int))
        if isinstance(body.get("retired"), bool):
            sets.append("retired_at = CASE WHEN %s THEN now() END")
            params.append(body["retired"])
        if not sets:
            raise ApiError(400, "Nothing to change.")
        with s.conn.transaction():
            n = s.conn.execute("UPDATE lab.subject_form SET " + ", ".join(sets)
                               + " WHERE subject_form_id = %s", params + [sfid]).rowcount
        if n != 1:
            raise ApiError(404, "That subject form does not exist.")
        return {"subject_form_id": sfid}

    @with_conn
    def r_entry_check(h, s, body, extra):
        values = need(body, "values", dict)
        problems = app.rows(s.conn, "SELECT field, problem FROM lab.fn_observation_problems("
                                    "%s, %s, %s::jsonb)",
                            [need(body, "form_name"), need(body, "form_version", int),
                             json.dumps(values)])
        return {"problems": problems}

    @writes
    def r_entry_submit(h, s, body, extra):
        eid = as_uuid(need(body, "event_id"), "event_id")
        sfid = as_uuid(need(body, "subject_form_id"), "subject_form_id")
        values = need(body, "values", dict)
        occurred_at = need(body, "occurred_at")
        if not ZONED.fullmatch(occurred_at):
            raise ApiError(400, "occurred_at must be a date and time with its UTC offset "
                                "(YYYY-MM-DDThh:mm and Z or +hh:mm), so that it is not read "
                                "in another time zone.")
        supersedes = opt(body, "supersedes")
        tags = tag_list(body, False)
        # The version of the template the page showed (optional): a new entry
        # is stored on the version its subject form uses when it arrives, and
        # an entry kept in the outbox (offline, or imported from a file) may
        # arrive after the subject form has moved to another one. It is then
        # refused rather than stored on a version nobody filled in.
        form_version = opt(body, "form_version", int)
        attributes = {"client": "caraslabdb-forms"}
        entered_at = opt(body, "entered_at")
        if entered_at:
            attributes["entered_at"] = entered_at
        with s.conn.transaction():
            # An entry the database has already (a resend after a lost reply)
            # is answered by lab.fn_record_observation as it always is.
            if form_version is not None and not supersedes and app.one(
                    s.conn, "SELECT 1 AS x FROM lab.event WHERE event_id = %s", [eid]) is None:
                # FOR SHARE: a change of the subject form's version waits
                # until this entry is stored on the version checked here.
                now = app.one(s.conn, "SELECT form_version FROM lab.subject_form "
                                      "WHERE subject_form_id = %s FOR SHARE", [sfid])
                if now is not None and now["form_version"] != form_version:
                    raise ApiError(409, "This entry was made on version %d of the form, and the "
                                        "subject's form now uses version %d, so it was not "
                                        "saved. Enter it again on version %d."
                                   % (form_version, now["form_version"], now["form_version"]),
                                   code="form_version_changed",
                                   form_version=now["form_version"])
            outcome = app.one(s.conn, """
                SELECT lab.fn_record_observation(
                    %s::uuid, %s::uuid, %s::timestamptz, %s, %s::jsonb, %s,
                    p_supersedes => %s::uuid, p_attributes => %s::jsonb,
                    p_tags => %s::text[]) AS outcome""",
                [eid, sfid, occurred_at, need(body, "session_label"),
                 json.dumps(values), opt(body, "note"),
                 as_uuid(supersedes, "supersedes") if supersedes else None,
                 json.dumps(attributes), tags])["outcome"]
            key = app.one(s.conn, SQL_ENTRY_KEY, [eid])
        csv_status = app.csv_for(s.conn, key["subject_id"], key["project_id"])
        return {"event_id": eid, "outcome": outcome, "csv": csv_status}

    @writes
    def r_entry_note(h, s, body, extra):
        """Change an entry's note (forms.md §2), through lab.fn_set_entry_note.
        expect_value_id is the note the page showed: note_value_id of
        api/entries, null when the entry had none, but always present. When
        the newest row of the entry's note is another one, someone changed
        the note since, and nothing is written: 409, with the note as it now
        is (note_now), for the person to decide. Two cases are not a
        conflict: the note is already the text sent (the same change sent
        again, or the same text written by someone else: "unchanged"), and an
        entry that has been corrected or withdrawn since, which the
        function refuses with its own reason."""
        eid = as_uuid(need(body, "event_id"), "event_id")
        note = body.get("note")
        if note is not None and not isinstance(note, str):
            raise ApiError(400, "note must be text.")
        if "expect_value_id" not in body:
            raise ApiError(400, "expect_value_id is missing: send the note_value_id the page "
                                "showed for the entry, or null when it showed none.")
        expect = body["expect_value_id"]
        if expect is not None and (not isinstance(expect, int) or isinstance(expect, bool)):
            raise ApiError(400, "expect_value_id must be a value id or null.")
        # As the function reads it: a note of spaces only clears.
        wanted = note if note is not None and note.strip(" ") else None
        with s.conn.transaction():
            s.conn.execute(SQL_ENTRY_LOCK, [eid])
            s.conn.execute(SQL_VARIABLE_LOCK, ["event", eid, ENTRY_NOTE_VARIABLE])
            latest = app.one(s.conn, SQL_ENTRY_NOTE_LATEST, [eid]) or {
                "value_id": None, "note": None, "set_at": None, "set_login": None,
                "set_by": None}
            if latest["value_id"] != expect and latest["note"] != wanted \
                    and app.one(s.conn, SQL_ENTRY_TAKES_NOTE, [eid, eid, eid])["takes"]:
                raise ApiError(409, "The note of this entry has changed since this page read "
                                    "it, so yours was not saved. Look at the note as it is now "
                                    "before replacing it.", note_now=latest)
            outcome = app.one(s.conn, "SELECT lab.fn_set_entry_note(%s::uuid, %s) AS o",
                              [eid, note])["o"]
            key = app.one(s.conn, SQL_ENTRY_KEY, [eid])
            after = app.one(s.conn, SQL_ENTRY_NOTE_LATEST, [eid])
        csv_status = app.csv_for(s.conn, key["subject_id"], key["project_id"]) \
            if outcome != "unchanged" else {"status": "unchanged"}
        return {"event_id": eid, "outcome": outcome, "csv": csv_status,
                "note_value_id": after["value_id"] if after else None}

    @writes
    def r_entry_tags(h, s, body, extra):
        eid = as_uuid(need(body, "event_id"), "event_id")
        tags = tag_list(body, True)
        with s.conn.transaction():
            key = app.one(s.conn, SQL_ENTRY_KEY, [eid])
            if key is None:
                raise ApiError(404, "That entry does not exist.")
            outcome = app.one(s.conn, "SELECT lab.fn_set_entry_tags(%s::uuid, %s::text[]) AS o",
                              [eid, tags])["o"]
        csv_status = app.csv_for(s.conn, key["subject_id"], key["project_id"]) \
            if outcome != "unchanged" else {"status": "unchanged"}
        return {"event_id": eid, "outcome": outcome, "csv": csv_status}

    @writes
    def r_entry_withdraw(h, s, body, extra):
        eid = as_uuid(need(body, "event_id"), "event_id")
        reason = need(body, "reason").strip()
        if not reason:
            raise ApiError(400, "Say why the entry is withdrawn.")
        with s.conn.transaction():
            key = app.one(s.conn, SQL_ENTRY_KEY, [eid])
            if key is None:
                raise ApiError(404, "That entry does not exist.")
            rid = app.one(s.conn, "SELECT lab.fn_retract('event', %s::uuid, %s) AS id",
                          [eid, reason])["id"]
        csv_status = app.csv_for(s.conn, key["subject_id"], key["project_id"])
        return {"event_id": eid, "retraction_id": rid, "csv": csv_status}

    @writes
    def r_baseline_set(h, s, body, extra):
        """Set the subject's baseline weight (forms.md §2.3), through
        lab.fn_set_variable. The value is the text typed, held to the forms'
        number rule (lab.fn_form_number_ok) and stored as that number; it must
        be more than 0. expect_value_id is the latest row the page showed (null
        for none): when the log has another one, someone set or cleared the
        baseline since, or this request was sent before, and nothing is
        written (409, with the baseline as it now is)."""
        sid = need(body, "subject_id")
        value = need(body, "value")
        if "expect_value_id" not in body:
            raise ApiError(400, "expect_value_id is missing: send the id of the latest value "
                                "the page showed, or null when it showed none.")
        expect = body["expect_value_id"]
        if expect is not None and (not isinstance(expect, int) or isinstance(expect, bool)):
            raise ApiError(400, "expect_value_id must be a value id or null.")
        note = body.get("note")
        if note is not None and not isinstance(note, str):
            raise ApiError(400, "note must be text.")
        note = note if note and note.strip() else None
        if not app.one(s.conn, "SELECT lab.fn_form_number_ok(%s) AS ok", [value])["ok"]:
            raise ApiError(422, '"%s" is not a plain decimal number: write it like 70 or 70.5 '
                                '(no exponent, leading zeros, "+", spaces or thousands '
                                'separators).' % value)
        # The text is a plain decimal now, so Decimal reads it exactly.
        if decimal.Decimal(value) <= 0:
            raise ApiError(422, "A baseline weight must be more than 0.")
        with s.conn.transaction():
            if app.one(s.conn, "SELECT 1 AS x FROM lab.subject WHERE subject_id = %s",
                       [sid]) is None:
                raise ApiError(404, "There is no subject %s." % sid)
            s.conn.execute(SQL_VARIABLE_LOCK, ["subject", sid, BASELINE_VARIABLE])
            b = app.baseline(s.conn, sid)
            if b["problem"]:
                raise ApiError(422, b["problem"])
            if b["latest_value_id"] != expect:
                raise ApiError(409, "The baseline weight of %s has changed since this page "
                                    "read it, so nothing was set. Look at it again before "
                                    "setting it." % sid, baseline=b)
            first = b["variable"] is None
            vid = app.one(s.conn, "SELECT lab.fn_set_variable('subject', %s, %s, "
                                  "p_number => %s::numeric, p_units => %s, p_note => %s) AS id",
                          [sid, BASELINE_VARIABLE, value, BASELINE_UNITS if first else None,
                           note])["id"]
            b = app.baseline(s.conn, sid)
        return {"outcome": "set", "value_id": vid, "baseline": b}

    # ---- the colony (forms.md §2.4) ----
    def colony_value(body, col, kind):
        """A column's new value from body["values"]: text as typed, or None
        for "not recorded" (a blank text too). Dates are YYYY-MM-DD, whole
        numbers plain digits, a person an id: anything else is refused, never
        rewritten."""
        v = body.get(col)
        if v is None:
            return None
        if not isinstance(v, str):
            raise ApiError(400, "%s must be text or null." % col)
        if not v.strip():
            return None
        if kind == "date" and not COLONY_DATE_RE.match(v):
            raise ApiError(422, '%s: "%s" is not a date written YYYY-MM-DD.' % (col, v))
        if kind == "int" and not COLONY_WHOLE_RE.match(v):
            raise ApiError(422, '%s: "%s" is not a whole number written in plain digits.'
                           % (col, v))
        if kind == "uuid":
            return as_uuid(v, col)
        return v

    @with_conn
    def r_colony(h, s, body, extra):
        c = s.conn
        return {"pairs": app.rows(c, SQL_COLONY_PAIRS), "litters": app.rows(c, SQL_COLONY_LITTERS),
                "protocols": app.rows(c, SQL_COLONY_PROTOCOLS),
                "limits": app.rows(c, SQL_COLONY_LIMITS), "usage": app.rows(c, SQL_COLONY_USAGE),
                "assignments": app.rows(c, SQL_COLONY_ASSIGNMENTS),
                "species": app.rows(c, SQL_COLONY_SPECIES),
                "people": app.rows(c, SQL_COLONY_PEOPLE),
                "projects": app.rows(c, SQL_COLONY_PROJECTS),
                "pup_id_highest": app.one(c, SQL_PUP_ID_HIGHEST)["highest"]}

    def colony_pups(s, litter_id, spec):
        """Register the pups of a litter (lab.fn_add_litter_pups): a subject
        and a birth event each, all or none. SPEC is {project_id,
        species_code, pups: [{subject_id, sex, birth_weight_g}]}, all text; a
        blank sex or weight is not given. The ids are assigned: they must be
        the next ones after the highest SUBJ-ID-0123 in the database, as the
        page listed them. When another subject took one meanwhile nothing is
        written (409, with pup_id_highest as it now is); when they are pups of
        this litter already (the request was sent before, its answer lost)
        the 409 says so and gives no number to go on from. What else a pup
        may be is the database's to say."""
        project = as_uuid(need(spec, "project_id"), "project_id")
        species = colony_value(spec, "species_code", "text")
        pups = spec.get("pups")
        if not isinstance(pups, list) or not pups:
            raise ApiError(400, "pups must be a list of at least one pup.")
        out = []
        for pup in pups:
            if not isinstance(pup, dict) or set(pup) - {"subject_id", "sex", "birth_weight_g"}:
                raise ApiError(400, "A pup has a subject_id, a sex and a birth_weight_g.")
            given = {k: colony_value(pup, k, "text") for k in pup}
            out.append({k: v for k, v in given.items() if v is not None})
        ids = [p.get("subject_id") for p in out]
        highest = app.one(s.conn, SQL_PUP_ID_HIGHEST)["highest"]
        if highest + len(out) > PUP_ID_LAST:
            raise ApiError(422, "Only %d subject id(s) of the form SUBJ-ID-0123 are left after "
                                "the highest in use." % (PUP_ID_LAST - highest))
        if ids != [PUP_ID % (highest + k) for k in range(1, len(out) + 1)]:
            there = [r["subject_id"] for r in app.rows(
                s.conn, SQL_LITTER_PUPS_NAMED, [litter_id, [i for i in ids if i]])]
            if there:
                raise ApiError(409, "Registered as pups of litter %s already: %s. Nothing was "
                                    "written now. Close this and look at the litter before "
                                    "adding more." % (litter_id, ", ".join(there)))
            raise ApiError(409, "The next subject id is now %s: other subjects were registered "
                                "since this page read them, so nothing was written. Look at the "
                                "pups, then save again." % (PUP_ID % (highest + 1)),
                           pup_id_highest=highest)
        return app.rows(s.conn, "SELECT subject_id, event_id::text AS event_id FROM "
                                "lab.fn_add_litter_pups(%s, %s::jsonb, %s::uuid, %s, %s::uuid)",
                        [litter_id, json.dumps(out), project, species, s.person_id])

    @writes
    def r_colony_pups(h, s, body, extra):
        """Register pups of a litter that is recorded already."""
        return {"pups": colony_pups(s, need(body, "litter_id"), body)}

    @writes
    def r_colony_save(h, s, body, extra):
        """Add a pair, a litter or a protocol, or change one. A change names
        the row as the page read it (expect: every editable column as text,
        null for none); when the row is not so any more, nothing is written
        (409, with the row as it now is). Only the columns that differ from
        the row are written, so an unchanged form writes nothing. A litter
        added may come with its pups (pups: as colony_pups takes them), in
        the one transaction."""
        kind = need(body, "kind")
        if kind not in COLONY_KINDS:
            raise ApiError(400, "kind must be one of %s." % ", ".join(sorted(COLONY_KINDS)))
        table, key, cols = COLONY_KINDS[kind]
        mode = need(body, "mode")
        pups = opt(body, "pups", dict)
        if pups is not None and (kind, mode) != ("litter", "add"):
            raise ApiError(400, "pups may only come with a litter being added.")
        ident = need(body, "key")
        values = need(body, "values", dict)
        unknown = sorted(set(values) - {c for c, _ in cols})
        if unknown:
            raise ApiError(400, "values names columns a %s does not have: %s"
                           % (kind, ", ".join(unknown)))
        new = {c: colony_value(values, c, k) for c, k in cols if c in values}
        if mode == "add":
            if not ident.strip():
                raise ApiError(422, "Give the %s's %s." % (kind, key))
            names = [key] + list(new) + ["created_by"]
            casts = ["%s"] + [COLONY_CASTS[dict(cols)[c]] for c in new] + ["%s::uuid"]
            with s.conn.transaction():
                if app.one(s.conn, colony_select(kind), [ident]) is not None:
                    raise ApiError(409, "There is a %s %s already." % (kind, ident))
                s.conn.execute("INSERT INTO %s (%s) VALUES (%s)" % (
                    table, ", ".join(names), ", ".join(casts)),
                    [ident] + list(new.values()) + [s.person_id])
                row = app.one(s.conn, colony_select(kind), [ident])
                added = None if pups is None else colony_pups(s, ident, pups)
            return {"outcome": "added", "row": row, "pups": added or []}
        if mode != "update":
            raise ApiError(400, "mode must be add or update.")
        expect = need(body, "expect", dict)
        with s.conn.transaction():
            row = app.one(s.conn, colony_select(kind, lock=True), [ident])
            if row is None:
                raise ApiError(404, "There is no %s %s." % (kind, ident))
            if any(expect.get(c) != row[c] for c, _ in cols):
                raise ApiError(409, "The %s %s has changed since this page read it, so nothing "
                                    "was written. Look at it again." % (kind, ident), row=row)
            changed = {c: v for c, v in new.items() if v != row[c]}
            if not changed:
                return {"outcome": "unchanged", "row": row}
            s.conn.execute("UPDATE %s SET %s WHERE %s = %%s" % (
                table, ", ".join("%s = %s" % (c, COLONY_CASTS[dict(cols)[c]]) for c in changed),
                key), list(changed.values()) + [ident])
            row = app.one(s.conn, colony_select(kind), [ident])
        return {"outcome": "updated", "row": row, "changed": sorted(changed)}

    @writes
    def r_colony_limit(h, s, body, extra):
        """Set the approved number of a species on a protocol. expect is the
        row as the page read it ({approved_n, note} as text) or null for
        none; when it is not so any more, nothing is written (409)."""
        code = need(body, "protocol_code")
        species = need(body, "species_code")
        n = colony_value(body, "approved_n", "int")
        if n is None:
            raise ApiError(422, "Give the approved number.")
        note = colony_value(body, "note", "text")
        if "expect" not in body:
            raise ApiError(400, "expect is missing: send the number as the page showed it, or "
                                "null when it showed none.")
        expect = body["expect"]
        if expect is not None and not isinstance(expect, dict):
            raise ApiError(400, "expect must be the row as the page read it, or null.")
        with s.conn.transaction():
            row = app.one(s.conn, SQL_COLONY_LIMIT_ROW, [code, species])
            seen = None if expect is None else {"approved_n": expect.get("approved_n"),
                                                "note": expect.get("note")}
            if seen != row:
                raise ApiError(409, "The approved number of %s on %s has changed since this "
                                    "page read it, so nothing was written." % (species, code),
                               row=row)
            if row is None:
                s.conn.execute("INSERT INTO lab.protocol_species_limit (protocol_code, "
                               "species_code, approved_n, note, created_by) "
                               "VALUES (%s, %s, %s::integer, %s, %s::uuid)",
                               [code, species, n, note, s.person_id])
                return {"outcome": "added"}
            if (row["approved_n"], row["note"]) == (n, note):
                return {"outcome": "unchanged"}
            s.conn.execute("UPDATE lab.protocol_species_limit SET approved_n = %s::integer, "
                           "note = %s WHERE protocol_code = %s AND species_code = %s",
                           [n, note, code, species])
        return {"outcome": "updated"}

    @writes
    def r_colony_assign(h, s, body, extra):
        """Put a subject on a protocol (lab.fn_assign_protocol). assigned_on
        null is "not recorded"; the database refuses the protocol the subject
        is on now and a date earlier than the current one's."""
        sid = need(body, "subject_id")
        code = need(body, "protocol_code")
        on = colony_value(body, "assigned_on", "date")
        note = colony_value(body, "note", "text")
        aid = app.one(s.conn, "SELECT lab.fn_assign_protocol(%s, %s, %s::date, %s, NULL, "
                              "%s::uuid) AS id", [sid, code, on, note, s.person_id])["id"]
        return {"assignment_id": aid}

    @writes
    def r_colony_withdraw(h, s, body, extra):
        """Withdraw an assignment entered in error, with the reason."""
        aid = colony_value(body, "assignment_id", "int")
        if aid is None:
            raise ApiError(400, "assignment_id is missing.")
        reason = need(body, "reason")
        if not reason.strip():
            raise ApiError(400, "Say why the assignment is withdrawn.")
        wid = app.one(s.conn, "SELECT lab.fn_withdraw_protocol_assignment(%s::bigint, %s, "
                              "%s::uuid) AS id", [aid, reason, s.person_id])["id"]
        return {"withdrawal_id": wid}

    ROUTES = {
        ("GET", "/api/session"): r_session,
        ("POST", "/api/login"): r_login,
        ("POST", "/api/logout"): r_logout,
        ("GET", "/api/forms"): r_forms,
        ("GET", "/api/form"): r_form,
        ("GET", "/api/variables"): r_variables,
        ("GET", "/api/tags"): r_tags,
        ("GET", "/api/tag/check"): r_tag_check,
        ("POST", "/api/tag/register"): r_tag_register,
        ("GET", "/api/subjects"): r_subjects,
        ("GET", "/api/projects"): r_projects,
        ("GET", "/api/subject"): r_subject,
        ("GET", "/api/context"): r_context,
        ("GET", "/api/entries"): r_entries,
        ("GET", "/api/series"): r_series,
        ("GET", "/api/note-history"): r_note_history,
        ("GET", "/api/baseline"): r_baseline,
        ("POST", "/api/form/validate"): r_form_validate,
        ("POST", "/api/form/publish"): r_form_publish,
        ("POST", "/api/form/retire"): r_form_retire,
        ("POST", "/api/subject-form/add"): r_subject_form_add,
        ("POST", "/api/subject-form/update"): r_subject_form_update,
        ("POST", "/api/entry/check"): r_entry_check,
        ("POST", "/api/entry/submit"): r_entry_submit,
        ("POST", "/api/entry/note"): r_entry_note,
        ("POST", "/api/entry/tags"): r_entry_tags,
        ("POST", "/api/entry/withdraw"): r_entry_withdraw,
        ("POST", "/api/baseline"): r_baseline_set,
        ("GET", "/api/colony"): r_colony,
        ("POST", "/api/colony/save"): r_colony_save,
        ("POST", "/api/colony/pups"): r_colony_pups,
        ("POST", "/api/colony/limit"): r_colony_limit,
        ("POST", "/api/colony/assign"): r_colony_assign,
        ("POST", "/api/colony/withdraw"): r_colony_withdraw,
    }
    return Handler


def db_error(exc):
    """(status, body) for a database error raised by a request."""
    diag = getattr(exc, "diag", None)
    state = getattr(exc, "sqlstate", None) or ""
    message = (diag.message_primary if diag else None) or str(exc)
    hint = diag.message_hint if diag else None
    if state == "CLB02":
        problems = []
        try:
            problems = json.loads(diag.message_detail or "[]")
        except ValueError:
            pass
        return 422, {"error": message, "problems": problems, "code": state}
    if state in ("CLB01", "CLB03"):
        return 409, {"error": message, "hint": hint, "code": state}
    if state == "42501":
        return 403, {"error": "Your login may not do that (%s)." % message, "code": state}
    if state[:2] in READABLE_SQLSTATE_CLASSES:
        return 422, {"error": message, "hint": hint, "code": state}
    _log("database error %s: %s" % (state, exc))
    return 500, {"error": "The database refused the request; the forms server's log has the "
                          "cause.", "code": state}


def worker_manifest():
    """What the service worker keeps: {"version", "files": {address: SHA-256}},
    from the files as this server serves them now. The version changes with
    any of them and with the worker's own script."""
    files = {}
    for address, name in WORKER_KEEPS:
        with open(os.path.join(HERE, name), "rb") as fh:
            files[address] = hashlib.sha256(fh.read()).hexdigest()
    with open(os.path.join(HERE, WORKER_FILE), "rb") as fh:
        template = fh.read()
    version = hashlib.sha256(json.dumps(files, sort_keys=True).encode("ascii")
                             + hashlib.sha256(template).digest()).hexdigest()[:20]
    return {"version": version, "files": files}, template


def worker_script():
    """forms-sw.js as it is served: its manifest written in (WORKER_MANIFEST_SLOT)."""
    manifest, template = worker_manifest()
    if template.count(WORKER_MANIFEST_SLOT) != 1:
        raise ValueError("%s does not have its manifest slot exactly once" % WORKER_FILE)
    return template.replace(WORKER_MANIFEST_SLOT,
                            json.dumps(manifest, sort_keys=True).encode("ascii"))


def make_server(app, host, port):
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    httpd.daemon_threads = True
    return httpd


# --------------------------------------------------------------------------
# --rebuild-csv, the nightly task, and its status file (tools/task_status.py).
# --------------------------------------------------------------------------
REBUILD_TASK = "forms_csv_rebuild"


def rebuild_summary(counts, moved, set_aside):
    """One line for the status file: what the rebuild did to the files."""
    edited = sum(1 for p in set_aside if ".edited-" in p)
    renamed = len(set_aside) - edited + len(moved)
    n = sum(counts.values())
    parts = ["%d written" % counts.get("written", 0),
             "%d unchanged" % counts.get("unchanged", 0),
             "%d renamed aside (edited by hand)" % edited,
             "%d locked or not written (written at the next change or rebuild)"
             % counts.get("pending", 0)]
    if counts.get("conflict"):
        parts.append("%d in conflict with another subject's file" % counts["conflict"])
    if renamed:
        parts.append("%d moved into %s" % (renamed, csv_export.MOVED_DIR))
    return "%d subject CSV file%s: %s" % (n, "" if n == 1 else "s", ", ".join(parts))


def rebuild_csv(ap, args):
    """Regenerate every subject's CSV as the PG* login. Returns (exit code,
    summary): 0 when every file is written or up to date, 1 otherwise."""
    if not args.csv_root or args.no_csv:
        ap.error("--rebuild-csv needs --csv-root")
    app = App(args.csv_root, args.public_origin, not args.insecure_cookie, args.idle_minutes,
              args.max_hours, args.csv_time_zone)
    os.makedirs(app.csv_root, exist_ok=True)
    conn = app.service_conn()
    if conn is None:
        sys.stderr.write("forms server: cannot connect with the PG* login\n")
        return 1, "cannot connect to the database with the PG* login; no file was written"
    try:
        counts, moved, set_aside = app.rebuild_all(conn)
    finally:
        conn.close()
    print("rebuild-csv: %s" % ", ".join("%d %s" % (n, k) for k, n in sorted(counts.items()))
          if counts else "rebuild-csv: no subject forms")
    for m in moved:
        print("  moved %s (no subject form owns it any more)" % m)
    return (0 if set(counts) <= {"written", "unchanged"} else 1,
            rebuild_summary(counts, moved, set_aside))


def rebuild_main(ap, args):
    """--rebuild-csv with its status file: written when it finishes, whatever
    the outcome, an unexpected exception included (with the exit code this
    then exits with). A status file that cannot be written is a warning on
    stderr and changes no exit code."""
    started = task_status.utc_now()
    code, summary = 1, "stopped before it finished"
    try:
        code, summary = rebuild_csv(ap, args)
    except SystemExit as exc:      # a usage error (ap.error has printed it), no psycopg
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        if isinstance(exc.code, str):
            sys.stderr.write(exc.code + "\n")
            summary = "not run: %s" % exc.code
        else:
            summary = "not run: the command line was refused (exit %d)" % code
    except KeyboardInterrupt:
        code, summary = 130, "interrupted"
    except Exception as exc:
        traceback.print_exc()
        code, summary = 1, "failed: %s: %s" % (exc.__class__.__name__, exc)
    finally:
        if args.status_dir:
            task_status.write_status(args.status_dir, REBUILD_TASK, started, code, summary,
                                     args.status_stale_hours)
    return code


def _whole_hours(text):
    try:
        n = int(text)
    except ValueError:
        n = 0
    if n <= 0 or str(n) != text.strip():
        raise argparse.ArgumentTypeError("must be a whole number of hours, more than 0")
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description="Caras Lab forms server (design_docs/forms.md).")
    ap.add_argument("--version", action="version", version="caraslabdb forms " + code_version(),
                    help="print the code version of this checkout and exit")
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8779, help="HTTP port (default 8779)")
    ap.add_argument("--db", help="database name (sets PGDATABASE)")
    ap.add_argument("--csv-root", help="folder the per-subject CSV files are written under")
    ap.add_argument("--no-csv", action="store_true", help="write no CSV files")
    ap.add_argument("--csv-time-zone",
                    help="IANA time zone of the times in the CSV files (default: the zone "
                         "the database gives the login that writes the file when it "
                         "connects -- its ALTER DATABASE or ALTER ROLE setting, else the "
                         "server's timezone setting)")
    ap.add_argument("--public-origin", action="append", default=[],
                    help="origin the page is opened from through the proxy, e.g. "
                         "https://labserver.example.edu (repeatable)")
    ap.add_argument("--insecure-cookie", action="store_true",
                    help="session cookie without Secure, for testing on http://localhost only")
    ap.add_argument("--idle-minutes", type=float, default=30.0,
                    help="sign a browser out after this long without a request (default 30)")
    ap.add_argument("--max-hours", type=float, default=12.0,
                    help="sign a browser out this long after sign-in (default 12)")
    ap.add_argument("--rebuild-csv", action="store_true",
                    help="regenerate every subject's CSV as the PG* login, then exit")
    ap.add_argument("--status-dir",
                    help="with --rebuild-csv: write the task's status file, "
                         "forms_csv_rebuild.json, in this folder when it finishes "
                         "(format caraslabdb-task-status/1)")
    ap.add_argument("--status-stale-hours", type=_whole_hours,
                    help="with --status-dir: the hours after which the status file says it is "
                         "stale (whole number, default %d)"
                         % task_status.DEFAULT_STALE_HOURS[REBUILD_TASK])
    args = ap.parse_args(argv)

    if args.db:
        os.environ["PGDATABASE"] = args.db
    os.environ.setdefault("PGDATABASE", "lab")
    if args.rebuild_csv:
        sys.exit(rebuild_main(ap, args))
    if args.status_dir or args.status_stale_hours:
        ap.error("--status-dir and --status-stale-hours go with --rebuild-csv")
    if not args.no_csv and not args.csv_root:
        ap.error("--csv-root is required (or --no-csv)")
    app = App(None if args.no_csv else args.csv_root, args.public_origin,
              not args.insecure_cookie, args.idle_minutes, args.max_hours, args.csv_time_zone)
    if app.csv_root:
        os.makedirs(app.csv_root, exist_ok=True)

    httpd = make_server(app, args.host, args.port)
    threading.Thread(target=app.background, daemon=True).start()
    url = "http://%s:%d/" % (args.host, httpd.server_address[1])
    print("Caras Lab forms serving at %s" % url)
    print("  version  : %s" % code_version())
    print("  database : %s" % os.environ.get("PGDATABASE"))
    print("  CSV root : %s" % (app.csv_root or "(no CSV files)"))
    print("  sessions : idle %g min, at most %g h; cookie %s"
          % (args.idle_minutes, args.max_hours, "Secure" if app.secure_cookie else "NOT Secure"))
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("  WARNING  : listening on %s without TLS -- passwords would cross the network "
              "in clear. Bind to 127.0.0.1 behind the HTTPS proxy." % args.host)
    print("Press Ctrl+C to stop.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()

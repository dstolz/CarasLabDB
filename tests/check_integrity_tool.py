#!/usr/bin/env python3
"""End-to-end check of tools/check_integrity.py against a scratch database.

Run against a new database that has schema.sql and grants.sql applied, as a
superuser (it creates two throw-away logins and drops them, and commits rows,
some of them integrity errors, which stay: use a throw-away database, a new
one each time):

    createdb lab_integrity && psql -X -q -d lab_integrity \\
        -f design_docs/schema.sql -f design_docs/grants.sql
    PGDATABASE=lab_integrity PGHOST=localhost python tests/check_integrity_tool.py

The tool runs as a member of lab_ro over the PG* connection (it sets PGUSER
and PGPASSWORD, so the server must accept a password login, as over TCP). It
checks a healthy database, one with a warning only, one with an error too
(a typed event with no detail row, as tests/schema_test.sql makes one), the
printed lines, the exit statuses, the status file (--status-dir,
tools/task_status.py), --log-file, and that nothing is written.
Exits non-zero on the first problem.
"""
import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

import psycopg

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "tools", "check_integrity.py")
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

import check_integrity  # noqa: E402

TAG = uuid.uuid4().hex[:8]
READER, OUTSIDER = "integ_ro_" + TAG, "integ_none_" + TAG
PASSWORD = "integ-" + uuid.uuid4().hex


def fail(msg):
    sys.exit("check_integrity_tool: " + msg)


conn = psycopg.connect(autocommit=True)
tmp = tempfile.mkdtemp(prefix="check_integrity_tool.")
atexit.register(shutil.rmtree, tmp, True)
states = os.path.join(tmp, "status")
os.mkdir(states)


def drop_logins():
    for role in (READER, OUTSIDER):
        conn.execute("DROP ROLE IF EXISTS %s" % role)


atexit.register(drop_logins)
conn.execute("CREATE ROLE %s LOGIN PASSWORD '%s' IN ROLE lab_ro" % (READER, PASSWORD))
conn.execute("CREATE ROLE %s LOGIN PASSWORD '%s'" % (OUTSIDER, PASSWORD))
conn.execute('GRANT CONNECT ON DATABASE "%s" TO %s' % (conn.info.dbname, OUTSIDER))
atexit.register(lambda: conn.execute('REVOKE CONNECT ON DATABASE "%s" FROM %s'
                                     % (conn.info.dbname, OUTSIDER)))


def run(*args, user=READER, **env):
    full = dict(os.environ, PGUSER=user, PGPASSWORD=PASSWORD, PGDATABASE=conn.info.dbname)
    full.update(env)
    proc = subprocess.run([sys.executable, TOOL, *args], env=full, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, encoding="utf-8", timeout=300)
    return proc.returncode, proc.stdout, proc.stderr


def status_file(code, *texts, stale=26):
    """The tool's status file, checked against the contract, and removed."""
    path = os.path.join(states, "integrity_check.json")
    with open(path, encoding="utf-8") as src:
        doc = json.load(src)
    os.remove(path)
    want = {"format": "caraslabdb-task-status/1", "task": "integrity_check", "exit_code": code,
            "ok": code == 0, "stale_after_hours": stale}
    for key, value in want.items():
        if doc[key] != value:
            fail("integrity_check.json %s is %r, not %r: %s" % (key, doc[key], value, doc))
    for text in texts:
        if text not in doc["summary"]:
            fail("integrity_check.json summary lacks %r: %s" % (text, doc["summary"]))


def counts():
    """The number of rows of every table of schema lab."""
    tables = [r[0] for r in conn.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'lab' AND c.relkind = 'r' ORDER BY 1").fetchall()]
    return {t: conn.execute("SELECT count(*) FROM lab.%s" % t).fetchone()[0] for t in tables}


def rows_of(out, severity, check):
    """The fields of the printed rows of CHECK."""
    found = [line.split("|", 4) for line in out.splitlines() if "|" in line]
    return [f for f in found if f[1] == severity and f[2] == check]


if conn.execute("SELECT count(*) FROM lab.fn_check_integrity()").fetchone()[0]:
    fail("the database already has integrity rows: use a new one")

# Healthy.
code, out, err = run("--status-dir", states)
if code != 0 or out != "check_integrity: OK: 0 error(s), 0 warning(s)\n" or err:
    fail("a healthy database gave exit %d: %s%s" % (code, out, err))
status_file(0, "0 error(s), 0 warning(s)")

# A warning alone (a registered file that was never verified): exit 0.
project = conn.execute("INSERT INTO lab.project (name) VALUES (%s) RETURNING project_id",
                       ("integrity-" + TAG,)).fetchone()[0]
root = conn.execute("INSERT INTO lab.storage_root (name) VALUES (%s) RETURNING root_id",
                    ("integrity-" + TAG,)).fetchone()[0]
subject = "SUBJ-ID-0123"
conn.execute("INSERT INTO lab.subject (subject_id, project_id, species_code) "
             "VALUES (%s, %s, 'meriones_unguiculatus')", (subject, project))
with conn.transaction():
    event = conn.execute("INSERT INTO lab.event (event_type, subject_id, occurred_at) "
                         "VALUES ('husbandry', %s, now()) RETURNING event_id::text",
                         (subject,)).fetchone()[0]
    conn.execute("INSERT INTO lab.husbandry_event (event_id, measure) VALUES (%s, 'weight')",
                 (event,))
artifact = conn.execute(
    "INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, checksum, "
    "checksum_algo) VALUES (%s, %s, 'a/b.dat', %s, 'sha256') RETURNING artifact_id::text",
    (event, root, "0" * 64)).fetchone()[0]
before = counts()
code, out, err = run("--status-dir", states)
rows = rows_of(out, "warning", "artifact_never_verified")
if code != 0 or len(rows) != 1 or rows[0][3] != artifact:
    fail("a warning alone gave exit %d: %s%s" % (code, out, err))
if not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(\.\d+)?[+-]\d\d(:\d\d)?", rows[0][0]):
    fail("the row's time is %r" % rows[0][0])
given = conn.execute("SELECT detail FROM lab.fn_check_integrity() WHERE subject = %s",
                     (artifact,)).fetchone()[0]
if rows[0][4] != given:
    fail("the detail is printed as %r, not as the database gives it, %r" % (rows[0][4], given))
if out.splitlines()[-1] != "check_integrity: OK: 0 error(s), 1 warning(s); warning: " \
                           "artifact_never_verified (1)":
    fail("the last line of a warning-only run: %s" % out)
status_file(0, "0 error(s), 1 warning(s); warning: artifact_never_verified (1)")
if counts() != before:
    fail("the tool wrote rows")

# An error too: a typed event with no detail row. Exit 1, errors first.
broken = conn.execute("INSERT INTO lab.event (event_type, subject_id, occurred_at) "
                      "VALUES ('husbandry', %s, now()) RETURNING event_id::text",
                      (subject,)).fetchone()[0]
before = counts()
log = os.path.join(tmp, "integrity.log")
code, out, err = run("--status-dir", states, "--log-file", log, "--status-stale-hours", "50")
rows = rows_of(out, "error", "event_missing_detail")
if code != 1 or len(rows) != 1 or rows[0][3] != broken \
        or rows[0][4] != "husbandry event has no row in lab.husbandry_event":
    fail("an error gave exit %d: %s%s" % (code, out, err))
lines = out.splitlines()
if len(lines) != 3 or "|error|" not in lines[0] or "|warning|" not in lines[1] \
        or not lines[2].startswith("check_integrity: ERROR: 1 error(s), 1 warning(s); "):
    fail("the report of an error and a warning: %s" % out)
status_file(1, "1 error(s), 1 warning(s); error: event_missing_detail (1); "
               "warning: artifact_never_verified (1)", stale=50)
if counts() != before:
    fail("the tool wrote rows")
with open(log, encoding="utf-8") as src:
    logged = src.read().splitlines()
if len(logged) != 3 or any(not re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ", x) for x in logged) \
        or "|event_missing_detail|" not in logged[0] \
        or " ERROR 1 error(s), 1 warning(s)" not in logged[2]:
    fail("the log file: %s" % logged)

# A status folder or a log file that cannot be written changes no exit status.
nowhere = os.path.join(tmp, "no-such", "folder")
code, out, err = run("--status-dir", nowhere, "--log-file", os.path.join(nowhere, "x.log"))
if code != 1 or "no status file" not in err and "could not write the status file" not in err \
        or "cannot write the log file" not in err or os.path.exists(nowhere):
    fail("unwritable status and log gave exit %d: %s%s" % (code, out, err))

# Usage, connection and database errors: exit 2, in the status file too.
code, out, err = run("--status-dir", states, "--no-such-option")
if code != 2:
    fail("a usage error gave exit %d: %s%s" % (code, out, err))
status_file(2, "usage error")
code, out, err = run("--status-dir", states, "--log-file", log, PGDATABASE="no_such_db_" + TAG)
if code != 2 or "cannot connect" not in err:
    fail("a database that is not there gave exit %d: %s%s" % (code, out, err))
status_file(2, "cannot connect to the database")
with open(log, encoding="utf-8") as src:
    if " ERROR cannot connect to the database" not in src.read().splitlines()[-1]:
        fail("a connection error is not in the log file")
code, out, err = run("--status-dir", states, user=OUTSIDER)
if code != 2 or "permission denied" not in err or out:
    fail("a login without lab_ro gave exit %d: %s%s" % (code, out, err))
status_file(2, "database error", "permission denied")
if counts() != before:
    fail("the tool wrote rows")

# A value with a line break or another control character stays on one line.
line = check_integrity.one_row(("t", "warning", "c", None, "a\nb\tc\x00 d|e"))
if line != "t|warning|c||a\\x0ab\\x09c\\x00 d|e":
    fail("a row with control characters is printed as %r" % line)

print("check_integrity_tool: OK")

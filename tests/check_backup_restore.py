#!/usr/bin/env python3
"""End-to-end check of tools/backup_lab.py and tools/restore_lab.py.

Run as a PostgreSQL superuser against a scratch database that has schema.sql
and grants.sql applied (the roles its dump names are then on this server, so
the restore can leave them out with --no-roles):

    PGDATABASE=lab_test python tests/check_backup_restore.py [--pg-exec CMD]

--pg-exec is given to both tools as it is, e.g. "docker exec -i -e
PGUSER=postgres <container>" for a server in a container, whose own programs
then do the work (pg_dump refuses a server newer than itself). The check
connects for its own queries with the PG* environment variables.

It backs the database up into a temporary directory and checks the set with
--check; checks that --check fails on a copy of the set whose dump is cut
short (by half, and by its last byte: pg_restore --list still reads both);
restores the set into a new database with --no-roles and expects exit 0 (the
row counts match the manifest); and backs up again while rows are written,
just before pg_dump starts and just after it ends, whose restore must still
match its manifest (both are of one snapshot) and hold neither row. Those
rows stay: two lab.project rows named backup-check-*-<random>, committed, so
use a throw-away database. The restored databases are dropped again.

The status files (--status-dir, tools/task_status.py): the backup's and the
check's content; a failing check, a usage error and an unexpected exception
still write one, with the exit code the tool exits with; --status-stale-hours
overrides the default; a status folder that cannot be written is a warning
and leaves the exit code as it was. Needs psycopg. Exits non-zero on the
first problem.
"""
import argparse
import datetime
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid

import psycopg

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, "..", "tools")
sys.path.insert(0, TOOLS)

import backup_lab  # noqa: E402
import restore_lab  # noqa: E402
import task_status  # noqa: E402

STATUS_KEYS = ["format", "task", "host", "started_at", "finished_at", "exit_code", "ok",
               "summary", "stale_after_hours"]


def fail(msg):
    sys.exit("check_backup_restore: " + msg)


def tool(name, *args):
    proc = subprocess.run([sys.executable, os.path.join(TOOLS, name + ".py"), *args],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding="utf-8")
    return proc.returncode, proc.stdout + proc.stderr


def the_set(directory):
    """The one backup set in DIRECTORY: {extension: path}."""
    found = {ext: path for path, ext in backup_lab.set_files(directory, db)}
    if sorted(found) != sorted(backup_lab.SET_EXTENSIONS) or len(os.listdir(directory)) != 3:
        fail("%s does not hold exactly one set: %s" % (directory, sorted(os.listdir(directory))))
    return found


def status(directory, task, code, stale, *texts):
    """The status file DIRECTORY/<task>.json, checked against the contract."""
    with open(os.path.join(directory, task + ".json"), encoding="utf-8") as src:
        doc = json.load(src)
    if list(doc) != STATUS_KEYS:
        fail("%s.json has the keys %s" % (task, list(doc)))
    for key in ("started_at", "finished_at"):
        if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}\+00:00", doc[key]):
            fail("%s.json %s is %r" % (task, key, doc[key]))
    want = {"format": "caraslabdb-task-status/1", "task": task, "host": socket.gethostname(),
            "exit_code": code, "ok": code == 0, "stale_after_hours": stale}
    for key, value in want.items():
        if doc[key] != value:
            fail("%s.json %s is %r, not %r" % (task, key, doc[key], value))
    if doc["finished_at"] < doc["started_at"] or "\n" in doc["summary"] \
            or len(doc["summary"]) > 500:
        fail("%s.json: times or summary out of shape: %s" % (task, doc))
    for text in texts:
        if text not in doc["summary"]:
            fail("%s.json summary lacks %r: %s" % (task, text, doc["summary"]))
    if [name for name in os.listdir(directory) if name.endswith(".tmp")]:
        fail("a temporary status file was left in %s" % directory)
    return doc


def count(dbname, sql, params=()):
    with psycopg.connect(dbname=dbname, autocommit=True) as conn:
        return conn.execute(sql, params).fetchone()[0]


ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
ap.add_argument("--pg-exec", metavar="CMD", help="passed to backup_lab.py and restore_lab.py")
args = ap.parse_args()
pg_exec = ["--pg-exec", args.pg_exec] if args.pg_exec else []
db = os.environ.get("PGDATABASE")
if not db:
    fail("set PGDATABASE to a scratch database with schema.sql and grants.sql")
if db == "lab":
    fail("refusing to write a test row into a database named lab")

# The manifest is the same statement in both tools: restore_lab.py counts the
# restored database with it and compares.
if backup_lab.MANIFEST_SQL != restore_lab.MANIFEST_SQL:
    fail("MANIFEST_SQL differs between backup_lab.py and restore_lab.py")

tag = uuid.uuid4().hex[:8]
restored, restored_between = "check_restore_" + tag, "check_restore_between_" + tag
work = tempfile.mkdtemp(prefix="check_backup_restore.")
try:
    backups, cut, between, states = (os.path.join(work, name)
                                      for name in ("set", "cut", "between", "status"))
    for directory in (backups, cut, between, states):
        os.mkdir(directory)

    # The status module alone: one line of at most 500 characters, and a
    # file it cannot write is a warning, never an exception.
    started = task_status.utc_now()
    path = task_status.write_status(states, "schema_drift", started, 3,
                                    "first\nsecond\tthird \x07" + "x" * 600)
    doc = status(states, "schema_drift", 3, 26, "first second third x")
    if len(doc["summary"]) != 500 or not doc["summary"].endswith("..."):
        fail("a long summary was not cut to 500 characters: %r" % doc["summary"][-20:])
    os.remove(path)
    if task_status.write_status(states, "no_such_task", started, 0, "x") is not None:
        fail("a status file was written for a task with no default stale_after_hours")
    try:
        task_status.status_document("backup", datetime.datetime.now(), 0, "x")
        fail("a status time without a zone was accepted")
    except ValueError:
        pass
    # A clock stepped back during the task never gives a file that finished
    # before it started (the dashboard would call the task "not reporting").
    early = started - datetime.timedelta(hours=1)
    doc = task_status.status_document("backup", started, 0, "x", finished_at=early)
    if doc["finished_at"] != doc["started_at"]:
        fail("finished_at before started_at was written: %s" % doc)
    doc = task_status.status_document("backup", early, 0, "x", finished_at=started)
    if not doc["started_at"] < doc["finished_at"]:
        fail("a normal task's times were changed: %s" % doc)

    # A backup, and its check, each with its status file.
    code, out = tool("backup_lab", *pg_exec, "-d", db, backups, "--status-dir", states)
    if code != 0 or "backup_lab: OK" not in out:
        fail("the backup failed (exit %d): %s" % (code, out))
    files = the_set(backups)
    status(states, "backup", 0, 26, files["dump"], " bytes, ", " rows in ",
           "read back to its end")
    code, out = tool("backup_lab", *pg_exec, "--check", "1", "-d", db, backups,
                     "--status-dir", states, "--status-stale-hours", "5")
    if code != 0 or "is recent and readable" not in out:
        fail("--check of a good set failed (exit %d): %s" % (code, out))
    status(states, "backup_check", 0, 5, files["dump"], "read to its end")

    # A usage error, and an unexpected exception, still write the status file
    # with the exit code; one that cannot be written leaves the exit code.
    code, out = tool("backup_lab", "--check", "1", "--keep-days", "0", "-d", db, backups,
                     "--status-dir", states)
    if code != 2:
        fail("a usage error gave exit %d: %s" % (code, out))
    status(states, "backup_check", 2, 26, "usage error", "--keep-days")
    code, out = tool("backup_lab", "--check", "1", "-d", db, backups, "--status-dir", states,
                     "--status-stale-hours", "0")
    if code != 2:
        fail("--status-stale-hours 0 gave exit %d: %s" % (code, out))
    status(states, "backup_check", 2, 26, "usage error", "--status-stale-hours")
    real_check = backup_lab.check

    def broken_check(pg, check_args):
        raise RuntimeError("a fault no one foresaw")

    backup_lab.check = broken_check
    try:
        backup_lab.main([*pg_exec, "--check", "1", "-d", db, backups, "--status-dir", states])
        fail("an unexpected exception did not leave backup_lab.main")
    except RuntimeError:
        pass
    finally:
        backup_lab.check = real_check
    status(states, "backup_check", 1, 26, "unexpected error: RuntimeError: a fault no one")
    code, out = tool("backup_lab", *pg_exec, "--check", "1", "-d", db, backups,
                     "--status-dir", os.path.join(work, "no-such-folder"))
    if code != 0 or "could not write the status file" not in out:
        fail("a status folder that does not exist gave exit %d: %s" % (code, out))

    # A dump cut short still has its table of contents; --check must read it
    # to its end and fail.
    size = os.path.getsize(files["dump"])
    for keep in (size // 2, size - 1):
        for ext, path in files.items():
            shutil.copyfile(path, os.path.join(cut, os.path.basename(path)))
        with open(files["dump"], "rb") as src, \
                open(os.path.join(cut, os.path.basename(files["dump"])), "wb") as out_file:
            out_file.write(src.read(keep))
        code, out = tool("backup_lab", *pg_exec, "--check", "1", "-d", db, cut,
                         "--status-dir", states)
        if code != 1 or "not a readable CarasLabDB dump" not in out:
            fail("--check of a dump cut to %d of %d bytes gave exit %d: %s"
                 % (keep, size, code, out))
        status(states, "backup_check", 1, 26, "ERROR", "not a readable CarasLabDB dump")

    # The restore: a new database, every row count as in the manifest.
    code, out = tool("restore_lab", *pg_exec, "--no-roles", files["dump"], restored)
    if code != 0 or "restore_lab: OK" not in out:
        fail("the restore gave exit %d (0: every row count matches the manifest): %s"
             % (code, out))

    # Rows written while the backup runs (as a scheduled NAS search or a member
    # may at any moment), just before pg_dump starts and just after it ends:
    # the manifest and the dump are of one snapshot, taken before both, so the
    # restore matches its manifest and holds neither row.
    names = {"before": "backup-check-before-" + tag, "after": "backup-check-after-" + tag}
    real_write_archive = backup_lab.Pg.write_archive

    def insert(name):
        with psycopg.connect(dbname=db, autocommit=True) as conn:
            conn.execute("INSERT INTO lab.project (name) VALUES (%s)", (name,))

    def no_table_lock_is_held():
        # The session that holds the snapshot open reads no table: if it held
        # a lock on one, an ALTER waiting for it would queue pg_dump behind it
        # while the session waits for pg_dump, and the backup would hang.
        with psycopg.connect(dbname=db) as conn:
            conn.execute("SET lock_timeout = '5s'")
            try:
                conn.execute("LOCK TABLE lab.project IN ACCESS EXCLUSIVE MODE")
            except psycopg.errors.LockNotAvailable:
                fail("the session holding the backup's snapshot holds a table lock")
            conn.rollback()

    def write_archive(self, program, program_args, path):
        if program != "pg_dump":
            return real_write_archive(self, program, program_args, path)
        no_table_lock_is_held()
        insert(names["before"])
        result = real_write_archive(self, program, program_args, path)
        insert(names["after"])
        return result

    backup_lab.Pg.write_archive = write_archive
    try:
        code = backup_lab.main([*pg_exec, "-d", db, between])
    finally:
        backup_lab.Pg.write_archive = real_write_archive
    if code != 0:
        fail("the backup with rows written during it gave exit %d" % code)
    in_project = "SELECT count(*) FROM lab.project WHERE name = ANY (%s)"
    if count(db, in_project, (list(names.values()),)) != 2:
        fail("the rows written during the backup are not in %s" % db)
    code, out = tool("restore_lab", *pg_exec, "--no-roles", the_set(between)["dump"],
                     restored_between)
    if code != 0 or "restore_lab: OK" not in out:
        fail("rows written during the backup made the restore exit %d: %s" % (code, out))
    if count(restored_between, in_project, (list(names.values()),)) != 0:
        fail("the dump holds a row written after its snapshot was taken")
finally:
    shutil.rmtree(work, ignore_errors=True)
    with psycopg.connect(dbname="postgres", autocommit=True) as conn:
        for target in (restored, restored_between):
            conn.execute("DROP DATABASE IF EXISTS %s" % target)

print("check_backup_restore: OK")

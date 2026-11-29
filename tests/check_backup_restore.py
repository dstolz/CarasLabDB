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
use a throw-away database. The restored databases are dropped again. Needs
psycopg. Exits non-zero on the first problem.
"""
import argparse
import os
import shutil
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
    backups, cut, between = (os.path.join(work, name) for name in ("set", "cut", "between"))
    for directory in (backups, cut, between):
        os.mkdir(directory)

    # A backup, and its check.
    code, out = tool("backup_lab", *pg_exec, "-d", db, backups)
    if code != 0 or "backup_lab: OK" not in out:
        fail("the backup failed (exit %d): %s" % (code, out))
    files = the_set(backups)
    code, out = tool("backup_lab", *pg_exec, "--check", "1", "-d", db, backups)
    if code != 0 or "is recent and readable" not in out:
        fail("--check of a good set failed (exit %d): %s" % (code, out))

    # A dump cut short still has its table of contents; --check must read it
    # to its end and fail.
    size = os.path.getsize(files["dump"])
    for keep in (size // 2, size - 1):
        for ext, path in files.items():
            shutil.copyfile(path, os.path.join(cut, os.path.basename(path)))
        with open(files["dump"], "rb") as src, \
                open(os.path.join(cut, os.path.basename(files["dump"])), "wb") as out_file:
            out_file.write(src.read(keep))
        code, out = tool("backup_lab", *pg_exec, "--check", "1", "-d", db, cut)
        if code != 1 or "not a readable CarasLabDB dump" not in out:
            fail("--check of a dump cut to %d of %d bytes gave exit %d: %s"
                 % (keep, size, code, out))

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

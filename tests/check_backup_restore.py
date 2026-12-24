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

--also-copy: files and folders (two of one name) are copied beside the dump
and listed in the manifest with their SHA-256, to --copy-to too; --check
fails on a copied file that is changed or gone; a path that does not exist
(or a folder with nothing in it, or one holding the backup folder) fails the
backup and leaves nothing; the folder is pruned with its set.

A setting of one role in the database (ALTER ROLE ... IN DATABASE ... SET)
arrives in the restored database. A restore that no password was given to
says how to give one.

It backs the database up into a temporary directory and checks the set with
--check; checks that --check fails on a copy of the set whose dump is cut
short (by half, and by its last byte: pg_restore --list still reads both);
restores the set into a new database with --no-roles and expects exit 0 (the
row counts match the manifest); and backs up again while rows are written,
just before pg_dump starts and just after it ends, whose restore must still
match its manifest (both are of one snapshot) and hold neither row. Those
rows stay: two lab.project rows named backup-check-*-<random>, committed, so
use a throw-away database. The restored databases are dropped again.

The manifest lists the SHA-256 of the .dump and the .globals.sql, when the
snapshot was taken and the code version; --check fails on a dump with one
byte changed (same size) and on a changed .globals.sql, --digest-only runs no
PostgreSQL program, and a set without the lines is still checked by reading
it. A restore compares every table's content digest: a manifest that says
another digest gives exit 3. Retention keeps the first set of each month. An
append-only table with fewer rows than in the set before fails the backup,
keeps the set and prunes nothing, until --accept-fewer-rows. --pull-from
copies new sets by their SHA-256, never replaces or removes one, and reports
a source set that changed. --drill restores the newest set into a database of
its own, compares it and drops it.

The status files (--status-dir, tools/task_status.py): the backup's and the
check's content; a failing check, a usage error and an unexpected exception
still write one, with the exit code the tool exits with; --status-stale-hours
overrides the default; a status folder that cannot be written is a warning
and leaves the exit code as it was. Needs psycopg. Exits non-zero on the
first problem.
"""
import argparse
import contextlib
import datetime
import glob
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid

import psycopg
import psycopg.sql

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


def detail(directory, task):
    """The facts of DIRECTORY/<task>.detail.json, its envelope checked."""
    with open(os.path.join(directory, task + ".detail.json"), encoding="utf-8") as src:
        doc = json.load(src)
    if list(doc) != ["format", "task", "host", "started_at", "written_at", "facts"] \
            or doc["format"] != "caraslabdb-task-detail/1" or doc["task"] != task \
            or not isinstance(doc["facts"], dict):
        fail("%s.detail.json is %s" % (task, doc))
    return doc["facts"]


def manifest_lines(path):
    with open(path, encoding="utf-8") as src:
        return src.read().splitlines()


def rewrite(path, change):
    """Rewrite the manifest at PATH with CHANGE(lines)."""
    lines = change(manifest_lines(path))
    with open(path, "w", encoding="utf-8", newline="\n") as out_file:
        out_file.write("\n".join(lines) + "\n")


def copy_set(files, directory):
    """Copy the set FILES ({extension: path}) into the new folder DIRECTORY."""
    shutil.rmtree(directory, ignore_errors=True)
    os.mkdir(directory)
    copied = {}
    for ext, path in files.items():
        copied[ext] = os.path.join(directory, os.path.basename(path))
        shutil.copyfile(path, copied[ext])
    return copied


def check_digests(work, files, states):
    """The manifest's lines about the set itself, and what --check makes of them."""
    lines = manifest_lines(files["manifest"])
    for ext in ("dump", "globals.sql"):
        with open(files[ext], "rb") as src:
            want = "sha256|%s|%s" % (hashlib.sha256(src.read()).hexdigest(),
                                     os.path.basename(files[ext]))
        if want not in lines:
            fail("the manifest does not list %s: %s" % (want, lines))
    rows = [line for line in lines if line.startswith("rows.")]
    digests = [line for line in lines if re.fullmatch(r"digest\.[a-z_]+\|\d+\.\d+", line)]
    if not rows or len(rows) != len(digests) or "append_only|event" not in lines \
            or "append_only|project" in lines \
            or not any(re.fullmatch(r"snapshot_at\|\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", line)
                       for line in lines) \
            or not any(re.fullmatch(r"code_version\|\d\d[A-Z]", line) for line in lines):
        fail("the manifest is %s" % lines)
    facts = detail(states, "backup")
    if facts["set"] + ".dump" != os.path.basename(files["dump"]) \
            or facts["dump_bytes"] != os.path.getsize(files["dump"]) \
            or "sha256|%s|%s.dump" % (facts["dump_sha256"], facts["set"]) not in lines \
            or facts["tables"] != len(rows) or facts["content_digests"] != len(rows) \
            or facts["n_sets"] != 1 or [x["set"] for x in facts["sets"]] != [facts["set"]] \
            or facts["fewer_rows"] or facts["read_back"] is not True:
        fail("backup.detail.json says %s" % facts)

    # One byte of the dump changed, its size the same; then the roles file.
    spoiled = os.path.join(work, "spoiled")
    copied = copy_set(files, spoiled)
    with open(copied["dump"], "r+b") as fh:
        fh.seek(os.path.getsize(copied["dump"]) // 2)
        byte = fh.read(1)
        fh.seek(-1, os.SEEK_CUR)
        fh.write(bytes([byte[0] ^ 0x01]))
    code, out = tool("backup_lab", *pg_exec, "--check", "1", "-d", db, spoiled)
    if code != 1 or "does not have the SHA-256 its manifest lists" not in out:
        fail("--check of a dump with one byte changed gave exit %d: %s" % (code, out))
    copied = copy_set(files, spoiled)
    with open(copied["globals.sql"], "ab") as fh:
        fh.write(b"-- more\n")
    code, out = tool("backup_lab", *pg_exec, "--check", "1", "-d", db, spoiled)
    if code != 1 or "globals.sql does not have the SHA-256" not in out:
        fail("--check of a changed .globals.sql gave exit %d: %s" % (code, out))

    # --second-copy: the same check, under its own task. --digest-only runs
    # no PostgreSQL program (there is none in the folder it is given).
    copied = copy_set(files, spoiled)
    code, out = tool("backup_lab", "--check", "1", "--second-copy", "--digest-only", "--pg-bin",
                     os.path.join(work, "no-programs"), "-d", db, spoiled, "--status-dir", states)
    if code != 0:
        fail("--check --second-copy --digest-only gave exit %d: %s" % (code, out))
    status(states, "backup_copy_check", 0, 26, "have the SHA-256 of its manifest")
    facts = detail(states, "backup_copy_check")
    if facts["sha256_compared"] is not True or facts["read_to_end"] is not False:
        fail("backup_copy_check.detail.json says %s" % facts)
    # A set of an earlier backup_lab.py, without the lines: read, not compared.
    rewrite(copied["manifest"], lambda ls: [x for x in ls if not x.startswith("sha256|")])
    code, out = tool("backup_lab", *pg_exec, "--check", "1", "-d", db, spoiled,
                     "--status-dir", states)
    if code != 0:
        fail("--check of a set without SHA-256 lines gave exit %d: %s" % (code, out))
    status(states, "backup_check", 0, 26, "read to its end", "its manifest lists no SHA-256")
    code, out = tool("backup_lab", "--check", "1", "--digest-only", "-d", db, spoiled)
    if code != 1 or "lists no SHA-256" not in out:
        fail("--digest-only of a set without SHA-256 lines gave exit %d: %s" % (code, out))
    code, out = tool("backup_lab", "--second-copy", "-d", db, spoiled)
    if code != 2:
        fail("--second-copy without --check gave exit %d: %s" % (code, out))
    shutil.rmtree(spoiled)


def check_content_digests(work, files):
    """A restore is compared by every table's content, not only its row count."""
    other = os.path.join(work, "other-digest")
    copied = copy_set(files, other)

    def changed(lines):
        at = [i for i, x in enumerate(lines) if x.startswith("digest.project|")][0]
        lines[at] = lines[at][:-1] + ("1" if lines[at][-1] != "1" else "2")
        return lines

    rewrite(copied["manifest"], changed)
    target = restored + "_digest"
    code, out = tool("restore_lab", *pg_exec, "--no-roles", copied["dump"], target)
    if code != 3 or "digest.project: " not in out or "rows.project" in out.split("DIFFERENCES")[1]:
        fail("a restore whose manifest gives another content digest gave exit %d: %s"
             % (code, out))
    with psycopg.connect(dbname="postgres", autocommit=True) as conn:
        conn.execute("DROP DATABASE IF EXISTS %s" % target)
    rewrite(copied["manifest"], lambda ls: [x for x in ls if not x.startswith("digest.")])
    code, out = tool("restore_lab", *pg_exec, "--no-roles", copied["dump"], target)
    if code != 0 or "lists no content digests" not in out:
        fail("a restore of a set without content digests gave exit %d: %s" % (code, out))
    with psycopg.connect(dbname="postgres", autocommit=True) as conn:
        conn.execute("DROP DATABASE IF EXISTS %s" % target)
    shutil.rmtree(other)


def check_retention(work):
    """The first set of each of the last --keep-monthly months outlives --keep-days."""
    folder = os.path.join(work, "retention")
    os.mkdir(folder)
    today = datetime.date.today()
    this_month = today.year * 12 + today.month - 1

    def stamp(months_ago, day):
        month = this_month - months_ago
        return "%04d%02d%02d_023000" % (month // 12, month % 12 + 1, day)

    old = time.time() - 400 * 86400
    stamps = [stamp(m, d) for m in (14, 12, 11, 3, 1) for d in (2, 3, 20)]
    for each in stamps:
        for ext in backup_lab.SET_EXTENSIONS:
            path = os.path.join(folder, "retdb_%s.%s" % (each, ext))
            with open(path, "w") as fh:
                fh.write("x")
            os.utime(path, (old, old))
        os.mkdir(os.path.join(folder, "config_retdb_%s" % each))
    fresh = os.path.join(folder, "retdb_%s.dump" % stamp(0, 1))
    with open(fresh, "w") as fh:
        fh.write("x")
    kept = backup_lab.monthly_stamps(stamps, 12)
    if kept != {stamp(m, 2) for m in (11, 3, 1)}:
        fail("of %s the monthly rule keeps %s" % (stamps, sorted(kept)))
    backup_lab.prune(folder, "retdb", 30, 12)
    left = sorted(os.listdir(folder))
    want = sorted(["retdb_%s.%s" % (stamp(m, 2), ext) for m in (11, 3, 1)
                   for ext in backup_lab.SET_EXTENSIONS]
                  + ["config_retdb_%s" % stamp(m, 2) for m in (11, 3, 1)]
                  + [os.path.basename(fresh)])
    if left != want:
        fail("pruning with --keep-monthly 12 left %s, not %s" % (left, want))
    backup_lab.prune(folder, "retdb", 30, 0)
    if os.listdir(folder) != [os.path.basename(fresh)]:
        fail("pruning with --keep-monthly 0 left %s" % sorted(os.listdir(folder)))
    shutil.rmtree(folder)


def check_fewer_rows(work, states):
    """An append-only table with fewer rows than in the set before."""
    folder = os.path.join(work, "fewer")
    os.mkdir(folder)
    code, out = tool("backup_lab", *pg_exec, "-d", db, folder)
    if code != 0:
        fail("the first backup of the fewer-rows check gave exit %d: %s" % (code, out))
    first = {ext: path for path, ext in backup_lab.set_files(folder, db)}
    old = time.time() - 40 * 86400

    def more_events(lines):
        at = [i for i, x in enumerate(lines) if x.startswith("rows.event|")][0]
        lines[at] = "rows.event|%d" % (int(lines[at].split("|")[1]) + 5)
        # a table that may lose rows: never a finding
        at = [i for i, x in enumerate(lines) if x.startswith("rows.project|")][0]
        lines[at] = "rows.project|%d" % (int(lines[at].split("|")[1]) + 5)
        return lines

    rewrite(first["manifest"], more_events)
    for path in first.values():
        os.utime(path, (old, old))
    base = os.path.basename(first["dump"])[:-len(".dump")]
    for attempt in (1, 2):            # the second compares with the first set again
        time.sleep(1.1)
        code, out = tool("backup_lab", *pg_exec, "-d", db, folder, "--keep-monthly", "0",
                         "--status-dir", states)
        if code != 1 or "fewer rows than in %s (lab.event " % base not in out \
                or "nothing was pruned" not in out:
            fail("backup %d with fewer rows gave exit %d: %s" % (attempt, code, out))
        if "lab.project " in out:
            fail("a table that is not append-only was reported: %s" % out)
        dumps = sorted(glob.glob(os.path.join(folder, "*.dump")))
        if len(dumps) != attempt + 1 or not os.path.exists(first["dump"]):
            fail("after backup %d with fewer rows the folder holds %s" % (attempt, dumps))
        marked = [x for x in manifest_lines(dumps[-1][:-len("dump")] + "manifest")
                  if x.startswith("fewer_rows")]
        if len(marked) != 1 or not re.fullmatch(r"fewer_rows\|event\|\d+\|\d+\|" + base, marked[0]):
            fail("the manifest of the set with fewer rows says %s" % marked)
        status(states, "backup", 1, 26, "ERROR", "fewer rows than in")
        facts = detail(states, "backup")
        if [x["table"] for x in facts["fewer_rows"]] != ["event"] or facts["fewer_rows_accepted"] \
                or facts["compared_with"] != base or facts["pruned"] != 0 \
                or facts["n_sets"] != attempt + 1:
            fail("backup.detail.json of a set with fewer rows says %s" % facts)
    time.sleep(1.1)
    code, out = tool("backup_lab", *pg_exec, "-d", db, folder, "--accept-fewer-rows",
                     "--status-dir", states)
    if code != 0 or "accepted (lab.event " not in out:
        fail("--accept-fewer-rows gave exit %d: %s" % (code, out))
    newest = sorted(glob.glob(os.path.join(folder, "*.manifest")))[-1]
    if not [x for x in manifest_lines(newest) if x.startswith("fewer_rows_accepted|event|")]:
        fail("the accepted set's manifest does not say so: %s" % manifest_lines(newest))
    time.sleep(1.1)
    code, out = tool("backup_lab", *pg_exec, "-d", db, folder)
    if code != 0:
        fail("the backup after an accepted one gave exit %d: %s" % (code, out))
    shutil.rmtree(folder)


def check_pull(work, source, states):
    """--pull-from: new sets by their SHA-256; never replaced, never removed."""
    here = os.path.join(work, "pulled")
    os.mkdir(here)
    no_programs = ["--pg-bin", os.path.join(work, "no-programs")]
    [dump] = glob.glob(os.path.join(source, "*.dump"))
    base = os.path.basename(dump)[:-len(".dump")]
    code, out = tool("backup_lab", "--pull-from", source, "-d", db, here, *no_programs,
                     "--status-dir", states)
    if code != 0 or "1 new set(s) pulled" not in out:
        fail("--pull-from gave exit %d: %s" % (code, out))
    status(states, "backup_pull", 0, 26, "1 new set(s) pulled", "SHA-256")
    facts = detail(states, "backup_pull")
    if facts["pulled"] != [base] or facts["set"] != base or facts["n_sets"] != 1 \
            or facts["problems"]:
        fail("backup_pull.detail.json says %s" % facts)

    def tree(folder):
        found = {}
        for at, _dirs, names in os.walk(folder):
            for name in names:
                path = os.path.join(at, name)
                with open(path, "rb") as src:
                    found[os.path.relpath(path, folder)] = hashlib.sha256(src.read()).hexdigest()
        return found

    pulled = tree(here)
    if pulled != tree(source) or len(pulled) != 7:
        fail("the pulled folder holds %s, the source %s" % (sorted(pulled), sorted(tree(source))))
    if abs(os.path.getmtime(os.path.join(here, base + ".dump")) - os.path.getmtime(dump)) > 2:
        fail("the pulled dump does not have its source's modification time")
    code, out = tool("backup_lab", *pg_exec, "--check", "1", "--second-copy", "-d", db, here)
    if code != 0:
        fail("--check of the pulled set gave exit %d: %s" % (code, out))
    code, out = tool("backup_lab", "--pull-from", source, "-d", db, here, *no_programs)
    if code != 0 or "0 new set(s) pulled" not in out or tree(here) != pulled:
        fail("a second --pull-from gave exit %d: %s" % (code, out))

    # The source's set changed after it was pulled: said, and the copy kept.
    rewrite(os.path.join(source, base + ".manifest"), lambda ls: ls + ["changed|later"])
    code, out = tool("backup_lab", "--pull-from", source, "-d", db, here, *no_programs,
                     "--status-dir", states)
    if code != 1 or "no longer the one pulled" not in out or tree(here) != pulled:
        fail("--pull-from of a source set that changed gave exit %d: %s" % (code, out))
    status(states, "backup_pull", 1, 26, "ERROR", "no longer the one pulled")
    # The source lost the set: the copy stays, and that is no failure.
    lost = os.path.join(work, "pull-source-lost")
    os.mkdir(lost)
    code, out = tool("backup_lab", "--pull-from", lost, "-d", db, here, *no_programs)
    if code != 0 or tree(here) != pulled:
        fail("--pull-from of a source without the set gave exit %d: %s" % (code, out))
    # A source set that is not what its manifest lists is not pulled.
    damaged, empty = os.path.join(work, "pull-source-damaged"), os.path.join(work, "pulled2")
    shutil.copytree(here, damaged)
    os.mkdir(empty)
    with open(os.path.join(damaged, base + ".dump"), "ab") as fh:
        fh.write(b"x")
    code, out = tool("backup_lab", "--pull-from", damaged, "-d", db, empty, *no_programs)
    if code != 1 or "was not pulled" not in out or os.listdir(empty):
        fail("--pull-from of a damaged source set gave exit %d (%s): %s"
             % (code, os.listdir(empty), out))
    code, out = tool("backup_lab", "--pull-from", here, "-d", db, here)
    if code != 1 or "is the backup directory itself" not in out:
        fail("--pull-from of the folder itself gave exit %d: %s" % (code, out))
    for folder in (here, lost, damaged, empty):
        shutil.rmtree(folder)


def drill_databases():
    with psycopg.connect(dbname="postgres", autocommit=True) as conn:
        return [row[0] for row in conn.execute(
            "SELECT datname FROM pg_database WHERE starts_with(datname, %s)", (db + "_drill_",))]


def check_drill(work, files, states):
    """--drill: the newest set restored, compared and dropped again."""
    folder = os.path.join(work, "drill")
    copied = copy_set(files, folder)
    code, out = tool("restore_lab", *pg_exec, "--drill", folder, "-d", db, "--no-roles",
                     "--status-dir", states)
    if code != 0 or "restore_lab: OK" not in out or drill_databases():
        fail("the drill gave exit %d and left %s: %s" % (code, drill_databases(), out))
    status(states, "restore_drill", 0, 192, copied["dump"], "and dropped again",
           "every row count and content digest as in its manifest")
    facts = detail(states, "restore_drill")
    # What lab.fn_check_integrity() said of the restored copy, as the report
    # printed it (the database under test may hold findings of its own).
    found = {"error": 0, "warning": 0}
    for line in out.splitlines():
        parts = line.split("|")
        if len(parts) == 3 and parts[0] in found and parts[2].isdigit():
            found[parts[0]] += int(parts[2])
    if facts["matches"] is not True or facts["dropped"] is not True \
            or facts["sha256_compared"] is not True or facts["digests_compared"] is not True \
            or facts["differences"] or facts["integrity_errors"] != found["error"] \
            or facts["integrity_warnings"] != found["warning"] \
            or facts["set"] + ".dump" != os.path.basename(copied["dump"]):
        fail("restore_drill.detail.json says %s (the report: %s)" % (facts, found))

    def changed(lines):
        at = [i for i, x in enumerate(lines) if x.startswith("rows.project|")][0]
        lines[at] = "rows.project|%d" % (int(lines[at].split("|")[1]) + 1)
        return lines

    rewrite(copied["manifest"], changed)
    code, out = tool("restore_lab", *pg_exec, "--drill", folder, "-d", db, "--no-roles",
                     "--status-dir", states)
    if code != 3 or drill_databases():
        fail("a drill that differs gave exit %d and left %s: %s" % (code, drill_databases(), out))
    status(states, "restore_drill", 3, 192, "ERROR", "rows.project: ")
    if detail(states, "restore_drill")["matches"] is not False:
        fail("restore_drill.detail.json of a drill that differs: %s"
             % detail(states, "restore_drill"))
    with open(copied["dump"], "ab") as fh:
        fh.write(b"x")
    code, out = tool("restore_lab", *pg_exec, "--drill", folder, "-d", db, "--no-roles",
                     "--status-dir", states)
    if code != 1 or "nothing was restored" not in out or drill_databases():
        fail("a drill of a changed dump gave exit %d: %s" % (code, out))
    status(states, "restore_drill", 1, 192, "ERROR", "does not have the SHA-256")
    code, out = tool("restore_lab", "--drill", folder, copied["dump"], "x")
    if code != 2:
        fail("--drill with DUMP_FILE gave exit %d: %s" % (code, out))
    code, out = tool("restore_lab", copied["dump"])
    if code != 2:
        fail("a restore without TARGET_DB gave exit %d: %s" % (code, out))
    shutil.rmtree(folder)


def backup_folders():
    return sorted(os.listdir(backups_dir))


def check_also_copy(work, states):
    """--also-copy: copied, listed, checked, carried to --copy-to, refused,
    pruned. Returns the set's dump."""
    global backups_dir
    backups_dir, copy_to, sources = (os.path.join(work, name)
                                     for name in ("also", "also_copy_to", "sources"))
    for directory in (backups_dir, copy_to, os.path.join(sources, "deploy", "nested"),
                      os.path.join(sources, "other"), os.path.join(sources, "empty")):
        os.makedirs(directory)
    contents = {("deploy", "run.cmd"): b"@echo off\r\n",
                ("deploy", "nested", "web.config"): b"<configuration/>\n",
                ("other", "web.config"): b"<other/>\n",
                ("server.key",): b"-----BEGIN PRIVATE KEY-----\n\x00\xff\n"}
    for parts, data in contents.items():
        with open(os.path.join(sources, *parts), "wb") as out_file:
            out_file.write(data)
    paths = [os.path.join(sources, "server.key"), os.path.join(sources, "deploy"),
             os.path.join(sources, "other", "web.config")]
    given = [arg for path in paths for arg in ("--also-copy", path)]
    code, out = tool("backup_lab", *pg_exec, "-d", db, backups_dir, "--copy-to", copy_to,
                     *given, "--status-dir", states)
    if code != 0 or "4 file(s) copied into config_" not in out:
        fail("the backup with --also-copy gave exit %d: %s" % (code, out))
    status(states, "backup", 0, 26, "4 file(s) copied into config_")
    wanted = {"1/server.key": contents[("server.key",)],
              "2/deploy/run.cmd": contents[("deploy", "run.cmd")],
              "2/deploy/nested/web.config": contents[("deploy", "nested", "web.config")],
              "3/web.config": contents[("other", "web.config")]}
    for directory in (backups_dir, copy_to):
        [folder] = glob.glob(os.path.join(directory, "config_*"))
        [manifest] = glob.glob(os.path.join(directory, "*.manifest"))
        with open(manifest, encoding="utf-8") as src:
            lines = src.read().splitlines()
        for relative, data in wanted.items():
            with open(os.path.join(folder, *relative.split("/")), "rb") as src:
                if src.read() != data:
                    fail("%s in %s is not the file copied" % (relative, folder))
            if "copied|%s|%s" % (hashlib.sha256(data).hexdigest(), relative) not in lines:
                fail("the manifest does not list %s with its SHA-256: %s" % (relative, lines))
        if "copied_from|1|%s" % paths[0] not in lines:
            fail("the manifest does not say where the files came from: %s" % lines)
        code, out = tool("backup_lab", *pg_exec, "--check", "1", "-d", db, directory)
        if code != 0:
            fail("--check of a set with copied files gave exit %d: %s" % (code, out))

    [folder] = glob.glob(os.path.join(backups_dir, "config_*"))
    key = os.path.join(folder, "1", "server.key")
    for damage, said in ((lambda: open(key, "ab").write(b"x"), "does not have the SHA-256"),
                         (lambda: os.remove(key), "is missing")):
        damage()
        code, out = tool("backup_lab", *pg_exec, "--check", "1", "-d", db, backups_dir)
        if code != 1 or said not in out or "server.key" not in out:
            fail("--check of a damaged config folder gave exit %d: %s" % (code, out))
    with open(key, "wb") as out_file:
        out_file.write(contents[("server.key",)])
    dump = glob.glob(os.path.join(backups_dir, "*.dump"))[0]

    before = backup_folders()
    for path, said in ((os.path.join(sources, "gone.key"), "does not exist"),
                       (os.path.join(sources, "empty"), "no file in it"),
                       (work, "holds the backup folder")):
        time.sleep(1.1)               # a new time stamp, so that nothing is overwritten
        code, out = tool("backup_lab", *pg_exec, "-d", db, backups_dir, "--also-copy",
                         paths[0], "--also-copy", path)
        if code != 1 or said not in out or "backup_lab: ERROR" not in out:
            fail("--also-copy %s gave exit %d: %s" % (path, code, out))
        if backup_folders() != before:
            fail("a failed --also-copy left %s" % backup_folders())

    return dump


def check_prune(work):
    """An old set goes with its config folder; a newer one keeps it."""
    old = time.time() - 40 * 86400
    for name in os.listdir(backups_dir):
        os.utime(os.path.join(backups_dir, name), (old, old))
    old_names = set(os.listdir(backups_dir))
    time.sleep(1.1)
    code, out = tool("backup_lab", *pg_exec, "-d", db, backups_dir, "--keep-monthly", "0",
                     "--also-copy", os.path.join(work, "sources", "server.key"))
    left = set(os.listdir(backups_dir))
    if code != 0 or old_names & left or len([n for n in left if n.startswith("config_")]) != 1:
        fail("pruning with config folders (exit %d): %s; left %s" % (code, out, sorted(left)))


def check_password_hint():
    """A restore that no password was given to says how one is given."""
    real_run = restore_lab.Pg.run

    def refused(self, name, program_args, **kwargs):
        if name != "psql":
            return real_run(self, name, program_args, **kwargs)
        return subprocess.CompletedProcess(
            program_args, 2, b"", b'psql: error: connection to server at "localhost" (127.0.0.1),'
            b" port 5432 failed: fe_sendauth: no password supplied")

    restore_lab.Pg.run = refused
    said = io.StringIO()
    try:
        with contextlib.redirect_stderr(said):
            code = restore_lab.main([*pg_exec, "--no-roles", check_dump, "check_restore_none"])
    finally:
        restore_lab.Pg.run = real_run
    if code != 1 or "no password supplied" not in said.getvalue() \
            or "pgpass.conf" not in said.getvalue() or "PGPASSWORD" not in said.getvalue():
        fail("a restore with no password gave exit %d: %s" % (code, said.getvalue()))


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
# A role with a setting of its own in this database, which a restore must keep.
setting_role = "check_restore_role_" + tag
with psycopg.connect(dbname=db, autocommit=True) as conn:
    conn.execute("CREATE ROLE %s" % setting_role)
    conn.execute("ALTER ROLE %s IN DATABASE %s SET statement_timeout = '5min'"
                 % (setting_role, psycopg.sql.Identifier(db).as_string(conn)))
backups_dir = None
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

    def broken_check(*_args):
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
        # Without the SHA-256 lines (which would tell first): the reading must.
        rewrite(os.path.join(cut, os.path.basename(files["manifest"])),
                lambda ls: [x for x in ls if not x.startswith("sha256|")])
        with open(files["dump"], "rb") as src, \
                open(os.path.join(cut, os.path.basename(files["dump"])), "wb") as out_file:
            out_file.write(src.read(keep))
        code, out = tool("backup_lab", *pg_exec, "--check", "1", "-d", db, cut,
                         "--status-dir", states)
        if code != 1 or "not a readable CarasLabDB dump" not in out:
            fail("--check of a dump cut to %d of %d bytes gave exit %d: %s"
                 % (keep, size, code, out))
        status(states, "backup_check", 1, 26, "ERROR", "not a readable CarasLabDB dump")

    check_digests(work, files, states)
    check_dump = check_also_copy(work, states)
    check_pull(work, os.path.join(work, "also_copy_to"), states)

    # The restore: a new database, every row count as in the manifest.
    code, out = tool("restore_lab", *pg_exec, "--no-roles", files["dump"], restored)
    if code != 0 or "restore_lab: OK" not in out:
        fail("the restore gave exit %d (0: every row count matches the manifest): %s"
             % (code, out))
    setting = ("SELECT array_to_string(s.setconfig, ',') FROM pg_db_role_setting s "
               "JOIN pg_database d ON d.oid = s.setdatabase JOIN pg_roles r ON r.oid = s.setrole "
               "WHERE d.datname = %s AND r.rolname = %s")
    with psycopg.connect(dbname="postgres", autocommit=True) as conn:
        kept = conn.execute(setting, (restored, setting_role)).fetchone()
    if kept != ("statement_timeout=5min",):
        fail("the role's setting in the database is %r in the restored one" % (kept,))

    # A set with --also-copy lines in its manifest restores as any other.
    code, out = tool("restore_lab", *pg_exec, "--no-roles", check_dump, restored + "_also")
    if code != 0 or "restore_lab: OK" not in out:
        fail("the restore of a set with copied files gave exit %d: %s" % (code, out))
    check_password_hint()
    check_prune(work)
    check_content_digests(work, files)
    check_retention(work)
    check_fewer_rows(work, states)
    check_drill(work, files, states)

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
        for target in (restored, restored_between, restored + "_also", restored + "_digest",
                       *drill_databases()):
            conn.execute("DROP DATABASE IF EXISTS %s" % target)
    with psycopg.connect(dbname=db, autocommit=True) as conn:
        conn.execute("ALTER ROLE %s IN DATABASE %s RESET ALL"
                     % (setting_role, psycopg.sql.Identifier(db).as_string(conn)))
        conn.execute("DROP ROLE %s" % setting_role)

print("check_backup_restore: OK")

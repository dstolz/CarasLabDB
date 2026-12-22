#!/usr/bin/env python3
"""End-to-end check of tools/verify_artifacts.py against a scratch database.

Run against a database that has schema.sql applied and that this check may
write to (it commits rows; use a throw-away database):

    createdb lab_verify && psql -X -q -d lab_verify -f design_docs/schema.sql
    PGDATABASE=lab_verify python tests/check_verify_artifacts.py

Registers six files -- one intact, one with a wrong checksum, one that does
not exist, one on a storage root that is not mounted, one whose artifact
row has been corrected, and one recorded as deleted (lab.artifact_disposition)
-- runs the verifier, and checks what it recorded and
what lab.fn_check_integrity() then reports. Then that a database error
during the run stops it with exit 2, and that a share that drops during the
run and a file behind a folder it may not read are skipped, not recorded as
missing, with exit 3. Each of those runs also writes its status file
(--status-dir, tools/task_status.py) with the exit code it exits with and
the counts or the error as its summary. Then --max-hours (with a clock of the
check's own: nothing is waited for), which ends a run between files and leaves
the rest to the next one, and --log-file.
Exits non-zero on the first problem.
"""
import atexit
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
VERIFIER = os.path.join(HERE, "..", "tools", "verify_artifacts.py")


def fail(msg):
    sys.exit("check_verify_artifacts: " + msg)


def connect():
    try:
        import psycopg
        return psycopg.connect(autocommit=True)
    except ImportError:
        import psycopg2
        conn = psycopg2.connect("")
        conn.autocommit = True
        return conn


def run(*args, env=None):
    proc = subprocess.run([sys.executable, VERIFIER, *args], env=env,
                          capture_output=True, text=True, encoding="utf-8")
    return proc.returncode, proc.stdout + proc.stderr


def run_patched(setup, *args):
    """Run the verifier's main() in a new process after the Python code `setup`
    (which sees the module as `va`), to make a share drop or a file be refused
    at a set moment."""
    code = "\n".join([
        "import os, sys",
        "sys.path.insert(0, %r)" % os.path.dirname(VERIFIER),
        "import verify_artifacts as va",
        setup,
        "sys.argv = ['verify_artifacts.py'] + %r" % list(args),
        "va.main()"])
    proc = subprocess.run([sys.executable, "-c", code],
                          capture_output=True, text=True, encoding="utf-8")
    return proc.returncode, proc.stdout + proc.stderr


def digest(algo, data):
    return hashlib.new(algo, data).hexdigest()


STATUS_KEYS = ["format", "task", "host", "started_at", "finished_at", "exit_code", "ok",
               "summary", "stale_after_hours"]
states = tempfile.mkdtemp(prefix="check_verify_status.")
atexit.register(shutil.rmtree, states, True)


def status_file(code, *texts, stale=192):
    """The verifier's status file, checked against the contract, and removed."""
    path = os.path.join(states, "verify_artifacts.json")
    with open(path, encoding="utf-8") as src:
        doc = json.load(src)
    os.remove(path)
    if list(doc) != STATUS_KEYS:
        fail("verify_artifacts.json has the keys %s" % list(doc))
    for key in ("started_at", "finished_at"):
        if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}\+00:00", doc[key]):
            fail("verify_artifacts.json %s is %r" % (key, doc[key]))
    want = {"format": "caraslabdb-task-status/1", "task": "verify_artifacts",
            "host": socket.gethostname(), "exit_code": code, "ok": code == 0,
            "stale_after_hours": stale}
    for key, value in want.items():
        if doc[key] != value:
            fail("verify_artifacts.json %s is %r, not %r" % (key, doc[key], value))
    if doc["finished_at"] < doc["started_at"] or "\n" in doc["summary"]:
        fail("verify_artifacts.json is out of shape: %s" % doc)
    for text in texts:
        if text not in doc["summary"]:
            fail("verify_artifacts.json summary lacks %r: %s" % (text, doc["summary"]))


conn = connect()
cur = conn.cursor()
tag = uuid.uuid4().hex[:8]          # keeps reruns on one database apart
mounted, unmounted = "verify-" + tag, "offline-" + tag

cur.execute("INSERT INTO lab.project (name) VALUES (%s) RETURNING project_id", ("verify-" + tag,))
project_id = cur.fetchone()[0]
cur.execute("INSERT INTO lab.storage_root (name) VALUES (%s), (%s)", (mounted, unmounted))
cur.execute("SELECT name, root_id FROM lab.storage_root WHERE name IN (%s, %s)",
            (mounted, unmounted))
root_id = dict(cur.fetchall())
subject = "V-" + tag
cur.execute("INSERT INTO lab.subject (subject_id, project_id) VALUES (%s, %s)",
            (subject, project_id))
cur.execute("INSERT INTO lab.event (event_type, subject_id, occurred_at) "
            "VALUES ('husbandry', %s, now()) RETURNING event_id", (subject,))
event_id = cur.fetchone()[0]
cur.execute("INSERT INTO lab.husbandry_event (event_id, measure) VALUES (%s, 'weight')",
            (event_id,))

contents = {"good.dat": b"intact file\n", "bad.dat": b"this content changed\n",
            "fixed.dat": b"corrected metadata, same bytes\n", "offline.dat": b"elsewhere\n"}


def register(name, root, algo, checksum, supersedes=None, role=None):
    cur.execute(
        "INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, "
        "checksum, checksum_algo, role, supersedes) VALUES (%s, %s, %s, %s, %s, %s, %s) "
        "RETURNING artifact_id::text",
        (event_id, root_id[root], subject + "/" + name, checksum, algo, role, supersedes))
    return cur.fetchone()[0]


good = register("good.dat", mounted, "sha256", digest("sha256", contents["good.dat"]))
# Registered with the checksum of other bytes: the file on disk will not match.
bad = register("bad.dat", mounted, "md5", digest("md5", b"what was registered\n"))
gone = register("gone.dat", mounted, "sha256", digest("sha256", b"never written\n"))
offline = register("offline.dat", unmounted, "sha256", digest("sha256", contents["offline.dat"]))
fixed_old = register("fixed.dat", mounted, "sha256", digest("sha256", contents["fixed.dat"]),
                     role="raw")
fixed = register("fixed.dat", mounted, "sha256", digest("sha256", contents["fixed.dat"]),
                 supersedes=fixed_old, role="derived")
# Recorded as deleted: not on disk, and not to be checked or reported.
deleted = register("deleted.dat", mounted, "sha256", digest("sha256", b"cleaned up\n"))
cur.execute("INSERT INTO lab.artifact_disposition (artifact_id, disposition, occurred_at) "
            "VALUES (%s, 'deleted', now())", (deleted,))

with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as empty:
    os.makedirs(os.path.join(tmp, subject))
    for name in ("good.dat", "bad.dat", "fixed.dat"):
        with open(os.path.join(tmp, subject, name), "wb") as fh:
            fh.write(contents[name])
    root_arg = "%s=%s" % (mounted, tmp)

    # An empty directory is what an unmounted share looks like: refused.
    code, out = run("--root", "%s=%s" % (mounted, empty), "--status-dir", states)
    if code != 2 or "is empty" not in out:
        fail("an empty root was not refused (exit %d): %s" % (code, out))
    status_file(2, "is empty (is the share mounted?)")
    code, out = run("--root", "no-such-root-%s=%s" % (tag, tmp))
    if code != 2 or "no such storage root" not in out:
        fail("an unknown storage root was not refused (exit %d): %s" % (code, out))

    # A dry run reports and records nothing.
    code, out = run("--root", root_arg, "--dry-run", "--status-dir", states,
                    "--status-stale-hours", "170")
    if code != 1 or "1 mismatch, 1 missing" not in out:
        fail("dry run: exit %d, output: %s" % (code, out))
    status_file(1, "1 mismatch, 1 missing", "dry run", stale=170)
    cur.execute("SELECT count(*) FROM lab.artifact_verification v JOIN lab.artifact a "
                "USING (artifact_id) WHERE a.produced_by_event_id = %s", (event_id,))
    if cur.fetchone()[0] != 0:
        fail("the dry run wrote verification rows")

    code, out = run("--root", root_arg, "--status-dir", states)
    if code != 1:
        fail("expected exit status 1 (a mismatch and a missing file), got %d: %s" % (code, out))
    if "checked 4 file(s): 2 ok, 1 mismatch, 1 missing" not in out:
        fail("unexpected summary: %s" % out)
    status_file(1, "checked 4 file(s): 2 ok, 1 mismatch, 1 missing")

    cur.execute("SELECT v.artifact_id::text, v.status, v.observed_checksum, v.verified_login "
                "FROM lab.artifact_verification v JOIN lab.artifact a USING (artifact_id) "
                "WHERE a.produced_by_event_id = %s", (event_id,))
    rows = {r[0]: r[1:] for r in cur.fetchall()}
    expected = {
        good: ("ok", digest("sha256", contents["good.dat"])),
        bad: ("mismatch", digest("md5", contents["bad.dat"])),
        gone: ("missing", None),
        fixed: ("ok", digest("sha256", contents["fixed.dat"])),
    }
    if set(rows) != set(expected):
        fail("verified %s, expected %s" % (sorted(rows), sorted(expected)))
    for artifact_id, (status, observed) in expected.items():
        if rows[artifact_id][:2] != (status, observed):
            fail("%s recorded %r, expected %r" % (artifact_id, rows[artifact_id][:2],
                                                  (status, observed)))
        if not rows[artifact_id][2]:
            fail("verified_login was not stamped on %s" % artifact_id)

    cur.execute("SELECT check_name, subject FROM lab.fn_check_integrity() "
                "WHERE check_name IN ('artifact_verification_failed', 'artifact_never_verified') "
                "AND subject = ANY (%s)", ([good, bad, gone, offline, fixed, fixed_old, deleted],))
    report = sorted(cur.fetchall())
    want = sorted([("artifact_verification_failed", bad), ("artifact_verification_failed", gone),
                   ("artifact_never_verified", offline)])
    if report != want:
        fail("integrity report is %s, expected %s" % (report, want))

    # Everything on the mounted root was just checked: nothing is due.
    code, out = run("--root", root_arg, "--older-than-days", "1", "--status-dir", states)
    if code != 0 or "checked 0 file(s)" not in out:
        fail("--older-than-days re-checked fresh files (exit %d): %s" % (code, out))
    status_file(0, "checked 0 file(s): 0 ok, 0 mismatch, 0 missing")

    # Repair the bad file's content to what was registered: the next run clears it.
    with open(os.path.join(tmp, subject, "bad.dat"), "wb") as fh:
        fh.write(b"what was registered\n")
    code, out = run("--root", root_arg, "--limit", "100")
    cur.execute("SELECT status FROM lab.artifact_verification_latest WHERE artifact_id = %s",
                (bad,))
    if cur.fetchone()[0] != "ok":
        fail("a later ok check did not become the file's latest verification: %s" % out)
    # Only changes of a result are rows of the log: the files found as before
    # are counted as repeats of their latest result, the repaired one is a
    # new row (lab.fn_record_verification).
    if "1 new result(s) recorded, 3 repeated a file's latest result" not in out:
        fail("the second run's results were counted as: %s" % out)
    cur.execute("SELECT v.artifact_id::text, count(*), max(r.n_repeats) "
                "FROM lab.artifact_verification v JOIN lab.artifact a USING (artifact_id) "
                "LEFT JOIN lab.artifact_verification_repeat r USING (verification_id) "
                "WHERE a.produced_by_event_id = %s GROUP BY 1", (event_id,))
    got = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
    want = {good: (1, 1), bad: (2, None), gone: (1, 1), fixed: (1, 1)}
    if got != want:
        fail("log rows and repeats per file after the second run are %s, expected %s"
             % (got, want))
    cur.execute("SELECT artifact_id::text, n_checks FROM lab.artifact_verification_latest "
                "WHERE artifact_id = ANY (%s::uuid[])", ([good, bad, gone, fixed],))
    checks = dict(cur.fetchall())
    if checks != {good: 2, bad: 1, gone: 2, fixed: 2}:
        fail("n_checks of the latest results are %s" % checks)

    # A database error after the start stops the run with exit 2 and a message,
    # not a traceback (exit 1 would read as "a file is missing or mismatched").
    code, out = run("--root", root_arg, "--status-dir", states,
                    env=dict(os.environ, PGOPTIONS="-c default_transaction_read_only=on"))
    if code != 2 or "Traceback" in out or "read-only" not in out:
        fail("a database error during the run gave exit %d: %s" % (code, out))
    status_file(2, "checked 0 file(s)", "stopped by an error", "read-only")


def verifications(artifact_ids):
    cur.execute("SELECT artifact_id::text, status FROM lab.artifact_verification "
                "WHERE artifact_id = ANY (%s::uuid[])", (artifact_ids,))
    return sorted(cur.fetchall())


# A share that drops while the run is under way: the file checked before is ok,
# the files after it are not checked, and none is recorded as missing.
dropping, locked_root = "drop-" + tag, "locked-" + tag
cur.execute("INSERT INTO lab.storage_root (name) VALUES (%s), (%s)", (dropping, locked_root))
cur.execute("SELECT name, root_id FROM lab.storage_root WHERE name IN (%s, %s)",
            (dropping, locked_root))
root_id.update(cur.fetchall())
with tempfile.TemporaryDirectory() as tmp:
    share, aside = os.path.join(tmp, "share"), os.path.join(tmp, "aside")
    os.makedirs(os.path.join(share, subject))
    os.makedirs(aside)
    on_share = []
    for i in range(3):
        data = b"file %d on a share that drops\n" % i
        with open(os.path.join(share, subject, "f%d.dat" % i), "wb") as fh:
            fh.write(data)
        on_share.append(register("f%d.dat" % i, dropping, "sha256", digest("sha256", data)))
    # After the first file is read, the share's content goes: its mount point is
    # left as the empty directory an unmounted share is.
    code, out = run_patched("\n".join([
        "real = va.checksum_of",
        "def checksum_of(path, algo):",
        "    out = real(path, algo)",
        "    if not os.path.isdir(%r):" % os.path.join(aside, subject),
        "        os.rename(%r, %r)" % (os.path.join(share, subject), os.path.join(aside, subject)),
        "    return out",
        "va.checksum_of = checksum_of"]), "--root", "%s=%s" % (dropping, share),
        "--status-dir", states)
    rows = verifications(on_share)
    if [kind for _id, kind in rows] != ["ok"]:
        fail("a share that dropped during the run recorded %s: %s" % (rows, out))
    if code != 3 or "no longer looks mounted" not in out:
        fail("a share that dropped during the run gave exit %d: %s" % (code, out))
    status_file(3, "checked 1 file(s): 1 ok", "stopped looking mounted")

    # A file this account cannot reach (permission denied on its folder) is
    # reported and skipped, not recorded as missing; the run exits 3, since
    # nothing was found wrong but not everything could be checked.
    locked = os.path.join(tmp, "locked")
    os.makedirs(os.path.join(locked, subject, "private"))
    behind = []
    for name in ("open.dat", "private/b.dat"):
        data = ("%s behind a folder\n" % name).encode()
        with open(os.path.join(locked, subject, *name.split("/")), "wb") as fh:
            fh.write(data)
        behind.append(register(name, locked_root, "sha256", digest("sha256", data)))
    # Patched, since a superuser (as these checks may run) is never refused.
    code, out = run_patched("\n".join([
        "real = os.stat",
        "def stat(path, *args, **kwargs):",
        "    if os.path.basename(os.path.dirname(os.fspath(path))) == 'private':",
        "        raise PermissionError(13, 'Permission denied', os.fspath(path))",
        "    return real(path, *args, **kwargs)",
        "os.stat = stat"]), "--root", "%s=%s" % (locked_root, locked))
    rows = verifications(behind)
    if rows != [(behind[0], "ok")]:
        fail("a file behind a folder this account cannot read recorded %s: %s" % (rows, out))
    if code != 3 or "Permission denied" not in out:
        fail("a file that could not be reached gave exit %d: %s" % (code, out))

# --max-hours: the run ends between files, what was checked stays recorded,
# the summary says what remains, and the next run starts with that. The clock
# is the check's own: reading a file "takes" 40 minutes.
slow = "slow-" + tag
cur.execute("INSERT INTO lab.storage_root (name) VALUES (%s)", (slow,))
cur.execute("SELECT name, root_id FROM lab.storage_root WHERE name = %s", (slow,))
root_id.update(cur.fetchall())
SLOW_CLOCK = "\n".join([
    "now = [1000.0]",
    "va.clock = lambda: now[0]",
    "real = va.checksum_of",
    "def checksum_of(path, algo):",
    "    now[0] += 40 * 60",
    "    if os.path.basename(path) == 'locked.dat':",
    "        raise PermissionError(13, 'Permission denied', path)",
    "    return real(path, algo)",
    "va.checksum_of = checksum_of"])
with tempfile.TemporaryDirectory() as tmp:
    os.makedirs(os.path.join(tmp, subject))
    slow_files = []
    for i in range(3):
        data = b"a large file, number %d\n" % i
        with open(os.path.join(tmp, subject, "s%d.dat" % i), "wb") as fh:
            fh.write(data)
        slow_files.append(register("s%d.dat" % i, slow, "sha256", digest("sha256", data)))
    log = os.path.join(tmp, "verify.log")
    args = ("--root", "%s=%s" % (slow, tmp), "--max-hours", "1", "--log-file", log,
            "--status-dir", states)

    def log_lines():
        with open(log, encoding="utf-8") as src:
            lines = src.read().splitlines()
        os.remove(log)
        for line in lines:
            if not re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \S", line):
                fail("a log line has no time: %r" % line)
        return [line[20:] for line in lines]

    code, out = run_patched(SLOW_CLOCK, *args)
    if code != 0 or "checked 2 file(s): 2 ok" not in out \
            or "stopped after --max-hours 1 with 1 file(s) still to check" not in out:
        fail("--max-hours did not end the run after two files (exit %d): %s" % (code, out))
    if len(verifications(slow_files)) != 2:
        fail("the files checked before the time ran out are not recorded")
    status_file(0, "checked 2 file(s)", "1 file(s) still to check")
    [last] = log_lines()
    if not last.startswith("OK checked 2 file(s)"):
        fail("the run's log line is %r" % last)

    code, out = run_patched(SLOW_CLOCK, *args)
    if code != 0 or len(verifications(slow_files)) != 3:
        fail("the next run did not start with the file left over (exit %d): %s" % (code, out))
    status_file(0, "checked 2 file(s)", "1 file(s) still to check")
    log_lines()

    # What the files checked so far deserve: a mismatch is exit 1, a file that
    # cannot be read 3, and both are lines of the log.
    with open(os.path.join(tmp, subject, "s0.dat"), "wb") as fh:
        fh.write(b"changed\n")
    with open(os.path.join(tmp, subject, "locked.dat"), "wb") as fh:
        fh.write(b"locked\n")
    locked_file = register("locked.dat", slow, "sha256", digest("sha256", b"locked\n"))
    code, out = run_patched(SLOW_CLOCK, "--root", "%s=%s" % (slow, tmp), "--max-hours", "100",
                            "--log-file", log, "--status-dir", states)
    if code != 1 or "still to check" in out:
        fail("a run within its time with a mismatch gave exit %d: %s" % (code, out))
    status_file(1, "1 mismatch", "1 artifact(s) that could not be read")
    lines = log_lines()
    if not any(line.startswith("SKIP ") and locked_file in line and "Permission denied" in line
               for line in lines) \
            or not any(line.startswith("MISMATCH") and slow_files[0] in line for line in lines) \
            or not lines[-1].startswith("ERROR checked "):
        fail("the log of a run with a mismatch and an unreadable file: %s" % lines)

    # A run that cannot start says so in the log too.
    code, out = run("--root", "%s=%s" % (slow, os.path.join(tmp, "not-mounted")),
                    "--log-file", log)
    lines = log_lines()
    if code != 2 or len(lines) != 1 or not lines[0].startswith("ERROR ") \
            or "is the share mounted" not in lines[0]:
        fail("a root that is not mounted gave exit %d and the log %s" % (code, lines))
    for bad_hours in ("0", "-1", "nan", "inf", "soon"):
        code, out = run("--root", "%s=%s" % (slow, tmp), "--max-hours=" + bad_hours)
        if code != 2 or "number of hours" not in out:
            fail("--max-hours %s gave exit %d: %s" % (bad_hours, code, out))

# On Windows a path of 260 characters or more is reached in its extended
# form, or Windows says it is not found and the file would be recorded
# 'missing' (a pure string rule, checked here without Windows).
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
import verify_artifacts as va  # noqa: E402

deep = "C:\\Lab\\" + "x" * 300 + "\\raw.dat"
unc = "\\\\nas\\data\\" + "y" * 300 + "\\raw.dat"
for given, wanted in [("C:\\Lab\\raw.dat", "C:\\Lab\\raw.dat"),
                      (deep, "\\\\?\\" + deep),
                      (unc, "\\\\?\\UNC\\" + unc[2:]),
                      ("\\\\?\\" + deep, "\\\\?\\" + deep)]:
    if va.fs_path(given, nt=True) != wanted:
        fail("a Windows path is given to the file system as %r, not %r"
             % (va.fs_path(given, nt=True)[:40], wanted[:40]))
if va.fs_path("/" + "z" * 300, nt=False) != "/" + "z" * 300:
    fail("a long path is rewritten off Windows")

# An exception the verifier does not handle still writes the status file,
# with exit code 1, the code Python then exits with.
code, out = run_patched("\n".join([
    "def boom(*args):",
    "    raise RuntimeError('a fault no one foresaw')",
    "va.parse_roots = boom"]), "--root", "x=/", "--status-dir", states)
if code != 1 or "RuntimeError" not in out:
    fail("an unexpected exception gave exit %d: %s" % (code, out))
status_file(1, "unexpected error: RuntimeError: a fault no one foresaw")

conn.close()
print("check_verify_artifacts: OK")

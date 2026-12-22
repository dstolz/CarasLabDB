#!/usr/bin/env python3
"""Verify the files behind lab.artifact against their registered checksums.

For every present artifact (active, and not recorded in
lab.artifact_disposition as replaced, moved or deleted) whose storage root is
mounted on this machine, read the file, compute its checksum with the algorithm the artifact was registered
with, and record the check through lab.fn_record_verification:

    ok        the file is there and its checksum matches
    mismatch  the file is there and its checksum differs (the observed
              checksum is recorded)
    missing   there is no file at the registered path (the path, or a
              folder on it, is not found, or it is not a regular file), and
              the storage root still looks mounted when that is found

A check whose result (status and observed checksum) is the file's latest
result is counted as a repeat of it (lab.artifact_verification_repeat: how
many, and the latest time); a new result appends a row to
lab.artifact_verification. So a weekly run over unchanged files adds no rows
to the log, and the log keeps every change of a file's result with the time
it was first and last seen.

A file that cannot be reached or read for any other reason (permission
denied, an I/O error, a share that went away) is reported and skipped:
nothing is recorded for it, since nobody knows it to be missing or corrupt.
Nothing else is written, and the files are only read.
lab.fn_check_integrity() then reports 'mismatch' and 'missing' as
artifact_verification_failed, and stops reporting verified files as
artifact_never_verified. Run it on a schedule (nightly or weekly) on a
machine that mounts the NAS.

Storage roots are named in lab.storage_root; say where each is mounted here:

    python tools/verify_artifacts.py --root nas-main=/mnt/nas-main

Files never checked come first, then those checked longest ago. Reading a
whole NAS can take days: --older-than-days N leaves out what was checked
lately, and --max-hours H ends the run cleanly after H hours (looked at
between files, so the file being read is finished). What was checked is
recorded one file at a time, the next run starts with what remains, and
running out of time is not a failure. --log-file FILE keeps a line for every
file skipped, mismatched or missing and one (OK or ERROR) for the run: nobody
reads a scheduled task's console.

    # Windows
    python tools\\verify_artifacts.py --root nas-main=Z:\\

An artifact under a root that was not given is skipped, not reported missing.
A root whose directory does not exist or is empty is refused outright: that
is what an unmounted share looks like, and recording every file on it as
'missing' would bury the report. The root is looked at again before each
'missing' is recorded (and when a file cannot be reached): if it is gone, is
empty or is on another device than at the start, the share has dropped during
the run, and the root's remaining files are skipped.

Database connection settings come from the standard libpq environment
variables (PGHOST, PGPORT, PGDATABASE, PGUSER, PGPASSWORD or ~/.pgpass). The
login must be able to INSERT into lab.artifact_verification, i.e. inherit
lab_rw. Needs psycopg (v3) or psycopg2:  pip install "psycopg[binary]"

Exit status: 0 when every file checked is ok and none was left unchecked;
1 when any is missing or mismatched; 3 when none is, but a file could
not be checked (it could not be reached or read, resolves outside its storage
root, needs a checksum algorithm not available here, or is on a root that
stopped looking mounted); 2 on a usage or connection error, or when a
database or system error stops the run (the rows recorded before it stay).
Files on roots not given with --root do not count. With --dry-run nothing is
written; --max-hours ending the run changes none of this.

--status-dir DIR writes DIR/verify_artifacts.json when the run ends, whatever
the outcome, for the dashboard: see tools/task_status.py.
"""

import argparse
import datetime
import hashlib
import math
import os
import stat
import sys
import time

import task_status

CHUNK = 4 * 1024 * 1024

# Latest check of each present artifact's *file* (lab.artifact_verification_latest
# looks across every artifact row describing the same file, so a corrected
# artifact is not treated as never verified). A file recorded as replaced,
# moved or deleted is not where its row says, by design, so it is not checked.
# Never-verified files first, then the ones checked longest ago.
SELECT_SQL = """
SELECT a.artifact_id::text, r.name, a.relative_path, a.checksum, a.checksum_algo,
       a.size_bytes
FROM lab.artifact_present a
JOIN lab.storage_root r ON r.root_id = a.storage_root_id
LEFT JOIN lab.artifact_verification_latest v ON v.artifact_id = a.artifact_id
WHERE (%(older)s::interval IS NULL
       OR v.verified_at IS NULL
       OR v.verified_at < now() - %(older)s::interval)
ORDER BY v.verified_at ASC NULLS FIRST, a.artifact_id
"""

RECORD_SQL = """
SELECT outcome FROM lab.fn_record_verification(%s::uuid, %s, %s, NULL, %s::uuid)
"""


clock = time.monotonic      # what --max-hours is measured with (the check replaces it)


class Log:
    """--log-file: lines appended as things happen, so that a run that is
    killed keeps what it had said. A file that cannot be written is a warning."""

    def __init__(self):
        self.path = None

    def line(self, text):
        if not self.path:
            return
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            with open(self.path, "a", encoding="utf-8", errors="backslashreplace") as out:
                out.write("%s %s\n" % (stamp, " ".join(str(text).splitlines())))
        except OSError as exc:
            print("verify_artifacts: WARNING: cannot write the log file %s: %s"
                  % (self.path, exc), file=sys.stderr)
            self.path = None

    def say(self, text, **kwargs):
        """Print TEXT and log it."""
        print(text, **kwargs)
        self.line(text)


def hours(value):
    """argparse type of --max-hours: a finite number of hours above 0."""
    try:
        number = float(value)
    except ValueError:
        number = math.nan
    if not (math.isfinite(number) and number > 0):
        raise argparse.ArgumentTypeError("needs a number of hours > 0, not %r" % value)
    return number


def die(msg):
    print("verify_artifacts: " + msg, file=sys.stderr)
    raise task_status.Exit(2, msg)


def connect():
    """An autocommit connection, and the driver's base class of database errors."""
    try:
        import psycopg
        return psycopg.connect(autocommit=True), psycopg.Error
    except ImportError:
        pass
    try:
        import psycopg2
    except ImportError:
        die('needs psycopg or psycopg2: pip install "psycopg[binary]"')
    conn = psycopg2.connect("")
    conn.autocommit = True
    return conn, psycopg2.Error


def parse_roots(pairs):
    """({'nas-main': '/mnt/nas-main', ...}, {'nas-main': its device, ...}),
    refusing roots that look unmounted."""
    roots, devices = {}, {}
    for pair in pairs:
        name, sep, path = pair.partition("=")
        if not sep or not name or not path:
            die("--root expects NAME=PATH, got %r" % pair)
        if name in roots:
            die("storage root %r given twice" % name)
        if not os.path.isdir(path):
            die("storage root %r: %s is not a directory (is the share mounted?)" % (name, path))
        with os.scandir(path) as entries:
            if next(entries, None) is None:
                die("storage root %r: %s is empty (is the share mounted?)" % (name, path))
        roots[name] = os.path.realpath(path)
        devices[name] = os.stat(roots[name]).st_dev
    return roots, devices


def root_problem(root, device):
    """Why the storage root at ROOT no longer looks mounted, or None.

    Gone, empty, or on another device than at the start of the run is what a
    share that dropped looks like; every file on it would then look missing."""
    try:
        if os.stat(root).st_dev != device:
            return "it is on another device than at the start of the run"
        with os.scandir(root) as entries:
            if next(entries, None) is None:
                return "it is empty"
    except OSError as exc:
        return "it cannot be read: %s" % exc
    return None


def new_hash(algo):
    """A hashlib-style object for a lab.artifact.checksum_algo, or None."""
    if algo in ("sha256", "md5"):
        return hashlib.new(algo)
    if algo == "blake3":
        try:
            import blake3
        except ImportError:
            return None
        return blake3.blake3()
    return None


def checksum_of(path, algo):
    h = new_hash(algo)
    if h is None:
        return None
    with open(path, "rb") as fh:
        while True:
            block = fh.read(CHUNK)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def resolve(root, relative_path):
    """The file's path under ROOT, or None if it would fall outside it."""
    path = os.path.realpath(os.path.join(root, *relative_path.split("/")))
    if path != root and not path.startswith(root.rstrip(os.sep) + os.sep):
        return None
    return path


# Windows refuses a path of MAX_PATH (260) characters or more unless the
# machine has long paths enabled, and says FileNotFoundError: without this a
# file deep in a session folder would be recorded 'missing' while it is there.
# The extended form (\\?\C:\... or \\?\UNC\server\share\...) has no such
# limit; it takes an absolute path with backslashes, which resolve() gives.
WINDOWS_MAX_PATH = 260


def fs_path(path, nt=(os.name == "nt")):
    """PATH as the file system calls are to be given it: on Windows a long
    path in its extended form, everywhere else (and a short path) as it is."""
    if not nt or len(path) < WINDOWS_MAX_PATH or path.startswith("\\\\?\\"):
        return path
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def main(argv=None):
    sys.exit(task_status.run_task("verify_artifacts", _main, argv))


def _main(run, argv):
    log = Log()
    try:
        code = _verify(run, argv, log)
    except SystemExit as stop:
        if stop.code:
            log.line("ERROR %s" % (getattr(stop, "summary", None) or run.summary or stop.code))
        raise
    except BaseException as exc:
        log.line("ERROR unexpected error: %s: %s" % (type(exc).__name__, exc))
        raise
    log.line("%s %s" % ("OK" if code == 0 else "ERROR", run.summary))
    return code


def _verify(run, argv, log):
    ap = argparse.ArgumentParser(
        description="Verify lab.artifact files against their registered checksums.",
        epilog="Connection settings come from the PG* environment variables.")
    ap.add_argument("--root", action="append", default=[], metavar="NAME=PATH",
                    help="where storage root NAME (lab.storage_root.name) is mounted; repeatable")
    ap.add_argument("--older-than-days", type=float, default=None, metavar="N",
                    help="only files never verified or last verified more than N days ago")
    ap.add_argument("--limit", type=int, default=None, metavar="N",
                    help="check at most N files this run (oldest verification first)")
    ap.add_argument("--max-hours", type=hours, default=None, metavar="H",
                    help="end the run cleanly after H hours (looked at between files)")
    ap.add_argument("--log-file", metavar="FILE",
                    help="append to FILE a line per file skipped, mismatched or missing, "
                         "and one (OK or ERROR) for the run")
    ap.add_argument("--verified-by-email", default=None, metavar="EMAIL",
                    help="lab.person email to record as verified_by (default: none; "
                         "the database records the login either way)")
    ap.add_argument("--dry-run", action="store_true",
                    help="check and report, but write nothing")
    task_status.add_arguments(ap)
    args = run.parse_args(ap, argv)
    if not args.root:
        ap.error("give at least one --root NAME=PATH")
    if args.limit is not None and args.limit < 1:
        ap.error("--limit must be at least 1")
    if args.log_file:
        try:
            open(args.log_file, "a", encoding="utf-8").close()
        except OSError as exc:
            ap.error("--log-file %s cannot be written: %s" % (args.log_file, exc))
        log.path = args.log_file
    roots, devices = parse_roots(args.root)

    try:
        conn, db_error = connect()
    except Exception as exc:  # driver-specific connection errors
        die("cannot connect to the database: %s" % exc)

    try:
        cur = conn.cursor()
        cur.execute("SELECT name FROM lab.storage_root")
        known = {row[0] for row in cur.fetchall()}
        unknown = sorted(set(roots) - known)
        if unknown:
            die("no such storage root in lab.storage_root: %s (known: %s)"
                % (", ".join(unknown), ", ".join(sorted(known)) or "none"))

        verified_by = None
        if args.verified_by_email:
            cur.execute("SELECT person_id::text FROM lab.person WHERE lower(email) = lower(%s)",
                        (args.verified_by_email,))
            row = cur.fetchone()
            if row is None:
                die("no lab.person with email %s" % args.verified_by_email)
            verified_by = row[0]

        older = None if args.older_than_days is None else "%s days" % args.older_than_days
        cur.execute(SELECT_SQL, {"older": older})
        artifacts = cur.fetchall()
    except db_error as exc:
        die("database error: %s" % exc)

    counts = {"ok": 0, "mismatch": 0, "missing": 0}
    outcomes = {"recorded": 0, "repeated": 0}
    skipped_root = 0
    skipped_algo = 0
    skipped_error = 0
    skipped_gone = 0
    gone = set()        # storage roots that stopped looking mounted
    checked = 0
    stopped = None
    remaining = None            # files left when --max-hours ended the run
    deadline = None if args.max_hours is None else clock() + args.max_hours * 3600
    try:
        for position, row in enumerate(artifacts):
            artifact_id, root_name, relative_path, checksum, algo, _size = row
            if args.limit is not None and checked >= args.limit:
                break
            if deadline is not None and clock() >= deadline:
                remaining = sum(1 for later in artifacts[position:]
                                if later[1] in roots and later[1] not in gone)
                break
            root = roots.get(root_name)
            if root is None:
                skipped_root += 1
                continue
            if root_name in gone:
                skipped_gone += 1
                continue
            path = resolve(root, relative_path)
            if path is None:
                log.say("SKIP     %s  %s:%s resolves outside its storage root"
                        % (artifact_id, root_name, relative_path), file=sys.stderr)
                skipped_error += 1
                continue
            # Missing only when the path, or a folder on it, is not found. Any
            # other failure to reach or read the file (permission denied, an I/O
            # error) is not the same as missing or corrupt: say so and record
            # nothing rather than a wrong status.
            observed = None
            error = None
            try:
                missing = not stat.S_ISREG(os.stat(fs_path(path)).st_mode)
            except (FileNotFoundError, NotADirectoryError):
                missing = True
            except OSError as exc:
                missing, error = False, exc
            if not missing and error is None:
                try:
                    observed = checksum_of(fs_path(path), algo)
                except OSError as exc:
                    error = exc
            if missing or error is not None:
                # A share that dropped makes every file on it look missing (or
                # unreachable): its root must still look as it did at the start.
                problem = root_problem(root, devices[root_name])
                if problem:
                    gone.add(root_name)
                    log.say("STOP     storage root %s (%s) no longer looks mounted: %s; "
                            "its remaining files are not checked" % (root_name, root, problem),
                            file=sys.stderr)
                    skipped_gone += 1
                    continue
            if error is not None:
                log.say("SKIP     %s  %s:%s cannot be read: %s"
                        % (artifact_id, root_name, relative_path, error), file=sys.stderr)
                skipped_error += 1
                continue
            if missing:
                status = "missing"
            elif observed is None:
                skipped_algo += 1
                continue
            else:
                status = "ok" if observed == checksum else "mismatch"
            if status != "ok":
                log.say("%-8s %s  %s:%s"
                        % (status.upper(), artifact_id, root_name, relative_path))
            if not args.dry_run:
                cur.execute(RECORD_SQL, (artifact_id, status, observed, verified_by))
                outcomes[cur.fetchone()[0]] += 1
            checked += 1
            counts[status] += 1
    except (OSError, db_error) as exc:
        stopped = exc

    conn.close()
    lines = ["checked %d file(s): %d ok, %d mismatch, %d missing%s"
             % (checked, counts["ok"], counts["mismatch"], counts["missing"],
                " (dry run, nothing recorded)" if args.dry_run else "")]
    if remaining is not None:
        lines.append("stopped after --max-hours %g with %d file(s) still to check (the next "
                     "run starts with the ones checked longest ago)" % (args.max_hours, remaining))
    if outcomes["recorded"] or outcomes["repeated"]:
        lines.append("%d new result(s) recorded, %d repeated a file's latest result"
                     % (outcomes["recorded"], outcomes["repeated"]))
    if skipped_root:
        lines.append("skipped %d artifact(s) on storage roots not given with --root"
                     % skipped_root)
    if skipped_algo:
        lines.append("skipped %d artifact(s) whose checksum algorithm is unavailable here "
                     "(blake3 needs: pip install blake3)" % skipped_algo)
    if skipped_error:
        lines.append("skipped %d artifact(s) that could not be read (see above)"
                     % skipped_error)
    if skipped_gone:
        lines.append("skipped %d artifact(s) on storage root(s) that stopped looking mounted "
                     "during the run: %s" % (skipped_gone, ", ".join(sorted(gone))))
    for line in lines:
        print(line)
    run.summary = "; ".join(lines)
    if stopped is not None:
        message = ("stopped by an error after the files counted above (what was recorded "
                   "before it stays recorded): %s" % stopped)
        print("verify_artifacts: " + message, file=sys.stderr)
        raise task_status.Exit(2, "%s; %s" % (run.summary, message))
    if counts["mismatch"] or counts["missing"]:
        return 1
    return 3 if skipped_error or skipped_algo or skipped_gone else 0


if __name__ == "__main__":
    main()

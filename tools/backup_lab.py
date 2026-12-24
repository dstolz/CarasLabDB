#!/usr/bin/env python3
"""Logical backup of the CarasLabDB database and its roles.

Writes three files to BACKUP_DIR, all named <db>_<YYYYmmdd_HHMMSS>:

    .dump         pg_dump, custom format, of the database
    .globals.sql  pg_dumpall --globals-only: every role, its password hash and
                  its group memberships. Without it a restore on a new server
                  has data but no logins and no privileges.
    .manifest     schema version, row count and content digest of every lab
                  table, read in the snapshot the dump is taken in (pg_dump
                  --snapshot), so it describes exactly the rows the dump
                  holds; restore_lab.py compares against it. Also: when the
                  snapshot was taken, the code version (and commit) of this
                  checkout, and the SHA-256 of the .dump and the .globals.sql
                  (sha256|<hex>|<file name>), by which --check and --pull-from
                  know the files are the ones the backup read back.

--also-copy PATH (repeatable) adds to the set what rebuilding the SERVER
needs and no dump holds: a file or a folder (postgresql.conf, pg_hba.conf,
the TLS key, the task launchers, ...) copied into the folder
config_<db>_<YYYYmmdd_HHMMSS> beside the dump, as <n>/<name> for the n-th
PATH. The manifest lists every file there with its SHA-256 (copied|...) and
where it came from (copied_from|...). The files are copied as they are,
private keys and password files included, so the backup folder's permissions
are what protects them. A PATH that does not exist, a folder with no file in
it or with a link to a folder inside, and a file that cannot be read fail the
whole run: no set is left.

The set is written to a hidden work directory first and moved into place only
after the dump has been read back -- its table of contents holds the lab
schema, and pg_restore reads it to its end, every data block present and
intact -- so a failed run never leaves an empty or partial file that looks
like a backup; --check compares the newest set's .dump and .globals.sql with
the SHA-256 in its manifest, reads the dump back the same way and compares
each file --also-copy put in that set with its SHA-256. Older sets
are pruned only after a new one is in place (and copied, with --copy-to).
Any failure exits non-zero with a message on stderr, and on the last line of
--log-file if one is given.

    python tools/backup_lab.py [options] BACKUP_DIR
    python tools/backup_lab.py --check HOURS [--second-copy] [--digest-only] [options] BACKUP_DIR
    python tools/backup_lab.py --pull-from SOURCE_DIR [options] BACKUP_DIR

Retention. A set older than --keep-days (30) is pruned, except the first set
of each of the last --keep-monthly (12) calendar months, which stays: damage
nobody notices for a month is still recoverable from a set taken before it.

Fewer rows. The append-only tables (those under lab.fn_forbid_mutation) only
grow, so a set in which one of them has fewer rows than in the newest set
before it is a sign that the database lost rows. That set is still written
(it is what the database holds) and copied, but nothing is pruned, the run
exits 1 naming each table, and the set is marked (fewer_rows|... in its
manifest) so that the next run compares with the last set before it again:
the older sets stay until a person has looked. After a restore to an earlier
moment, which is the one good reason, run once by hand with
--accept-fewer-rows; that set is then the one later runs compare with.

--check --second-copy is the same check of the copy on other storage (the
--copy-to folder, or one --pull-from keeps); its status file is
backup_copy_check.json. --digest-only compares the SHA-256 and does not run
pg_restore, for a computer without the PostgreSQL programs; it needs a set
whose manifest has the sha256 lines.

--pull-from SOURCE_DIR is the backup of the backups, run on ANOTHER computer
under ANOTHER account, which reads the server's backup folder and writes a
folder the server cannot reach: every complete set of SOURCE_DIR that is not
in BACKUP_DIR yet and is within --keep-days is copied, compared with the
SHA-256 in its manifest (the files --also-copy added too) and moved into
place; a set here is never replaced or removed because the source changed or
lost it (a set whose manifest is no longer the source's is reported: exit 1).
It prunes BACKUP_DIR by its own --keep-days and --keep-monthly, exits 1 when
the newest set here is older than --pull-max-age hours (26), needs no
PostgreSQL program and connects to nothing. Its status file is
backup_pull.json.

Run it as a PostgreSQL superuser, because only a superuser can read the role
password hashes (a login that is not one can pass --no-role-passwords and set
passwords again after a restore). It never prompts: the password comes from
the password file of the account that runs it (~/.pgpass, or
%APPDATA%\\postgresql\\pgpass.conf on Windows) or from peer authentication.

Standard library only. The PostgreSQL client programs (psql, pg_dump,
pg_dumpall, pg_restore) are taken from --pg-bin or the PATH. --pg-exec puts a
command in front of each of them, for a server that runs in a container; the
files still land on the host:

    python tools/backup_lab.py \\
        --pg-exec "docker exec -i -e PGUSER=postgres caraslabdb-postgres-1" \\
        /volume1/docker/caraslabdb/backups

--status-dir DIR writes DIR/backup.json (DIR/backup_check.json for --check,
backup_copy_check.json with --second-copy, backup_pull.json for --pull-from)
when the run ends, whatever the outcome, for the dashboard, and beside it
<task>.detail.json with what the dashboard's Backups page shows (the set, its
size, rows and digests, the sets kept): see tools/task_status.py.

Exit status: 0 success; 1 failure; 2 usage error.
"""

import argparse
import datetime
import filecmp
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import task_status

PROG = "backup_lab"
# The .dump is moved into place last: its presence marks a complete set.
SET_EXTENSIONS = ("manifest", "globals.sql", "dump")

# Schema version, exact row count and content digest of every lab table, and
# the names of the append-only tables, in one snapshot. restore_lab.py runs
# the same statement (MANIFEST_SQL) against the restored database.
#
# A table's digest is two sums, over its rows, of 60 bits each of the SHA-256
# of the row as text: the same rows give the same digest in any order, and a
# row that differs in one character gives another. The settings that decide
# how a value is written as text are fixed first, for the transaction only.
MANIFEST_QUERIES = """\
SET LOCAL TimeZone = 'UTC';
SET LOCAL DateStyle = 'ISO, YMD';
SET LOCAL IntervalStyle = 'postgres';
SET LOCAL extra_float_digits = 1;
SET LOCAL bytea_output = 'hex';
SELECT 'schema_version|' || max(version) FROM lab.schema_version;
SELECT format('SELECT %L || count(*) FROM %I.%I',
              'rows.' || c.relname || '|', n.nspname, c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'lab' AND c.relkind = 'r'
ORDER BY c.relname \\gexec
SELECT format('SELECT %L || coalesce(sum((''x'' || substr(h, 1, 15))::bit(60)::bigint), 0)'
              ' || ''.'' || coalesce(sum((''x'' || substr(h, 16, 15))::bit(60)::bigint), 0)'
              ' FROM (SELECT encode(sha256(convert_to(t::text, ''UTF8'')), ''hex'') AS h'
              ' FROM %I.%I t) s',
              'digest.' || c.relname || '|', n.nspname, c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'lab' AND c.relkind = 'r'
ORDER BY c.relname \\gexec
SELECT 'append_only|' || c.relname
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'lab' AND c.relkind = 'r'
  AND EXISTS (SELECT 1 FROM pg_trigger g JOIN pg_proc p ON p.oid = g.tgfoid
              JOIN pg_namespace pn ON pn.oid = p.pronamespace
              WHERE g.tgrelid = c.oid AND NOT g.tgisinternal
                AND pn.nspname = 'lab' AND p.proname = 'fn_forbid_mutation')
ORDER BY c.relname;
"""
MANIFEST_SQL = ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n" + MANIFEST_QUERIES
                + "COMMIT;\n")

# The backup counts in the snapshot pg_dump dumps. A psql session exports a
# snapshot (EXPORT_SNAPSHOT_SQL; it reads no table, so it holds no table lock
# that a waiting ALTER could queue pg_dump behind) and stays in its
# transaction while pg_dump runs with --snapshot and the manifest is then
# counted in the same snapshot (SNAPSHOT_MANIFEST_SQL). The manifest thus
# counts exactly the rows the dump holds, whatever is written meanwhile.
EXPORT_SNAPSHOT_SQL = ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"
                       "SELECT pg_export_snapshot();\n")
SNAPSHOT_MANIFEST_SQL = ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"
                         "SET TRANSACTION SNAPSHOT :'snapshot';\n" + MANIFEST_QUERIES
                         + "COMMIT;\n")


class Fail(Exception):
    """A failure to report and exit 1 on."""


class Pg:
    """Runs the PostgreSQL client programs, directly or through a prefix."""

    def __init__(self, args):
        self.prefix = shlex.split(args.pg_exec) if args.pg_exec else []
        self.pg_bin = args.pg_bin
        self.env = dict(os.environ)
        self.env["PGCLIENTENCODING"] = "UTF8"
        for name, value in (("PGUSER", args.username), ("PGHOST", args.host),
                            ("PGPORT", args.port)):
            if value:
                self.env[name] = str(value)

    def tool(self, name):
        if self.prefix:
            return name           # resolved inside the container
        if self.pg_bin:
            exe = os.path.join(self.pg_bin, name + (".exe" if os.name == "nt" else ""))
            if not os.path.isfile(exe):
                raise Fail("%s not found in --pg-bin %s" % (name, self.pg_bin))
            return exe
        found = shutil.which(name)
        if not found:
            raise Fail("%s is not on the PATH; pass --pg-bin" % name)
        return found

    def run(self, name, args, **kwargs):
        kwargs.setdefault("stderr", subprocess.PIPE)
        return subprocess.run(self.prefix + [self.tool(name)] + list(args),
                              env=self.env, **kwargs)

    def start(self, name, args):
        """Start a program with pipes to its stdin, stdout and stderr."""
        return subprocess.Popen(self.prefix + [self.tool(name)] + list(args), env=self.env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)

    def write_archive(self, name, args, path):
        """Run a dump program, with its output in `path`.

        Under --pg-exec (the container cannot see host paths) the program
        writes to its standard output, which is always a pipe that is copied
        here into `path`, never the file itself. Given the file as its
        standard output, pg_dump 16 (custom format) was seen to write its
        table of contents a second time after the data, which pg_restore
        never reads: the file was twice as large, and a copy cut short inside
        that second copy still read as whole. Through a pipe the archive is
        written once, front to back, as `docker exec` gives it, so a copy cut
        short anywhere fails the read to its end."""
        if not self.prefix:
            return self.run(name, list(args) + ["--file=" + path], stdout=subprocess.PIPE)
        command = self.prefix + [self.tool(name)] + list(args)
        proc = subprocess.Popen(command, env=self.env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        errors = []
        reader = threading.Thread(target=lambda: errors.append(proc.stderr.read()),
                                  daemon=True)
        reader.start()        # read stderr meanwhile, so that a full pipe never blocks it
        try:
            with open(path, "wb") as out:
                shutil.copyfileobj(proc.stdout, out, 1024 * 1024)
        except BaseException:
            proc.kill()
            raise
        finally:
            proc.stdout.close()
            returncode = proc.wait()
            reader.join()
            proc.stderr.close()
        return subprocess.CompletedProcess(command, returncode, b"",
                                           errors[0] if errors else b"")

    def read_archive(self, args, path, stdout=subprocess.PIPE):
        """Run pg_restore on the archive `path`; stdout is captured by default."""
        if self.prefix:
            with open(path, "rb") as src:
                return self.run("pg_restore", args, stdin=src, stdout=stdout)
        return self.run("pg_restore", list(args) + [path], stdout=stdout)


def stderr_of(result):
    return result.stderr.decode("utf-8", "replace").strip() if result.stderr else ""


def dump_problem(pg, path):
    """Why the archive is not a readable CarasLabDB dump, or None.

    Its table of contents must list the lab schema's event table (a dump of
    this database, not of some other one), and pg_restore must read it to its
    end: `--list` reads only the table of contents, which a truncated dump
    still has. The script it writes goes to stdout, sent to the null device
    (a path would be one inside the container under --pg-exec)."""
    listing = pg.read_archive(["--list"], path)
    if listing.returncode != 0:
        return "pg_restore cannot list it: %s" % stderr_of(listing)
    if b" TABLE DATA lab event " not in listing.stdout:
        return "it holds no lab.event table"
    full = pg.read_archive(["--file=-"], path, stdout=subprocess.DEVNULL)
    if full.returncode != 0:
        return "pg_restore cannot read it to its end: %s" % stderr_of(full)
    return None


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as src:
        for block in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def config_folder(db, stamp):
    """The folder of a set's --also-copy files."""
    return "config_%s_%s" % (db, stamp)


def walk_error(error):
    raise error


def files_to_copy(source, forbidden):
    """[(file, path inside the copy)] of one --also-copy PATH; Fail when there
    is nothing sure to copy. FORBIDDEN are the backup folders: a PATH that
    holds one would copy the backups into themselves."""
    if not os.path.exists(source):
        raise Fail("--also-copy %s does not exist" % source)
    real = os.path.realpath(source)
    for folder in forbidden:
        inside = os.path.realpath(folder)
        if inside == real or inside.startswith(real.rstrip(os.sep) + os.sep):
            raise Fail("--also-copy %s holds the backup folder %s" % (source, folder))
    name = os.path.basename(os.path.abspath(source)) or "root"
    if os.path.isfile(source):
        return [(source, name)]
    if not os.path.isdir(source):
        raise Fail("--also-copy %s is neither a file nor a folder" % source)
    found = []
    for folder, folders, files in os.walk(source, onerror=walk_error):
        folders.sort()
        for child in folders:
            if os.path.islink(os.path.join(folder, child)):
                raise Fail("--also-copy %s: %s is a link to a folder, which is not followed; "
                           "name its target with an --also-copy of its own"
                           % (source, os.path.join(folder, child)))
        for child in sorted(files):
            path = os.path.join(folder, child)
            if not os.path.isfile(path):
                raise Fail("--also-copy %s: %s cannot be read as a file (a broken link?)"
                           % (source, path))
            found.append((path, os.path.join(name, os.path.relpath(path, source))))
    if not found:
        raise Fail("--also-copy %s is a folder with no file in it" % source)
    return found


def copy_verified(source, target):
    """Copy SOURCE to TARGET, flushed to the disk, and return the SHA-256 both have."""
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copyfile(source, target)
    fsync_file(target)
    digest = sha256_of(target)
    if digest != sha256_of(source):
        raise Fail("the copy of %s does not match it" % source)
    return digest


def copy_config(sources, staged, forbidden):
    """Copy the --also-copy paths into the folder STAGED; the manifest lines."""
    plan = [files_to_copy(source, forbidden) for source in sources]
    lines = []
    for number, (source, files) in enumerate(zip(sources, plan), 1):
        lines.append("copied_from|%d|%s" % (number, os.path.abspath(source)))
        for path, inside in files:
            relative = "%d/%s" % (number, inside.replace(os.sep, "/"))
            if "\n" in relative or "\r" in relative or "\n" in source:
                raise Fail("--also-copy %s: a file name with a line break cannot be listed"
                           % source)
            digest = copy_verified(path, os.path.join(staged, *relative.split("/")))
            lines.append("copied|%s|%s" % (digest, relative))
    return lines


def copied_files(manifest_text):
    """[(sha256, path in the config folder)] a manifest lists."""
    return [tuple(line.split("|", 2)[1:]) for line in manifest_text.splitlines()
            if line.startswith("copied|")]


def config_problem(folder, listed):
    """Why the files of a set's config folder are not as its manifest lists, or None."""
    for digest, relative in listed:
        path = os.path.join(folder, *relative.split("/"))
        if not os.path.isfile(path):
            return "%s is missing" % path
        if sha256_of(path) != digest:
            return "%s does not have the SHA-256 its manifest lists" % path
    return None


def set_files(directory, db):
    """Backup-set files of `db` in `directory`, as (path, extension) pairs."""
    pattern = re.compile(r"^%s_\d{8}_\d{6}\.(dump|globals\.sql|manifest)$" % re.escape(db))
    found = []
    for name in sorted(os.listdir(directory)):
        match = pattern.match(name)
        if match:
            found.append((os.path.join(directory, name), match.group(1)))
    return found


def stamp_of(path, db):
    """The <YYYYmmdd_HHMMSS> of a set file's name."""
    return os.path.basename(path)[len(db) + 1:].split(".", 1)[0]


def complete_stamps(directory, db):
    """The stamps of the sets in DIRECTORY that have their .dump (the file
    moved into place last), oldest first."""
    return sorted(stamp_of(path, db) for path, ext in set_files(directory, db) if ext == "dump")


def read_manifest(path):
    """The manifest at PATH as text, or None when there is none."""
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as src:
            return src.read()
    except FileNotFoundError:
        return None


def manifest_values(text, prefix):
    """{name: value} of the manifest lines `<prefix><name>|<value>`."""
    found = {}
    for line in text.splitlines():
        if line.startswith(prefix) and "|" in line[len(prefix):]:
            name, value = line[len(prefix):].split("|", 1)
            found[name] = value
    return found


def manifest_list(text, key):
    """The values of the manifest lines `<key>|<value>`, in order."""
    return [line[len(key) + 1:] for line in text.splitlines() if line.startswith(key + "|")]


def listed_digests(manifest_text):
    """{file name: sha256} of the set files a manifest lists."""
    found = {}
    for value in manifest_list(manifest_text, "sha256"):
        digest, _sep, name = value.partition("|")
        if re.fullmatch(r"[0-9a-f]{64}", digest) and name:
            found[name] = digest
    return found


def digest_problem(directory, base, manifest_text, required):
    """Why the .dump and .globals.sql of the set BASE in DIRECTORY are not the
    files its manifest lists, or None. (None, False) when the manifest lists
    no SHA-256 (a set of an earlier backup_lab) and REQUIRED is false.
    Returns (problem, whether the files were compared)."""
    listed = listed_digests(manifest_text)
    names = ["%s.%s" % (base, ext) for ext in ("dump", "globals.sql")]
    if not any(name in listed for name in names):
        if required:
            return ("the manifest of %s lists no SHA-256 (a set made by an earlier "
                    "backup_lab.py), so its files cannot be compared" % base), False
        return None, False
    for name in names:
        path = os.path.join(directory, name)
        if name not in listed:
            return "the manifest lists no SHA-256 for %s" % name, True
        if not os.path.isfile(path):
            return "%s is missing" % path, True
        if sha256_of(path) != listed[name]:
            return "%s does not have the SHA-256 its manifest lists" % path, True
    return None, True


def code_identity():
    """Manifest lines saying which code made the set: the repository's VERSION
    and, where this is a git checkout, the commit checked out. Read from the
    files; nothing is run. What cannot be read is left out."""
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
    lines = []
    try:
        with open(os.path.join(root, "VERSION"), encoding="ascii") as src:
            version = src.read().strip()
        if re.fullmatch(r"[0-9]{2}[A-Z]", version):
            lines.append("code_version|" + version)
    except (OSError, ValueError):
        pass
    try:
        git = os.path.join(root, ".git")
        if os.path.isfile(git):                   # a worktree: "gitdir: <path>"
            with open(git, encoding="utf-8") as src:
                pointer = src.read().strip()
            if pointer.startswith("gitdir:"):
                git = os.path.normpath(os.path.join(root, pointer[len("gitdir:"):].strip()))
        with open(os.path.join(git, "HEAD"), encoding="utf-8") as src:
            head = src.read().strip()
        commit = None
        if head.startswith("ref:"):
            ref = head[len("ref:"):].strip()
            common = git
            try:
                with open(os.path.join(git, "commondir"), encoding="utf-8") as src:
                    common = os.path.normpath(os.path.join(git, src.read().strip()))
            except OSError:
                pass
            for folder in (git, common):
                try:
                    with open(os.path.join(folder, *ref.split("/")), encoding="utf-8") as src:
                        commit = src.read().strip()
                    break
                except OSError:
                    continue
            if commit is None:
                with open(os.path.join(common, "packed-refs"), encoding="utf-8") as src:
                    for line in src:
                        parts = line.split()
                        if len(parts) == 2 and parts[1] == ref:
                            commit = parts[0]
        else:
            commit = head
        if commit and re.fullmatch(r"[0-9a-f]{40}([0-9a-f]{24})?", commit):
            lines.append("code_commit|" + commit)
    except (OSError, ValueError):
        pass
    return lines


def utc_text(seconds=None):
    """A time (seconds since the epoch; now when None) as UTC ISO 8601 text."""
    moment = (datetime.datetime.now(datetime.timezone.utc) if seconds is None else
              datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc))
    return moment.isoformat(timespec="seconds")


def kept_sets(directory, db, limit=200):
    """What DIRECTORY holds, for the detail file: the newest LIMIT sets, newest
    first, each {set, dump_bytes, modified_at}; and how many there are."""
    stamps = complete_stamps(directory, db)
    listed = []
    for stamp in reversed(stamps[-limit:]):
        path = os.path.join(directory, "%s_%s.dump" % (db, stamp))
        try:
            st = os.stat(path)
        except OSError:
            continue
        listed.append({"set": "%s_%s" % (db, stamp), "dump_bytes": st.st_size,
                       "modified_at": utc_text(st.st_mtime)})
    return listed, len(stamps)


def newest_recent(directory, db, hours):
    """The newest .dump of DIRECTORY no older than HOURS, or None."""
    newest = None
    cutoff = time.time() - hours * 3600
    for path, ext in set_files(directory, db):
        if ext == "dump" and os.path.getmtime(path) >= cutoff:
            newest = path                      # names sort by time stamp
    return newest


def check(pg, args, run=None):
    directory, db = args.backup_dir, args.dbname
    newest = newest_recent(directory, db, args.check)
    if newest is None:
        raise Fail("no %s_*.dump newer than %d h in %s" % (db, args.check, directory))
    base = os.path.basename(newest)[:-len(".dump")]
    globals_file = newest[:-len("dump")] + "globals.sql"
    if not os.path.isfile(globals_file) or os.path.getsize(globals_file) == 0:
        raise Fail("%s is missing or empty" % globals_file)
    manifest_file = newest[:-len("dump")] + "manifest"
    manifest = read_manifest(manifest_file)
    if manifest is None:
        raise Fail("%s is missing" % manifest_file)
    problem, compared = digest_problem(directory, base, manifest, args.digest_only)
    if problem:
        raise Fail("the set %s is not as the backup left it: %s" % (base, problem))
    if not args.digest_only:
        problem = dump_problem(pg, newest)
        if problem:
            raise Fail("%s is not a readable CarasLabDB dump: %s" % (newest, problem))
    listed = copied_files(manifest)
    stamp = stamp_of(newest, db)
    problem = config_problem(os.path.join(directory, config_folder(db, stamp)), listed)
    if problem:
        raise Fail("the files copied with %s are not as they were: %s" % (newest, problem))
    how = []
    if compared:
        how.append("its .dump and .globals.sql have the SHA-256 of its manifest")
    if not args.digest_only:
        how.append("read to its end")
    if not compared:
        how.append("with its .globals.sql (its manifest lists no SHA-256)")
    summary = ("%s is %.1f h old (%d bytes), %s"
               % (newest, (time.time() - os.path.getmtime(newest)) / 3600,
                  os.path.getsize(newest), ", ".join(how)))
    if listed:
        summary += " and %d copied file(s), each with its SHA-256" % len(listed)
    if run is not None:
        sets, n_sets = kept_sets(directory, db)
        run.detail = {
            "set": base, "directory": os.path.abspath(directory),
            "dump_bytes": os.path.getsize(newest),
            "modified_at": utc_text(os.path.getmtime(newest)),
            "sha256_compared": compared, "read_to_end": not args.digest_only,
            "copied_files": len(listed), "max_age_hours": args.check,
            "n_sets": n_sets, "sets": sets,
        }
    return "%s is recent and readable" % newest, summary


def month_index(stamp):
    return int(stamp[:4]) * 12 + int(stamp[4:6]) - 1


def monthly_stamps(stamps, keep_monthly, today=None):
    """The stamps the monthly rule keeps: of each of the last KEEP_MONTHLY
    calendar months (this one included), the first set there is."""
    today = today or datetime.date.today()
    this_month = today.year * 12 + today.month - 1
    first = {}
    for stamp in sorted(stamps):
        month = month_index(stamp)
        if this_month - keep_monthly < month <= this_month:
            first.setdefault(month, stamp)
    return set(first.values())


def prune(directory, db, keep_days, keep_monthly=0):
    """Remove backup sets older than keep_days (their config folders with
    them), except the first set of each of the last keep_monthly months, and
    abandoned work directories."""
    removed, pruned = [], set()
    cutoff = time.time() - keep_days * 86400
    monthly = monthly_stamps(complete_stamps(directory, db), keep_monthly)
    for path, _ext in set_files(directory, db):
        if os.path.getmtime(path) < cutoff and stamp_of(path, db) not in monthly:
            os.remove(path)
            removed.append(os.path.basename(path))
            pruned.add(stamp_of(path, db))
    pattern = re.compile(r"^config_%s_(\d{8}_\d{6})$" % re.escape(db))
    for name in os.listdir(directory):
        path = os.path.join(directory, name)
        match = pattern.match(name)
        if match and os.path.isdir(path):
            # With its set; one left without a set (a run that stopped) by age.
            stamp = match.group(1)
            if stamp in pruned or (os.path.getmtime(path) < cutoff and not os.path.exists(
                    os.path.join(directory, "%s_%s.dump" % (db, stamp)))):
                shutil.rmtree(path)
                removed.append(name)
        elif (name.startswith(".backup_lab.") and os.path.isdir(path)
                and os.path.getmtime(path) < time.time() - 86400):
            shutil.rmtree(path, ignore_errors=True)
    return removed


def fsync_file(path):
    """Flush the file at PATH to the disk (it is opened for writing: Windows
    refuses to sync a file opened read-only)."""
    with open(path, "r+b") as handle:
        handle.flush()
        os.fsync(handle.fileno())


def fsync_directory(path):
    """Flush a folder's entries (a rename) to the disk, where the platform allows."""
    if os.name == "nt":
        return                    # Windows cannot open a directory to sync it
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def reference_set(directory, db, before_stamp):
    """(base name, manifest text) of the newest set of DIRECTORY older than
    BEFORE_STAMP that a new set's row counts are compared with: one whose
    manifest does not say that it has fewer rows itself (fewer_rows|...; a
    set made with --accept-fewer-rows says fewer_rows_accepted|... and is
    compared with). (None, None) when there is none."""
    for stamp in reversed(complete_stamps(directory, db)):
        if stamp >= before_stamp:
            continue
        text = read_manifest(os.path.join(directory, "%s_%s.manifest" % (db, stamp)))
        if text is None or manifest_list(text, "fewer_rows"):
            continue
        return "%s_%s" % (db, stamp), text
    return None, None


def fewer_rows(manifest, reference):
    """[(table, rows in REFERENCE, rows in MANIFEST)] of the append-only
    tables of MANIFEST that have fewer rows than in REFERENCE (both manifest
    texts)."""
    now, before = manifest_values(manifest, "rows."), manifest_values(reference, "rows.")
    found = []
    for table in manifest_list(manifest, "append_only"):
        try:
            had, has = int(before[table]), int(now[table])
        except (KeyError, ValueError):
            continue                  # a table one of the two sets does not have
        if has < had:
            found.append((table, had, has))
    return found


def backup(pg, args, run=None):
    directory, db = args.backup_dir, args.dbname
    if not os.access(directory, os.W_OK):
        raise Fail("backup directory %s is not writable by this account" % directory)
    if args.copy_to and not (os.path.isdir(args.copy_to) and os.access(args.copy_to, os.W_OK)):
        raise Fail("copy directory %s is missing or not writable" % args.copy_to)

    forbidden = [directory] + ([args.copy_to] if args.copy_to else [])
    for source in args.also_copy:
        files_to_copy(source, forbidden)        # fail before the dump, not after it

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    base = "%s_%s" % (db, stamp)
    config_name = config_folder(db, stamp)
    work = tempfile.mkdtemp(prefix=".backup_lab.", dir=directory)
    copy_work = None
    try:
        staged = {ext: os.path.join(work, "%s.%s" % (base, ext)) for ext in SET_EXTENSIONS}

        # 1. A snapshot, exported by a transaction that stays open until the
        #    dump and the manifest have both been taken in it.
        psql_args = ["-X", "-At", "-q", "-w", "-v", "ON_ERROR_STOP=1", "-d", db]
        holder = pg.start("psql", psql_args)
        try:
            try:
                holder.stdin.write(EXPORT_SNAPSHOT_SQL.encode("utf-8"))
                holder.stdin.flush()
            except OSError:
                pass              # psql has stopped; its stderr says why
            snapshot = holder.stdout.readline().decode("utf-8").rstrip("\r\n")
            if not snapshot:
                _out, err = holder.communicate()
                raise Fail("could not open a transaction on database %s: %s"
                           % (db, err.decode("utf-8", "replace").strip()))
            if not re.fullmatch(r"[0-9A-Fa-f-]+", snapshot):
                raise Fail("could not export a snapshot of %s (got %r)" % (db, snapshot))
            snapshot_at = utc_text()

            # 2. The database, custom format, in that snapshot.
            result = pg.write_archive("pg_dump", ["--format=custom", "--no-password",
                                                  "--snapshot=" + snapshot,
                                                  "--dbname=" + db], staged["dump"])
            if result.returncode != 0:
                raise Fail("pg_dump of %s failed: %s" % (db, stderr_of(result)))
            if not os.path.isfile(staged["dump"]) or os.path.getsize(staged["dump"]) == 0:
                raise Fail("pg_dump of %s produced an empty file" % db)
            fsync_file(staged["dump"])    # on the disk before it is read back and moved in

            # 3. Manifest, in the same snapshot: the rows the dump holds.
            result = pg.run("psql", psql_args + ["-v", "snapshot=" + snapshot],
                            input=SNAPSHOT_MANIFEST_SQL.encode("utf-8"),
                            stdout=subprocess.PIPE)
            if result.returncode != 0:
                raise Fail("could not read database %s in the dump's snapshot (is it a "
                           "CarasLabDB database, and may this login read it?): %s"
                           % (db, stderr_of(result)))
            manifest = result.stdout.decode("utf-8").replace("\r\n", "\n")
            if not re.match(r"schema_version\|\d+\n", manifest):
                raise Fail("manifest for %s has no schema version" % db)
            counted = re.findall(r"(?m)^rows\.[^|\n]+\|(\d+)$", manifest)
            digested = re.findall(r"(?m)^digest\.[^|\n]+\|\d+\.\d+$", manifest)
            if len(digested) != len(counted):
                raise Fail("manifest for %s has %d row counts and %d content digests"
                           % (db, len(counted), len(digested)))
            schema_version = manifest.split("\n", 1)[0].split("|", 1)[1]
        finally:
            # The snapshot is no longer needed.
            if holder.returncode is None:
                try:
                    holder.communicate(b"COMMIT;\n", timeout=60)
                except subprocess.TimeoutExpired:
                    holder.kill()
                    holder.communicate()

        # 4. Read it back, to its end.
        problem = dump_problem(pg, staged["dump"])
        if problem:
            raise Fail("the new dump is not a readable CarasLabDB dump: %s" % problem)

        # 5. Roles, password hashes and memberships (cluster-wide, not in pg_dump).
        globals_args = ["--globals-only", "--no-password"]
        if args.no_role_passwords:
            globals_args.append("--no-role-passwords")
        result = pg.write_archive("pg_dumpall", globals_args, staged["globals.sql"])
        if result.returncode != 0:
            raise Fail("pg_dumpall --globals-only failed (it needs a superuser; a login that "
                       "is not one can use --no-role-passwords): %s" % stderr_of(result))
        fsync_file(staged["globals.sql"])
        with open(staged["globals.sql"], "rb") as src:
            roles = src.read()
        if not re.search(rb"(?m)^CREATE ROLE ", roles):
            raise Fail("the roles dump lists no roles")
        if b"database cluster dump complete" not in roles:
            raise Fail("the roles dump is incomplete")

        # 6. What the manifest says besides the rows: when, by which code, the
        #    append-only tables that have fewer rows than in the set before,
        #    the two files' SHA-256 and the --also-copy files.
        lines = ["snapshot_at|" + snapshot_at] + code_identity()
        reference, reference_text = reference_set(directory, db, stamp)
        shrunk = fewer_rows(manifest, reference_text) if reference else []
        accepted = bool(shrunk) and args.accept_fewer_rows
        for table, had, has in shrunk:
            lines.append("%s|%s|%d|%d|%s" % ("fewer_rows_accepted" if accepted else "fewer_rows",
                                             table, had, has, reference))
        dump_digest = sha256_of(staged["dump"])
        lines.append("sha256|%s|%s.dump" % (dump_digest, base))
        lines.append("sha256|%s|%s.globals.sql" % (sha256_of(staged["globals.sql"]), base))
        copied = []
        if args.also_copy:
            staged_config = os.path.join(work, config_name)
            os.mkdir(staged_config)
            config_lines = copy_config(args.also_copy, staged_config, forbidden)
            copied = copied_files("\n".join(config_lines))
            lines += config_lines
        with open(staged["manifest"], "w", encoding="utf-8", errors="surrogateescape",
                  newline="\n") as out:
            out.write(manifest + "\n".join(lines) + "\n")
            out.flush()
            os.fsync(out.fileno())

        # 7. In place.
        final = {ext: os.path.join(directory, "%s.%s" % (base, ext)) for ext in SET_EXTENSIONS}
        if args.also_copy:        # before the dump, which marks the set complete
            os.rename(staged_config, os.path.join(directory, config_name))
        for ext in SET_EXTENSIONS:
            os.replace(staged[ext], final[ext])
        fsync_directory(directory)

        # 8. Second copy on other storage, verified byte for byte.
        if args.copy_to:
            copy_work = tempfile.mkdtemp(prefix=".backup_lab.", dir=args.copy_to)
            for ext in SET_EXTENSIONS:
                staged_copy = os.path.join(copy_work, os.path.basename(final[ext]))
                shutil.copyfile(final[ext], staged_copy)
                fsync_file(staged_copy)   # on the disk, not only in the cache, before comparing
                if not filecmp.cmp(final[ext], staged_copy, shallow=False):
                    raise Fail("copy of %s to %s does not match"
                               % (os.path.basename(final[ext]), args.copy_to))
            if args.also_copy:
                for digest, relative in copied:
                    parts = relative.split("/")
                    copy_verified(os.path.join(directory, config_name, *parts),
                                  os.path.join(copy_work, config_name, *parts))
                os.rename(os.path.join(copy_work, config_name),
                          os.path.join(args.copy_to, config_name))
            for ext in SET_EXTENSIONS:
                name = os.path.basename(final[ext])
                os.replace(os.path.join(copy_work, name), os.path.join(args.copy_to, name))
            fsync_directory(args.copy_to)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if copy_work:
            shutil.rmtree(copy_work, ignore_errors=True)

    rows = sum(int(n) for n in counted)
    facts = {
        "set": base, "directory": os.path.abspath(directory), "snapshot_at": snapshot_at,
        "dump_bytes": os.path.getsize(final["dump"]), "dump_sha256": dump_digest,
        "rows": rows, "tables": len(counted), "schema_version": schema_version,
        "code_version": None, "code_commit": None,
        "read_back": True, "content_digests": len(digested), "copied_files": len(copied),
        "copy_to": os.path.abspath(args.copy_to) if args.copy_to else None,
        "copy_verified": True if args.copy_to else None,
        "keep_days": args.keep_days, "keep_monthly": args.keep_monthly,
        "compared_with": reference,
        "fewer_rows": [{"table": t, "before": had, "now": has} for t, had, has in shrunk],
        "fewer_rows_accepted": accepted, "pruned": 0,
    }
    for line in lines:
        key, _sep, value = line.partition("|")
        if key in ("code_version", "code_commit"):
            facts[key] = value

    def note_sets():
        facts["sets"], facts["n_sets"] = kept_sets(directory, db)
        if run is not None:
            run.detail = facts

    # 9. An append-only table with fewer rows: the set stays, and so does
    #    every older one.
    told = ", ".join("lab.%s %d -> %d" % row for row in shrunk)
    if shrunk and not accepted:
        note_sets()
        raise Fail("%s was written%s, but nothing was pruned: append-only tables have fewer "
                   "rows than in %s (%s). They only grow, so the database has lost rows; "
                   "keep the older sets and find out why. After a restore to an earlier "
                   "moment, run once with --accept-fewer-rows"
                   % (final["dump"], " and copied to %s" % args.copy_to if args.copy_to else "",
                      reference, told))

    # 10. Prune, only now that a verified new set exists.
    removed = prune(directory, db, args.keep_days, args.keep_monthly)
    if args.copy_to:
        prune(args.copy_to, db, args.keep_days, args.keep_monthly)
    facts["pruned"] = len(removed)
    note_sets()
    message = "%s (%d bytes), with .globals.sql and .manifest" % (
        final["dump"], os.path.getsize(final["dump"]))
    summary = ("%s, %d bytes, %d rows in %d lab tables, schema version %s, read back to "
               "its end" % (final["dump"], os.path.getsize(final["dump"]),
                            rows, len(counted), schema_version))
    if args.also_copy:
        message += "; %d file(s) copied into %s" % (len(copied), config_name)
        summary += "; %d file(s) copied into %s" % (len(copied), config_name)
    if args.copy_to:
        message += "; copied to %s" % args.copy_to
        summary += "; copied to %s and verified" % args.copy_to
    if accepted:
        message += "; fewer rows than in %s, accepted (%s)" % (reference, told)
        summary += "; fewer rows than in %s, accepted (%s)" % (reference, told)
    if removed:
        message += "; pruned %d old file(s)" % len(removed)
        summary += "; pruned %d old file(s)" % len(removed)
    return message, summary


def copy_keeping_time(source, target):
    """Copy SOURCE to the new file TARGET, flushed to the disk, with SOURCE's
    modification time (a set's age is its dump's); the SHA-256 of the copy."""
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copyfile(source, target)
    fsync_file(target)
    st = os.stat(source)
    os.utime(target, (st.st_atime, st.st_mtime))
    return sha256_of(target)


def pull(args, run=None):
    """--pull-from: copy the source's new sets here, each compared with the
    SHA-256 of its manifest; never replace or remove one because of the
    source."""
    source, directory, db = args.pull_from, args.backup_dir, args.dbname
    if not os.path.isdir(source):
        raise Fail("the source folder %s does not exist or cannot be reached" % source)
    if not os.access(directory, os.W_OK):
        raise Fail("backup directory %s is not writable by this account" % directory)
    if os.path.realpath(source) == os.path.realpath(directory):
        raise Fail("--pull-from %s is the backup directory itself" % source)
    cutoff = time.time() - args.keep_days * 86400
    here = set(complete_stamps(directory, db))
    pulled, problems = [], []
    for stamp in complete_stamps(source, db):
        base = "%s_%s" % (db, stamp)
        names = {ext: "%s.%s" % (base, ext) for ext in SET_EXTENSIONS}
        try:
            theirs = read_manifest(os.path.join(source, names["manifest"]))
            if stamp in here:
                # Pulled before. The source's set must still be that one.
                mine = read_manifest(os.path.join(directory, names["manifest"]))
                if theirs != mine:
                    problems.append("the set %s of %s is no longer the one pulled from it "
                                    "(its manifest differs or is gone); the copy here is kept "
                                    "as it was" % (base, source))
                continue
            if os.path.getmtime(os.path.join(source, names["dump"])) < cutoff:
                continue              # older than this folder keeps
            if theirs is None:
                problems.append("%s has no manifest in %s" % (base, source))
                continue
            listed = listed_digests(theirs)
            if names["dump"] not in listed or names["globals.sql"] not in listed:
                problems.append("the manifest of %s lists no SHA-256 for its files (a set made "
                                "by an earlier backup_lab.py): it cannot be compared, and was "
                                "not pulled" % base)
                continue
            work = tempfile.mkdtemp(prefix=".backup_lab.", dir=directory)
            try:
                for ext in ("globals.sql", "dump"):
                    digest = copy_keeping_time(os.path.join(source, names[ext]),
                                               os.path.join(work, names[ext]))
                    if digest != listed[names[ext]]:
                        raise Fail("%s of %s does not have the SHA-256 its manifest lists"
                                   % (names[ext], source))
                config_name = config_folder(db, stamp)
                files = copied_files(theirs)
                for digest, relative in files:
                    parts = relative.split("/")
                    if any(part in ("", ".", "..") for part in parts):
                        raise Fail("the manifest of %s lists the path %r" % (base, relative))
                    got = copy_keeping_time(os.path.join(source, config_name, *parts),
                                            os.path.join(work, config_name, *parts))
                    if got != digest:
                        raise Fail("%s/%s of %s does not have the SHA-256 its manifest lists"
                                   % (config_name, relative, source))
                with open(os.path.join(work, names["manifest"]), "w", encoding="utf-8",
                          errors="surrogateescape", newline="\n") as out:
                    out.write(theirs)
                    out.flush()
                    os.fsync(out.fileno())
                if files:             # before the dump, which marks the set complete
                    os.rename(os.path.join(work, config_name),
                              os.path.join(directory, config_name))
                for ext in SET_EXTENSIONS:
                    os.replace(os.path.join(work, names[ext]),
                               os.path.join(directory, names[ext]))
                fsync_directory(directory)
                pulled.append(base)
            finally:
                shutil.rmtree(work, ignore_errors=True)
        except (Fail, OSError) as failure:
            problems.append("%s was not pulled: %s" % (base, failure))

    newest = newest_recent(directory, db, args.pull_max_age)
    if newest is None:
        problems.append("no %s_*.dump newer than %d h in %s after the pull"
                        % (db, args.pull_max_age, directory))
    removed = []
    if not problems:
        removed = prune(directory, db, args.keep_days, args.keep_monthly)
    sets, n_sets = kept_sets(directory, db)
    if run is not None:
        run.detail = {
            "source": os.path.abspath(source), "directory": os.path.abspath(directory),
            "pulled": pulled, "set": sets[0]["set"] if sets else None,
            "keep_days": args.keep_days, "keep_monthly": args.keep_monthly,
            "pruned": len(removed), "n_sets": n_sets, "sets": sets, "problems": problems,
        }
    if problems:
        raise Fail("; ".join(problems) + ("; pulled %s" % ", ".join(pulled) if pulled else "")
                   + "; nothing was pruned")
    message = ("%d new set(s) pulled from %s into %s, each with the SHA-256 of its manifest; "
               "%d set(s) here, the newest %s" % (len(pulled), source, directory, n_sets,
                                                 os.path.basename(newest)))
    if removed:
        message += "; pruned %d old file(s)" % len(removed)
    return message, message


def log_line(path, text):
    if not path:
        return
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(path, "a", encoding="utf-8") as out:
        out.write("%s %s\n" % (stamp, text))


def task_of(given):
    """The status task the arguments GIVEN name, before they are parsed."""
    def has(option):
        return any(a == option or a.startswith(option + "=") for a in given)
    if has("--pull-from"):
        return "backup_pull"
    if has("--check"):
        return "backup_copy_check" if has("--second-copy") else "backup_check"
    return "backup"


def main(argv=None):
    """Run the tool; returns its exit code."""
    given = sys.argv[1:] if argv is None else list(argv)
    # The task is known for certain once the arguments are read; a usage
    # error before that is recorded under the task the arguments name.
    return task_status.run_task(task_of(given), _main, given)


def _main(run, argv):
    parser = argparse.ArgumentParser(
        prog=PROG, description="Back up the CarasLabDB database and its roles.",
        epilog="See the module docstring (top of this file) for details.", allow_abbrev=False)
    parser.add_argument("backup_dir", metavar="BACKUP_DIR")
    parser.add_argument("-d", "--dbname", default=os.environ.get("PGDATABASE") or "lab",
                        help="database to dump (default: $PGDATABASE, else lab)")
    parser.add_argument("-k", "--keep-days", type=int, default=30,
                        help="prune sets older than this many days (default 30)")
    parser.add_argument("--keep-monthly", type=int, default=12, metavar="N",
                        help="but keep the first set of each of the last N months "
                             "(default 12; 0: none)")
    parser.add_argument("-c", "--copy-to", metavar="DIR",
                        help="also copy the new set to DIR (other storage) and verify it")
    parser.add_argument("--also-copy", action="append", default=[], metavar="PATH",
                        help="a file or folder the server's rebuild needs, copied into the "
                             "set's config folder (repeatable; secrets are copied as they are)")
    parser.add_argument("--no-role-passwords", action="store_true",
                        help="dump roles without password hashes (for a non-superuser)")
    parser.add_argument("--accept-fewer-rows", action="store_true",
                        help="for one run by hand after a restore to an earlier moment: an "
                             "append-only table with fewer rows than in the set before does "
                             "not fail the backup")
    parser.add_argument("--check", type=int, metavar="HOURS",
                        help="take no backup; succeed only if BACKUP_DIR holds a readable "
                             "dump newer than HOURS hours")
    parser.add_argument("--second-copy", action="store_true",
                        help="with --check: BACKUP_DIR is the copy on other storage (the "
                             "status file is backup_copy_check.json)")
    parser.add_argument("--digest-only", action="store_true",
                        help="with --check: compare the SHA-256 of the manifest and do not "
                             "run pg_restore (a computer without the PostgreSQL programs)")
    parser.add_argument("--pull-from", metavar="SOURCE_DIR",
                        help="take no backup; copy the sets of SOURCE_DIR (the server's "
                             "backup folder) that BACKUP_DIR lacks, each compared with the "
                             "SHA-256 of its manifest")
    parser.add_argument("--pull-max-age", type=int, default=26, metavar="HOURS",
                        help="with --pull-from: fail when the newest set here is older "
                             "(default 26)")
    parser.add_argument("--pg-bin", metavar="DIR",
                        help="directory holding psql, pg_dump, pg_dumpall, pg_restore")
    parser.add_argument("--pg-exec", metavar="CMD",
                        help="command put in front of every PostgreSQL program, "
                             "e.g. 'docker exec -i -e PGUSER=postgres <container>'")
    parser.add_argument("-U", "--username", help="database login (default: $PGUSER)")
    parser.add_argument("--host", help="database host (default: $PGHOST)")
    parser.add_argument("--port", help="database port (default: $PGPORT)")
    parser.add_argument("--log-file", metavar="FILE",
                        help="append one line per run (OK or ERROR) to FILE")
    task_status.add_arguments(parser)
    args = run.parse_args(parser, argv)
    run.task = ("backup_pull" if args.pull_from is not None else
                "backup" if args.check is None else
                "backup_copy_check" if args.second_copy else "backup_check")

    if args.keep_days < 1:
        parser.error("--keep-days must be at least 1")
    if args.keep_monthly < 0:
        parser.error("--keep-monthly must be 0 or more")
    if not re.match(r"^[A-Za-z0-9_.-]+$", args.dbname):
        parser.error("database name %r cannot be used in a file name" % args.dbname)
    if args.check is not None and args.check < 1:
        parser.error("--check needs a positive number of hours")
    if args.pull_max_age < 1:
        parser.error("--pull-max-age needs a positive number of hours")
    if args.check is not None and args.pull_from is not None:
        parser.error("--check and --pull-from are two runs")
    if (args.second_copy or args.digest_only) and args.check is None:
        parser.error("--second-copy and --digest-only go with --check")
    if args.pull_from is not None and (args.copy_to or args.also_copy):
        parser.error("--pull-from takes no backup: --copy-to and --also-copy do not apply")

    os.umask(0o077)
    try:
        if not os.path.isdir(args.backup_dir):
            raise Fail("backup directory %s does not exist" % args.backup_dir)
        pg = Pg(args)
        if args.pull_from is not None:
            message, run.summary = pull(args, run)
        elif args.check is not None:
            message, run.summary = check(pg, args, run)
        else:
            message, run.summary = backup(pg, args, run)
    except (Fail, OSError) as failure:
        print("%s: ERROR: %s" % (PROG, failure), file=sys.stderr)
        run.summary = "ERROR: %s" % failure
        log_line(args.log_file, "ERROR %s" % failure)
        return 1
    print("%s: OK: %s" % (PROG, message))
    log_line(args.log_file, "OK %s" % message)
    return 0


if __name__ == "__main__":
    sys.exit(main())

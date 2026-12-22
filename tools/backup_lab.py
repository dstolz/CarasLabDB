#!/usr/bin/env python3
"""Logical backup of the CarasLabDB database and its roles.

Writes three files to BACKUP_DIR, all named <db>_<YYYYmmdd_HHMMSS>:

    .dump         pg_dump, custom format, of the database
    .globals.sql  pg_dumpall --globals-only: every role, its password hash and
                  its group memberships. Without it a restore on a new server
                  has data but no logins and no privileges.
    .manifest     schema version and row count of every lab table, read in the
                  snapshot the dump is taken in (pg_dump --snapshot), so it
                  counts exactly the rows the dump holds; restore_lab.py
                  compares against it.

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
like a backup; --check reads the newest dump back the same way and compares
each file --also-copy put in that set with its SHA-256. Older sets
are pruned only after a new one is in place (and copied, with --copy-to).
Any failure exits non-zero with a message on stderr, and on the last line of
--log-file if one is given.

    python tools/backup_lab.py [options] BACKUP_DIR
    python tools/backup_lab.py --check HOURS [options] BACKUP_DIR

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

--status-dir DIR writes DIR/backup.json (DIR/backup_check.json for --check)
when the run ends, whatever the outcome, for the dashboard: see
tools/task_status.py.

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

# Schema version and exact row counts of every lab table, in one snapshot.
# restore_lab.py runs the same statement (MANIFEST_SQL) against the restored
# database.
MANIFEST_QUERIES = """\
SELECT 'schema_version|' || max(version) FROM lab.schema_version;
SELECT format('SELECT %L || count(*) FROM %I.%I',
              'rows.' || c.relname || '|', n.nspname, c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'lab' AND c.relkind = 'r'
ORDER BY c.relname \\gexec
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


def check(pg, args):
    newest = None
    cutoff = time.time() - args.check * 3600
    for path, ext in set_files(args.backup_dir, args.dbname):
        if ext == "dump" and os.path.getmtime(path) >= cutoff:
            newest = path                      # names sort by time stamp
    if newest is None:
        raise Fail("no %s_*.dump newer than %d h in %s"
                   % (args.dbname, args.check, args.backup_dir))
    problem = dump_problem(pg, newest)
    if problem:
        raise Fail("%s is not a readable CarasLabDB dump: %s" % (newest, problem))
    globals_file = newest[:-len("dump")] + "globals.sql"
    if not os.path.isfile(globals_file) or os.path.getsize(globals_file) == 0:
        raise Fail("%s is missing or empty" % globals_file)
    manifest_file = newest[:-len("dump")] + "manifest"
    if not os.path.isfile(manifest_file):
        raise Fail("%s is missing" % manifest_file)
    with open(manifest_file, encoding="utf-8", errors="surrogateescape") as src:
        listed = copied_files(src.read())
    stamp = os.path.basename(newest)[len(args.dbname) + 1:-len(".dump")]
    problem = config_problem(os.path.join(args.backup_dir, config_folder(args.dbname, stamp)),
                             listed)
    if problem:
        raise Fail("the files copied with %s are not as they were: %s" % (newest, problem))
    summary = ("%s is %.1f h old (%d bytes), read to its end, with its .globals.sql"
               % (newest, (time.time() - os.path.getmtime(newest)) / 3600,
                  os.path.getsize(newest)))
    if listed:
        summary += " and %d copied file(s), each with its SHA-256" % len(listed)
    return "%s is recent and readable" % newest, summary


def prune(directory, db, keep_days):
    """Remove backup sets older than keep_days (their config folders with
    them), and abandoned work directories."""
    removed, pruned = [], set()
    cutoff = time.time() - keep_days * 86400
    for path, _ext in set_files(directory, db):
        if os.path.getmtime(path) < cutoff:
            os.remove(path)
            removed.append(os.path.basename(path))
            pruned.add(os.path.basename(path)[len(db) + 1:].split(".", 1)[0])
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


def backup(pg, args):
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
            schema_version = manifest.split("\n", 1)[0].split("|", 1)[1]
            with open(staged["manifest"], "w", encoding="utf-8", newline="\n") as out:
                out.write(manifest)
                out.flush()
                os.fsync(out.fileno())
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

        # 6. The --also-copy files, listed in the manifest.
        copied = []
        if args.also_copy:
            staged_config = os.path.join(work, config_name)
            os.mkdir(staged_config)
            lines = copy_config(args.also_copy, staged_config, forbidden)
            copied = copied_files("\n".join(lines))
            with open(staged["manifest"], "a", encoding="utf-8", errors="surrogateescape",
                      newline="\n") as out:
                out.write("\n".join(lines) + "\n")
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

    # 9. Prune, only now that a verified new set exists.
    removed = prune(directory, db, args.keep_days)
    if args.copy_to:
        prune(args.copy_to, db, args.keep_days)
    message = "%s (%d bytes), with .globals.sql and .manifest" % (
        final["dump"], os.path.getsize(final["dump"]))
    summary = ("%s, %d bytes, %d rows in %d lab tables, schema version %s, read back to "
               "its end" % (final["dump"], os.path.getsize(final["dump"]),
                            sum(int(n) for n in counted), len(counted), schema_version))
    if args.also_copy:
        message += "; %d file(s) copied into %s" % (len(copied), config_name)
        summary += "; %d file(s) copied into %s" % (len(copied), config_name)
    if args.copy_to:
        message += "; copied to %s" % args.copy_to
        summary += "; copied to %s and verified" % args.copy_to
    if removed:
        message += "; pruned %d old file(s)" % len(removed)
        summary += "; pruned %d old file(s)" % len(removed)
    return message, summary


def log_line(path, text):
    if not path:
        return
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(path, "a", encoding="utf-8") as out:
        out.write("%s %s\n" % (stamp, text))


def main(argv=None):
    """Run the tool; returns its exit code."""
    given = sys.argv[1:] if argv is None else list(argv)
    # The task is known for certain once the arguments are read; a usage
    # error before that is recorded under the task the arguments name.
    first = "backup_check" if any(a == "--check" or a.startswith("--check=")
                                  for a in given) else "backup"
    return task_status.run_task(first, _main, given)


def _main(run, argv):
    parser = argparse.ArgumentParser(
        prog=PROG, description="Back up the CarasLabDB database and its roles.",
        epilog="See the module docstring (top of this file) for details.")
    parser.add_argument("backup_dir", metavar="BACKUP_DIR")
    parser.add_argument("-d", "--dbname", default=os.environ.get("PGDATABASE") or "lab",
                        help="database to dump (default: $PGDATABASE, else lab)")
    parser.add_argument("-k", "--keep-days", type=int, default=30,
                        help="prune sets older than this many days (default 30)")
    parser.add_argument("-c", "--copy-to", metavar="DIR",
                        help="also copy the new set to DIR (other storage) and verify it")
    parser.add_argument("--also-copy", action="append", default=[], metavar="PATH",
                        help="a file or folder the server's rebuild needs, copied into the "
                             "set's config folder (repeatable; secrets are copied as they are)")
    parser.add_argument("--no-role-passwords", action="store_true",
                        help="dump roles without password hashes (for a non-superuser)")
    parser.add_argument("--check", type=int, metavar="HOURS",
                        help="take no backup; succeed only if BACKUP_DIR holds a readable "
                             "dump newer than HOURS hours")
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
    run.task = "backup_check" if args.check is not None else "backup"

    if args.keep_days < 1:
        parser.error("--keep-days must be at least 1")
    if not re.match(r"^[A-Za-z0-9_.-]+$", args.dbname):
        parser.error("database name %r cannot be used in a file name" % args.dbname)
    if args.check is not None and args.check < 1:
        parser.error("--check needs a positive number of hours")

    os.umask(0o077)
    try:
        if not os.path.isdir(args.backup_dir):
            raise Fail("backup directory %s does not exist" % args.backup_dir)
        pg = Pg(args)
        message, run.summary = check(pg, args) if args.check is not None else backup(pg, args)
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

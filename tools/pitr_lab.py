#!/usr/bin/env python3
"""Point-in-time recovery of the CarasLabDB server: WAL archive, base backups,
and a new data directory recovered to a chosen moment.

backup_lab.py takes one dump a day; what is written between two dumps is in
the server's write-ahead log (WAL) only. With continuous archiving every WAL
segment is copied to an archive folder as soon as it is complete (and at the
latest after archive_timeout), and a base backup (a copy of the whole
cluster) plus the archived WAL after it can be replayed to any moment since
that base backup. A PITR restores a whole cluster, not one database: the
database is then taken out of it with backup_lab.py and restore_lab.py.

    python tools/pitr_lab.py init-archive ARCHIVE_DIR [connection]
    python tools/pitr_lab.py archive-wal ARCHIVE_DIR WAL_PATH WAL_NAME
    python tools/pitr_lab.py restore-wal ARCHIVE_DIR WAL_NAME WAL_PATH
    python tools/pitr_lab.py base-backup BASE_DIR --archive-dir ARCHIVE_DIR [--keep N]
    python tools/pitr_lab.py check BASE_DIR --archive-dir ARCHIVE_DIR
    python tools/pitr_lab.py prepare-restore BASE_DIR TARGET_DIR --archive-dir ARCHIVE_DIR
        (--target-time TIME | --end-of-archive) --new-port PORT

init-archive    Marks an empty folder as the WAL archive of the server it
                connects to (.caraslabdb-wal-archive.json, with the server's
                system identifier) and prints the postgresql.conf lines that
                archive into it, quoted for this machine. The helpers refuse
                a folder without the marker: that is what an unmounted share
                looks like, and a segment must never land on the disk it is
                meant to survive.
archive-wal     The server's archive_command ("%p" "%f"): copies one WAL
                file into the archive (a temporary file, fsync, then placed
                under its name without ever replacing a file). A file already
                there with the same bytes is success (the server retries
                after a crash); one with other bytes is a failure and is
                never overwritten. A segment whose header is not that of the
                segment its name says, or of the system the archive belongs
                to, is refused. Exit 0 archived (or already there); 1 not
                archived, and the server tries again; 2 usage.
restore-wal     The restore_command ("%f" "%p") of a recovering server: copies
                one archived file to where the server asks. Exit 0 restored;
                1 the file is not in the archive (how recovery learns that
                the archive ends there); 126 for anything else (no marker, a
                folder or file that cannot be read, a usage error), which
                PostgreSQL takes as fatal: recovery stops with an error
                rather than ending early as if the archive ended there.
base-backup     pg_basebackup in plain format, with its WAL and a SHA-256
                manifest, into a hidden work folder; pg_verifybackup checks
                every file against the manifest and parses its WAL; the
                folder is then moved into place as BASE_DIR/base_<stamp>
                with backup.json (what was backed up, when by the server's
                clock, from which WAL segment). Once the archive holds the
                segment the backup's WAL ends in (waiting up to
                --archive-wait seconds, default 300; else exit 1 with the
                backup kept and nothing pruned), and only then, base
                backups beyond the newest --keep (default 2) are removed, and
                archived WAL segments older than the oldest kept base
                backup's first segment (pg_archivecleanup's rule: segments
                and .partial files only, history and .backup files stay).
check           For monitoring: archive_mode on, archive_command set,
                archive_timeout on and within --max-wal-wait; the archive
                folder is this server's; no archiving failure since the last
                success; WAL waits no longer than --max-wal-wait minutes
                (default 60) for the archive -- the segment holding the
                newest WAL is archived, or something was archived that
                recently (an idle server legitimately archives nothing);
                the server's last archived file is in the folder; no
                segment is missing from the archive after the oldest base
                backup, and each one there is, by its header, the segment
                its name says, of this server, and whole; the newest base
                backup is complete, no older than --max-base-age hours
                (default 192) and passes pg_verifybackup again. That last
                step reads the whole base backup: --verify-base-every HOURS
                does it only when the last one that passed is older (the
                time is kept in the backup's folder, verified.json), so
                that the check can run every hour; one that failed is
                verified again at every run. Exit 0 healthy; 1 a problem
                (every problem found is listed); 2 usage.
prepare-restore Builds a NEW data directory from a base backup and the
                archive, recovered to --target-time (a time with a UTC
                offset, never guessed) or to the end of the archive: the
                newest base backup that ended before the target is copied
                and the copy checked with pg_verifybackup, then
                recovery.signal and, at the end of postgresql.auto.conf
                (where they win), restore_command, the recovery target,
                recovery_target_action (default pause, so a person checks
                the data before it is promoted), --new-port, listen on
                localhost only, and archive_mode off (the copy never writes
                into the archive). A missing postgresql.conf or pg_hba.conf
                (a Debian cluster keeps them in /etc) is written, local
                connections only. TARGET_DIR must not exist, or be an empty
                folder; nothing is ever written into a non-empty one, and on
                a failure what was written is removed again. It starts
                nothing: it prints the commands. To the end of the archive,
                a segment missing after the base backup is refused (replay
                would stop there silently); to a time, it is reported, and
                PostgreSQL stops with an error if the target lies beyond it.

Run base-backup, check and init-archive as the PostgreSQL superuser (a base
backup needs replication, the checks read settings only a superuser reads),
on the server, like backup_lab.py: the password comes from the password file
or peer authentication, never a prompt. archive-wal and restore-wal are run
by the server, as its own account, and connect to nothing. The PostgreSQL
programs (psql, pg_basebackup, pg_verifybackup and its pg_waldump) come
from --pg-bin or the PATH. There is no --pg-exec: every command works on
files of the cluster (WAL segments, base backups, a data directory), which a
program run in a container would see at other paths; with a server in a
container, run this tool inside the container.

ARCHIVE_DIR and BASE_DIR belong on storage that survives the loss of the
server's disk (off the machine, or at least another disk): a base backup
whose archive was on the lost disk recovers nothing.

--status-dir DIR writes DIR/base_backup.json (base-backup) or
DIR/wal_check.json (check) when the run ends, whatever the outcome, and
beside it <task>.detail.json for the dashboard's Backups page: see
tools/task_status.py. --log-file appends one OK or ERROR line per run.

Exit status (base-backup, check, prepare-restore, init-archive): 0 success;
1 failure; 2 usage error. Standard library only.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import time

import task_status

PROG = "pitr_lab"
CHUNK = 1024 * 1024

MARKER = ".caraslabdb-wal-archive.json"
MARKER_FORMAT = "caraslabdb-wal-archive/1"
BACKUP_FORMAT = "caraslabdb-base-backup/1"
BACKUP_INFO = "backup.json"
VERIFY_INFO = "verified.json"
VERIFY_FORMAT = "caraslabdb-base-verify/1"
BACKUP_NAME = re.compile(r"^base_\d{8}_\d{6}$")
WORK_PREFIX = ".pitr_lab."
# restore-wal: PostgreSQL stops recovery with an error on an exit status
# above 125 (as for "command not found") instead of ending it.
NOT_RESTORABLE = 126

# The file names PostgreSQL archives and asks for.
WAL_FILE = re.compile(r"^(?:[0-9A-F]{24}(?:\.partial|\.[0-9A-F]{8}\.backup)?"
                      r"|[0-9A-F]{8}\.history)$")
SEGMENT = re.compile(r"^[0-9A-F]{24}(?:\.partial)?$")
FULL_SEGMENT = re.compile(r"^[0-9A-F]{24}$")
TEMP_FILE = re.compile(r"^\.(?:[0-9A-F]{8}|[0-9A-F]{24})[.A-Za-z0-9]*\.\d+\.tmp$")
XLP_LONG_HEADER = 0x0002

STATUS_TASKS = {"base-backup": "base_backup", "check": "wal_check"}
UTC = datetime.timezone.utc


class Fail(Exception):
    """A failure to report and exit 1 on."""


# ---------------------------------------------------------------------------
# PostgreSQL programs


class Pg:
    """Runs the PostgreSQL programs, from --pg-bin or the PATH."""

    def __init__(self, args):
        self.pg_bin = getattr(args, "pg_bin", None)
        self.env = dict(os.environ)
        self.env["PGCLIENTENCODING"] = "UTF8"
        for name, value in (("PGUSER", getattr(args, "username", None)),
                            ("PGHOST", getattr(args, "host", None)),
                            ("PGPORT", getattr(args, "port", None))):
            if value:
                self.env[name] = str(value)

    def tool(self, name):
        if self.pg_bin:
            exe = os.path.join(self.pg_bin, name + (".exe" if os.name == "nt" else ""))
            if not os.path.isfile(exe):
                raise Fail("%s not found in --pg-bin %s" % (name, self.pg_bin))
            return exe
        found = shutil.which(name)
        if not found:
            raise Fail("%s is not on the PATH; pass --pg-bin" % name)
        return found

    def run(self, name, args):
        return subprocess.run([self.tool(name)] + list(args), env=self.env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE)

    def query(self, sql, what="a query"):
        """The one JSON value SQL returns, read through psql."""
        result = self.run("psql", ["-X", "-At", "-q", "-w", "-v", "ON_ERROR_STOP=1",
                                   "-d", "postgres", "-c", sql])
        if result.returncode != 0:
            raise Fail("%s failed: %s" % (what, output_of(result)))
        return json.loads(result.stdout.decode("utf-8"))

    def version(self, name):
        result = self.run(name, ["--version"])
        return result.stdout.decode("utf-8", "replace").strip() or name


def output_of(result):
    text = (result.stderr or b"") + (result.stdout or b"")
    return text.decode("utf-8", "replace").strip()


def utc_iso_sql(expression):
    """SQL giving EXPRESSION (a timestamptz) as UTC ISO 8601 text, whatever the
    session's TimeZone."""
    return ("to_char(%s AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"+00:00\"')"
            % expression)


SERVER_FACTS_SQL = """
SELECT json_build_object(
    'system_identifier', (SELECT system_identifier::text FROM pg_control_system()),
    'server_version', current_setting('server_version'),
    'in_recovery', pg_is_in_recovery(),
    'archive_mode', current_setting('archive_mode'),
    'archive_command', current_setting('archive_command'),
    'archive_library', current_setting('archive_library', true),
    'archive_timeout', (SELECT setting::int FROM pg_settings WHERE name = 'archive_timeout'),
    'wal_segment_size', (SELECT setting::bigint FROM pg_settings WHERE name = 'wal_segment_size'),
    'data_directory', current_setting('data_directory'),
    'data_checksums', current_setting('data_checksums'),
    'tablespaces', (SELECT coalesce(json_agg(spcname ORDER BY spcname), '[]'::json)
                    FROM pg_tablespace WHERE spcname NOT IN ('pg_default', 'pg_global')),
    'now', %(now)s,
    'current_wal', CASE WHEN pg_is_in_recovery() THEN NULL
                        ELSE pg_walfile_name(pg_current_wal_lsn()) END,
    'archiver', (SELECT json_build_object(
        'archived_count', archived_count,
        'last_archived_wal', last_archived_wal,
        'last_archived_time', %(archived)s,
        'minutes_since_archived',
            round(EXTRACT(EPOCH FROM clock_timestamp() - last_archived_time) / 60, 1),
        'failed_count', failed_count,
        'last_failed_wal', last_failed_wal,
        'last_failed_time', %(failed)s,
        'failed_since_archived', last_failed_time IS NOT NULL
            AND (last_archived_time IS NULL OR last_failed_time > last_archived_time))
        FROM pg_stat_archiver))
""" % {"now": utc_iso_sql("clock_timestamp()"),
       "archived": utc_iso_sql("last_archived_time"),
       "failed": utc_iso_sql("last_failed_time")}


def server_facts(pg):
    return pg.query(SERVER_FACTS_SQL, "reading the server's settings and archiver state "
                                      "(it needs the superuser)")


def server_now(pg):
    return parse_utc(pg.query("SELECT to_json(%s)" % utc_iso_sql("clock_timestamp()"),
                              "reading the server's clock"))


# ---------------------------------------------------------------------------
# Times, names, files


def parse_utc(text):
    return datetime.datetime.fromisoformat(text).astimezone(UTC)


def iso(moment):
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def zoned_time(text):
    """argparse type of --target-time: ISO 8601 with a UTC offset (or Z)."""
    value = (text or "").strip()
    if value.endswith(("Z", "z")):
        value = value[:-1] + "+00:00"
    try:
        moment = datetime.datetime.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            "%r is not a date and time such as 2026-11-29T14:05:00+01:00" % text)
    if moment.tzinfo is None:
        raise argparse.ArgumentTypeError(
            "%r has no UTC offset; give one (e.g. +01:00 or Z): the zone is never guessed"
            % text)
    return moment.astimezone(UTC)


def segments_per_xlogid(seg_size):
    return 0x100000000 // seg_size


def segment_number(name, seg_size):
    """The segment number of the WAL segment file NAME (its timeline ignored)."""
    return int(name[8:16], 16) * segments_per_xlogid(seg_size) + int(name[16:24], 16)


def segment_name(timeline, number, seg_size):
    per = segments_per_xlogid(seg_size)
    return "%08X%08X%08X" % (timeline, number // per, number % per)


def valid_segment_size(size):
    return 1024 * 1024 <= size <= 1024 * 1024 * 1024 and size & (size - 1) == 0


def allow_this_account(folder):
    """Windows: give the account running this tool full control of FOLDER and
    all in it, by name; elsewhere nothing. pg_ctl (and initdb) run the server
    without the Administrators group, so a folder that account reaches only as
    an administrator is closed to the server it then starts."""
    if os.name != "nt":
        return
    system32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    who = subprocess.run([os.path.join(system32, "whoami.exe"), "/user", "/fo", "csv", "/nh"],
                         capture_output=True)
    sid = re.search(rb"S-1-[0-9-]+", who.stdout)
    if who.returncode != 0 or not sid:
        raise Fail("whoami does not say which account this is: %s" % output_of(who))
    result = subprocess.run([os.path.join(system32, "icacls.exe"), folder, "/grant",
                             "*%s:(OI)(CI)F" % sid.group().decode("ascii")],
                            capture_output=True)
    if result.returncode != 0:
        raise Fail("icacls could not give this account full control of %s, so the server "
                   "could not read it: %s" % (folder, output_of(result)))


def shell_word(path):
    """PATH as a word of a command a person pastes into a shell."""
    return '"%s"' % path if os.name == "nt" else shlex.quote(path)


def fsync_directory(path):
    if os.name == "nt":
        return                    # Windows cannot open a directory to sync it
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def copy_synced(source, target):
    """Copy SOURCE to the new file TARGET, flushed to disk; the SHA-256 of what
    was read. TARGET must not exist."""
    digest = hashlib.sha256()
    with open(source, "rb") as src, open(target, "xb") as out:
        while True:
            block = src.read(CHUNK)
            if not block:
                break
            digest.update(block)
            out.write(block)
        out.flush()
        os.fsync(out.fileno())
    return digest.hexdigest()


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as src:
        while True:
            block = src.read(CHUNK)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def same_bytes(first, second):
    if os.path.getsize(first) != os.path.getsize(second):
        return False
    with open(first, "rb") as a, open(second, "rb") as b:
        while True:
            block = a.read(CHUNK)
            if block != b.read(CHUNK):
                return False
            if not block:
                return True


def place_new(temp, final):
    """Give the file TEMP the name FINAL, never replacing a file: False when
    FINAL exists. Windows' rename refuses an existing name; elsewhere a hard
    link is made (which refuses one) and TEMP removed."""
    if os.name == "nt":
        try:
            os.rename(temp, final)
        except FileExistsError:
            return False
        return True
    try:
        os.link(temp, final)
    except FileExistsError:
        return False
    except OSError as exc:
        raise Fail("cannot place %s: the archive folder's file system refuses a hard "
                   "link (%s), which this tool needs to add a file without ever "
                   "replacing one" % (final, exc))
    os.remove(temp)
    return True


def remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


def tree_bytes(path):
    total = 0
    for folder, _dirs, files in os.walk(path):
        for name in files:
            total += os.path.getsize(os.path.join(folder, name))
    return total


def log_line(path, text):
    if not path:
        return
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(path, "a", encoding="utf-8") as out:
        out.write("%s %s\n" % (stamp, text))


# ---------------------------------------------------------------------------
# The archive


def read_marker(archive_dir):
    """The archive folder's marker (a dict), or Fail saying why it is not one."""
    path = os.path.join(archive_dir, MARKER)
    try:
        with open(path, encoding="utf-8") as src:
            marker = json.load(src)
    except FileNotFoundError:
        if not os.path.isdir(archive_dir):
            raise Fail("the archive folder %s does not exist or cannot be reached" % archive_dir)
        raise Fail("%s has no %s: it is not a WAL archive set up with init-archive, or the "
                   "share it is on is not mounted" % (archive_dir, MARKER))
    except (OSError, ValueError) as exc:
        raise Fail("cannot read %s: %s" % (path, exc))
    if not isinstance(marker, dict) or marker.get("format") != MARKER_FORMAT \
            or not re.fullmatch(r"[0-9]+", str(marker.get("system_identifier", ""))):
        raise Fail("%s is not a %s marker" % (path, MARKER_FORMAT))
    return marker


def segment_problem(path, name, system_identifier):
    """Why the file at PATH is not WAL segment NAME of the database system
    SYSTEM_IDENTIFIER, or None. Its first page has the long header, which
    says which system wrote it, its segment size and where it starts."""
    size = os.path.getsize(path)
    with open(path, "rb") as src:
        head = src.read(40)
    if len(head) < 40:
        return "it has %d bytes, too few for a WAL segment" % size
    _magic, info, _timeline, page_address = struct.unpack("=HHIQ", head[:16])
    file_system, seg_size, _block = struct.unpack("=QII", head[24:40])
    if not info & XLP_LONG_HEADER or not valid_segment_size(seg_size):
        return "its first page does not start with a WAL segment header"
    if seg_size != size:
        return "its header gives a segment of %d bytes, and it has %d" % (seg_size, size)
    expected = segment_number(name, seg_size) * seg_size
    if page_address != expected:
        return ("its header says it starts at %X/%08X, not where segment %s starts"
                % (page_address >> 32, page_address & 0xFFFFFFFF, name[:24]))
    if file_system != system_identifier:
        return ("it was written by database system %d, and the archive is of %d"
                % (file_system, system_identifier))
    return None


def archive_wal(args):
    """archive_command. Returns the exit code."""
    archive, source, name = args.archive_dir, args.wal_path, args.wal_name
    if not WAL_FILE.match(name) or os.path.basename(source) != name:
        print("%s: ERROR: archive-wal expects ARCHIVE_DIR \"%%p\" \"%%f\", got %r and %r"
              % (PROG, source, name), file=sys.stderr)
        return 2
    final = os.path.join(archive, name)
    temp = os.path.join(archive, ".%s.%d.tmp" % (name, os.getpid()))
    try:
        marker = read_marker(archive)
        if SEGMENT.match(name):
            problem = segment_problem(source, name, int(marker["system_identifier"]))
            if problem:
                raise Fail("%s is not archived: %s" % (source, problem))
        if not os.path.exists(final):
            remove_quietly(temp)          # left by an earlier process of this pid
            digest = copy_synced(source, temp)
            if sha256_of(temp) != digest:
                raise Fail("the copy of %s in the archive reads back differently" % name)
            if place_new(temp, final):
                fsync_directory(archive)
                return 0
        # Already there: success only with the same bytes, never replaced.
        if not same_bytes(source, final):
            raise Fail("%s is already in the archive with other bytes; it is never "
                       "overwritten (two servers archiving into one folder?)" % final)
        return 0
    except (Fail, OSError) as failure:
        print("%s: ERROR: %s" % (PROG, failure), file=sys.stderr)
        return 1
    finally:
        remove_quietly(temp)


def restore_wal(argv):
    """restore_command. Returns the exit code: 0, 1 (not in the archive) or
    NOT_RESTORABLE (recovery must stop)."""
    parser = argparse.ArgumentParser(prog=PROG + " restore-wal")
    parser.add_argument("archive_dir", metavar="ARCHIVE_DIR")
    parser.add_argument("wal_name", metavar="WAL_NAME", help='"%%f"')
    parser.add_argument("wal_path", metavar="WAL_PATH", help='"%%p"')
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        return 0 if stop.code == 0 else NOT_RESTORABLE
    name, archive, target = args.wal_name, args.archive_dir, args.wal_path
    if not WAL_FILE.match(name):
        print("%s: ERROR: restore-wal was asked for %r, which is not a WAL file name"
              % (PROG, name), file=sys.stderr)
        return NOT_RESTORABLE
    source = os.path.join(archive, name)
    temp = "%s.%s.%d.tmp" % (target, PROG, os.getpid())
    try:
        read_marker(archive)
        try:
            os.stat(source)
        except FileNotFoundError:
            print("%s: %s is not in the archive" % (PROG, name), file=sys.stderr)
            return 1
        remove_quietly(temp)
        digest = copy_synced(source, temp)
        if sha256_of(temp) != digest:
            raise Fail("the restored copy of %s reads back differently" % name)
        os.replace(temp, target)
        return 0
    except (Fail, OSError) as failure:
        print("%s: ERROR: %s cannot be restored, so recovery stops here: %s"
              % (PROG, name, failure), file=sys.stderr)
        return NOT_RESTORABLE
    finally:
        remove_quietly(temp)


def archived_segments(archive_dir, seg_size):
    """{segment number: file name} of the complete WAL segments in the archive
    (any timeline; a later timeline's file replaces an earlier one's)."""
    found = {}
    for name in sorted(os.listdir(archive_dir)):
        if FULL_SEGMENT.match(name):
            found[segment_number(name, seg_size)] = name
    return found


def missing_segments(archive_dir, first_name, seg_size):
    """(segments in the archive from FIRST_NAME on, the numbers missing among
    them up to the newest one there)."""
    present = archived_segments(archive_dir, seg_size)
    first = segment_number(first_name, seg_size)
    later = [n for n in present if n >= first]
    if not later:
        return [], [first]
    return later, [n for n in range(first, max(later) + 1) if n not in present]


def describe_missing(numbers, timeline, seg_size):
    names = [segment_name(timeline, n, seg_size) for n in numbers[:3]]
    more = " and %d more" % (len(numbers) - 3) if len(numbers) > 3 else ""
    return ", ".join(names) + more


def init_archive(pg, args, run=None):
    archive = args.archive_dir
    if not os.path.isdir(archive):
        raise Fail("%s does not exist; create the folder, with its permissions, first"
                   % archive)
    facts = server_facts(pg)
    system = facts["system_identifier"]
    lines = configuration_lines(archive)
    path = os.path.join(archive, MARKER)
    if os.path.exists(path):
        marker = read_marker(archive)
        if marker["system_identifier"] != system:
            raise Fail("%s is the archive of database system %s, not of this server (%s); "
                       "use another folder" % (archive, marker["system_identifier"], system))
        print(lines)
        return ("%s is already the WAL archive of this server (system %s)" % (archive, system),
                "already set up")
    entries = [e for e in os.listdir(archive) if not TEMP_FILE.match(e)]
    if entries:
        raise Fail("%s is not empty (%s); a WAL archive starts in an empty folder"
                   % (archive, ", ".join(sorted(entries)[:5])))
    marker = {"format": MARKER_FORMAT, "system_identifier": system,
              "created_at": iso(datetime.datetime.now(UTC)), "host": socket.gethostname(),
              "server_version": facts["server_version"]}
    temp = os.path.join(archive, ".%s.%d.tmp" % (MARKER, os.getpid()))
    try:
        with open(temp, "x", encoding="utf-8", newline="\n") as out:
            json.dump(marker, out, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        if not place_new(temp, path):
            raise Fail("%s appeared while it was being written" % path)
        fsync_directory(archive)
    finally:
        remove_quietly(temp)
    print(lines)
    return ("%s is now the WAL archive of database system %s; add the lines above to "
            "postgresql.conf and restart the server" % (archive, system), "initialised")


# ---------------------------------------------------------------------------
# Command lines for the server


def command_line(program_args, placeholders):
    """A command for archive_command / restore_command: PROGRAM_ARGS quoted for
    the shell PostgreSQL runs it with (cmd.exe on Windows: in double quotes
    unless a bare word; /bin/sh elsewhere) and every % doubled (PostgreSQL
    reads %x as a placeholder), then the PLACEHOLDERS ("%p", "%f") in double
    quotes."""
    parts = []
    for arg in program_args:
        if any(ord(c) < 32 for c in arg):
            raise Fail("%r has a control character; it cannot be put in postgresql.conf" % arg)
        if os.name == "nt":
            if '"' in arg or "%" in arg:
                raise Fail("%r cannot be quoted for cmd.exe (it holds \" or %%)" % arg)
            parts.append(arg if re.fullmatch(r"[A-Za-z0-9_-]+", arg) else '"%s"' % arg)
        else:
            parts.append(shlex.quote(arg).replace("%", "%%"))
    return " ".join(parts + ['"%s"' % p for p in placeholders])


def conf_value(text):
    """TEXT as a postgresql.conf string: in single quotes, with ' and \\ doubled."""
    return "'" + text.replace("\\", "\\\\").replace("'", "''") + "'"


def helper_args(command, archive_dir):
    return [sys.executable, os.path.abspath(__file__), command, os.path.abspath(archive_dir)]


def archive_command(archive_dir):
    return command_line(helper_args("archive-wal", archive_dir), ["%p", "%f"])


def restore_command(archive_dir):
    return command_line(helper_args("restore-wal", archive_dir), ["%f", "%p"])


def configuration_lines(archive_dir):
    return "\n".join([
        "# postgresql.conf (archive_mode needs a restart; the rest a reload):",
        "archive_mode = on",
        "archive_timeout = 300",
        "archive_command = " + conf_value(archive_command(archive_dir))])


# ---------------------------------------------------------------------------
# Base backups


class Backup:
    def __init__(self, name, path, info):
        self.name, self.path, self.info = name, path, info
        self.finished = parse_utc(info["finished_at"])

    @property
    def data(self):
        return os.path.join(self.path, "data")


def list_backups(base_dir):
    """(complete base backups sorted by when they ended, [(name, why)] of the
    folders named like one that are not)."""
    complete, other = [], []
    for name in sorted(os.listdir(base_dir)):
        path = os.path.join(base_dir, name)
        if not BACKUP_NAME.match(name) or not os.path.isdir(path):
            continue
        try:
            with open(os.path.join(path, BACKUP_INFO), encoding="utf-8") as src:
                info = json.load(src)
            if info.get("format") != BACKUP_FORMAT or not info.get("verified"):
                raise ValueError("not a verified %s record" % BACKUP_FORMAT)
            backup = Backup(name, path, info)
            if not os.path.isdir(backup.data):
                raise ValueError("it has no data folder")
        except FileNotFoundError:
            other.append((name, "it has no %s, so it is not a complete base backup"
                          % BACKUP_INFO))
            continue
        except (OSError, ValueError, KeyError, TypeError) as exc:
            other.append((name, "its %s cannot be used: %s" % (BACKUP_INFO, exc)))
            continue
        complete.append(backup)
    complete.sort(key=lambda b: (b.finished, b.name))
    return complete, other


def backups_of(base_dir, system):
    complete, other = list_backups(base_dir)
    mine = [b for b in complete if b.info.get("system_identifier") == system]
    foreign = [b.name for b in complete if b.info.get("system_identifier") != system]
    return mine, other, foreign


def verified_at(backup, hours):
    """When pg_verifybackup last passed BACKUP, if that is recorded and less
    than HOURS ago; else None (verify it)."""
    if hours <= 0:
        return None
    try:
        with open(os.path.join(backup.path, VERIFY_INFO), encoding="utf-8") as src:
            info = json.load(src)
        if info.get("format") != VERIFY_FORMAT or info.get("problem") is not None:
            return None
        moment = parse_utc(info["verified_at"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    age = (datetime.datetime.now(UTC) - moment).total_seconds()
    return moment if 0 <= age < hours * 3600 else None


def note_verified(backup, problem):
    """Record in BACKUP's folder how pg_verifybackup ended just now. A folder
    that cannot be written only means the next check verifies again."""
    path = os.path.join(backup.path, VERIFY_INFO)
    temp = "%s.%d.tmp" % (path, os.getpid())
    try:
        with open(temp, "w", encoding="utf-8", newline="\n") as out:
            json.dump({"format": VERIFY_FORMAT, "verified_at": iso(datetime.datetime.now(UTC)),
                       "problem": problem}, out, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    except OSError:
        remove_quietly(temp)


def verify_problem(pg, data_dir):
    """Why pg_verifybackup refuses the base backup in DATA_DIR, or None."""
    result = pg.run("pg_verifybackup", ["--quiet", data_dir])
    if result.returncode != 0:
        return "pg_verifybackup: %s" % (output_of(result) or "exit %d" % result.returncode)
    return None


def read_backup_label(data_dir):
    with open(os.path.join(data_dir, "backup_label"), encoding="utf-8") as src:
        text = src.read()
    start = re.search(r"^START WAL LOCATION: ([0-9A-F]+/[0-9A-F]+) \(file ([0-9A-F]{24})\)$",
                      text, re.M)
    timeline = re.search(r"^START TIMELINE: (\d+)$", text, re.M)
    if not start or not timeline:
        raise Fail("the backup_label of the new base backup has no start WAL location")
    return start.group(1), start.group(2), int(timeline.group(1))


def inside(path, folder):
    path, folder = os.path.realpath(path), os.path.realpath(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def same_disk(path, other):
    try:
        return os.stat(path).st_dev == os.stat(other).st_dev
    except OSError:
        return False              # the data directory may not be readable here


def placement(facts, base_dir, archive_dir):
    """Refuse folders inside the data directory; warn about ones on its disk."""
    data_dir = facts["data_directory"]
    warnings = []
    for label, folder in (("BASE_DIR", base_dir), ("ARCHIVE_DIR", archive_dir)):
        if inside(folder, data_dir):
            raise Fail("%s %s is inside the data directory %s" % (label, folder, data_dir))
        if same_disk(folder, data_dir):
            warnings.append("%s is on the same disk as the data directory: losing that disk "
                            "loses both" % label)
    return warnings


def prune(base_dir, archive_dir, system, keep, seg_size):
    """Remove base backups beyond the newest KEEP of SYSTEM, then archived WAL
    segments older than the oldest kept one's first segment, and abandoned
    work folders. Returns (backups removed, WAL files removed)."""
    backups, _other, _foreign = backups_of(base_dir, system)
    old, kept = backups[:-keep], backups[-keep:]
    for backup in old:
        # Renamed first, so that a removal cut short never looks like a backup.
        doomed = os.path.join(base_dir, "%sold.%s.%d" % (WORK_PREFIX, backup.name, os.getpid()))
        os.rename(backup.path, doomed)
        shutil.rmtree(doomed)
    removed_wal = 0
    if kept:
        first = kept[0].info["start_wal_file"]
        for name in sorted(os.listdir(archive_dir)):
            path = os.path.join(archive_dir, name)
            if SEGMENT.match(name) and name[8:24] < first[8:24]:
                os.remove(path)
                removed_wal += 1
            elif TEMP_FILE.match(name) and os.path.getmtime(path) < time.time() - 86400:
                remove_quietly(path)
    for name in os.listdir(base_dir):
        path = os.path.join(base_dir, name)
        if (name.startswith(WORK_PREFIX) and os.path.isdir(path)
                and os.path.getmtime(path) < time.time() - 86400):
            shutil.rmtree(path, ignore_errors=True)
    return len(old), removed_wal


def lsn_value(text):
    high, low = text.split("/")
    return (int(high, 16) << 32) | int(low, 16)


def wait_for_segment(archive_dir, number, seg_size, seconds):
    """True once the archive holds segment NUMBER (any timeline), polling for
    up to SECONDS."""
    deadline = time.monotonic() + seconds
    while True:
        if number in archived_segments(archive_dir, seg_size):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(1)


def backup_facts(backup):
    return {"name": backup.name, "finished_at": backup.info.get("finished_at"),
            "bytes": backup.info.get("bytes"),
            "start_wal_file": backup.info.get("start_wal_file")}


def base_backup(pg, args, run=None):
    base_dir, archive = args.base_dir, args.archive_dir
    if not os.path.isdir(base_dir) or not os.access(base_dir, os.W_OK):
        raise Fail("base backup folder %s is missing or not writable by this account" % base_dir)
    marker = read_marker(archive)
    facts = server_facts(pg)
    system, seg_size = facts["system_identifier"], int(facts["wal_segment_size"])
    if facts["in_recovery"]:
        raise Fail("the server is in recovery; take base backups of the primary")
    if facts["archive_mode"] not in ("on", "always"):
        raise Fail("archive_mode is %s: without the WAL archive a base backup recovers "
                   "nothing after itself" % facts["archive_mode"])
    if marker["system_identifier"] != system:
        raise Fail("%s is the archive of database system %s, not of this server (%s)"
                   % (archive, marker["system_identifier"], system))
    if facts["tablespaces"]:
        raise Fail("the cluster has tablespaces (%s); this tool backs up clusters without "
                   "them" % ", ".join(facts["tablespaces"]))
    warnings = placement(facts, base_dir, archive)

    name = "base_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    final = os.path.join(base_dir, name)
    if os.path.lexists(final):
        raise Fail("%s already exists" % final)
    # Not tempfile.mkdtemp: on Windows that shuts out every grant made on
    # BASE_DIR, and the folder keeps those permissions under its final name.
    # Elsewhere the umask (077) keeps it private.
    work = os.path.join(base_dir, "%s%s.%d" % (WORK_PREFIX, name, os.getpid()))
    os.mkdir(work)
    try:
        data = os.path.join(work, "data")
        started = server_now(pg)
        result = pg.run("pg_basebackup", [
            "--pgdata=" + data, "--format=plain", "--wal-method=stream",
            "--checkpoint=fast", "--manifest-checksums=SHA256", "--no-password",
            "--label=%s %s" % (PROG, name)])
        if result.returncode != 0:
            raise Fail("pg_basebackup failed (the login needs REPLICATION, and pg_hba.conf "
                       "a replication line): %s" % output_of(result))
        ended = server_now(pg)
        problem = verify_problem(pg, data)
        if problem:
            raise Fail("the new base backup does not verify: %s" % problem)
        start_lsn, start_file, timeline = read_backup_label(data)
        with open(os.path.join(data, "backup_manifest"), encoding="utf-8") as src:
            wal_ranges = json.load(src).get("WAL-Ranges") or []
        info = {
            "format": BACKUP_FORMAT,
            "name": name,
            "system_identifier": system,
            "server_version": facts["server_version"],
            "timeline": timeline,
            "start_lsn": start_lsn,
            "end_lsn": wal_ranges[-1]["End-LSN"] if wal_ranges else None,
            "start_wal_file": start_file,
            "wal_segment_size": seg_size,
            "wal_ranges": wal_ranges,
            "started_at": iso(started),
            "finished_at": iso(ended),
            "bytes": tree_bytes(data),
            "verified": True,
            "verified_at": iso(datetime.datetime.now(UTC)),
            "verified_by": pg.version("pg_verifybackup"),
            "taken_by": pg.version("pg_basebackup"),
            "host": socket.gethostname(),
        }
        with open(os.path.join(work, BACKUP_INFO), "x", encoding="utf-8",
                  newline="\n") as out:
            json.dump(info, out, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.rename(work, final)
        fsync_directory(base_dir)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise

    facts = {"name": name, "base_dir": os.path.abspath(base_dir),
             "archive_dir": os.path.abspath(archive), "bytes": info["bytes"],
             "start_wal_file": start_file, "timeline": timeline,
             "started_at": info["started_at"], "finished_at": info["finished_at"],
             "verified": True, "archive_has_last_segment": None, "keep": args.keep,
             "removed": 0, "removed_wal": 0}

    def note():
        mine = backups_of(base_dir, system)[0]
        facts["backups"] = [backup_facts(b) for b in reversed(mine)]
        if run is not None:
            run.detail = facts

    # The backup recovers to later moments only with the WAL after it: nothing
    # is pruned until the archive holds the segment its WAL ends in (the
    # server switched to a new segment when the backup stopped).
    if info["end_lsn"]:
        last = (lsn_value(info["end_lsn"]) - 1) // seg_size
        facts["archive_has_last_segment"] = wait_for_segment(archive, last, seg_size,
                                                             args.archive_wait)
        if not facts["archive_has_last_segment"]:
            note()
            raise Fail("%s is complete and verified, but the archive %s still lacks its last "
                       "WAL segment %s after %d s, so nothing was pruned: is archiving failing?"
                       % (final, archive, segment_name(timeline, last, seg_size),
                          args.archive_wait))
    removed, removed_wal = prune(base_dir, archive, system, args.keep, seg_size)
    kept = len(backups_of(base_dir, system)[0])
    facts.update(removed=removed, removed_wal=removed_wal)
    note()
    for warning in warnings:
        print("%s: WARNING: %s" % (PROG, warning), file=sys.stderr)
    message = ("%s (%d bytes, from WAL segment %s, timeline %d), verified by "
               "pg_verifybackup; %d base backup(s) kept; removed %d older base backup(s) and "
               "%d archived WAL file(s) older than the oldest kept"
               % (final, info["bytes"], start_file, timeline, kept, removed, removed_wal))
    return message, "; ".join([message] + ["WARNING: " + w for w in warnings])


# ---------------------------------------------------------------------------
# Monitoring


def check(pg, args, run=None):
    base_dir, archive = args.base_dir, args.archive_dir
    problems, notes = [], []
    facts = {"base_dir": os.path.abspath(base_dir), "archive_dir": os.path.abspath(archive),
             "problems": problems}
    if run is not None:
        run.detail = facts
    if not os.path.isdir(base_dir):
        raise Fail("base backup folder %s does not exist" % base_dir)
    server = server_facts(pg)
    system, seg_size = server["system_identifier"], int(server["wal_segment_size"])
    stats = server["archiver"]
    try:
        marker = read_marker(archive)
    except Fail as failure:
        marker = None
        problems.append(str(failure))

    # The server's settings.
    if server["in_recovery"]:
        problems.append("the server is in recovery: check the primary")
    if server["archive_mode"] not in ("on", "always"):
        problems.append("archive_mode is %s" % server["archive_mode"])
    if not server["archive_command"]:
        problems.append("archive_command is empty")
    if server.get("archive_library"):
        problems.append("archive_library is set (%s); this tool expects archive_command"
                        % server["archive_library"])
    timeout = int(server["archive_timeout"])
    if timeout == 0:
        problems.append("archive_timeout is 0: WAL written in a quiet hour waits for its "
                        "segment to fill, and is lost with the disk until then")
    elif timeout > args.max_wal_wait * 60:
        problems.append("archive_timeout is %d s, longer than --max-wal-wait %d min"
                        % (timeout, args.max_wal_wait))
    if marker and marker["system_identifier"] != system:
        problems.append("%s is the archive of database system %s, not of this server (%s)"
                        % (archive, marker["system_identifier"], system))
    # Not a failure of archiving, so a note: without them a damaged page of
    # the cluster is copied into every base backup unnoticed.
    if server.get("data_checksums") != "on":
        notes.append("data checksums are off (pg_checksums --enable, with the server "
                     "stopped, turns them on)")
    facts.update(checked_at=server["now"], archive_mode=server["archive_mode"],
                 archive_timeout_s=timeout, data_checksums=server.get("data_checksums"),
                 max_wal_wait_min=args.max_wal_wait, max_base_age_hours=args.max_base_age)

    # The archiver.
    if stats["failed_since_archived"]:
        problems.append("archiving %s failed at %s and has not succeeded since (%d failures "
                        "counted; the server log says why)"
                        % (stats["last_failed_wal"], stats["last_failed_time"],
                           stats["failed_count"]))
    current = server["current_wal"]
    caught_up = bool(current) and os.path.isfile(os.path.join(archive, current))
    minutes = stats["minutes_since_archived"]
    if caught_up:
        notes.append("every WAL written is archived (segment %s)" % current)
    elif minutes is None:
        problems.append("WAL is waiting to be archived (segment %s) and nothing has been "
                        "archived since the server's statistics were reset" % current)
    elif minutes > args.max_wal_wait:
        problems.append("WAL is waiting to be archived (segment %s) and nothing has been "
                        "archived for %.0f min (--max-wal-wait %d)"
                        % (current, minutes, args.max_wal_wait))
    else:
        notes.append("last archived %s %.0f min ago" % (stats["last_archived_wal"], minutes))
    last = stats["last_archived_wal"]
    if marker and last and not os.path.isfile(os.path.join(archive, last)):
        problems.append("the server's last archived file %s is not in %s: does "
                        "archive_command write to another folder?" % (last, archive))
    facts.update(current_wal=current, caught_up=caught_up, last_archived_wal=last,
                 last_archived_at=stats["last_archived_time"],
                 failed_since_archived=bool(stats["failed_since_archived"]))

    # The base backups, and the archive after them.
    backups, other, foreign = backups_of(base_dir, system)
    for name, why in other:
        notes.append("%s is not used: %s" % (name, why))
    if foreign:
        notes.append("not of this server, left alone: %s" % ", ".join(foreign))
    facts["backups"] = [backup_facts(b) for b in reversed(backups)]
    if not backups:
        problems.append("%s holds no complete base backup of this server" % base_dir)
    else:
        newest = backups[-1]
        age = (parse_utc(server["now"]) - newest.finished).total_seconds() / 3600
        if age > args.max_base_age:
            problems.append("the newest base backup %s is %.1f h old (--max-base-age %d)"
                            % (newest.name, age, args.max_base_age))
        passed = verified_at(newest, args.verify_base_every)
        if passed:
            facts["newest_base_verified_at"] = iso(passed)
            notes.append("newest base backup %s, %.1f h old, verified again at %s"
                         % (newest.name, age, iso(passed)))
        else:
            problem = verify_problem(pg, newest.data)
            note_verified(newest, problem)
            if problem:
                facts["newest_base_verified_at"] = None
                problems.append("the newest base backup %s does not verify: %s"
                                % (newest.name, problem))
            else:
                facts["newest_base_verified_at"] = iso(datetime.datetime.now(UTC))
                notes.append("newest base backup %s, %.1f h old, verified again"
                             % (newest.name, age))
        if marker:
            oldest = backups[0]
            later, missing = missing_segments(archive, oldest.info["start_wal_file"], seg_size)
            facts.update(continuous_from=oldest.info["start_wal_file"],
                         recoverable_from=oldest.info.get("finished_at"),
                         segments=len(later), segments_missing=len(missing))
            if missing:
                problems.append("the archive lacks %d WAL segment(s) after base backup %s's "
                                "first (%s): recovery cannot pass them"
                                % (len(missing), oldest.name,
                                   describe_missing(missing, oldest.info["timeline"],
                                                    seg_size)))
            else:
                notes.append("archive continuous from %s (%d segments), %d base backup(s)"
                             % (oldest.info["start_wal_file"], len(later), len(backups)))
            # Each segment there is, by its header, the one its name says.
            present, wrong = archived_segments(archive, seg_size), []
            for number in sorted(later):
                name = present[number]
                try:
                    problem = segment_problem(os.path.join(archive, name), name, int(system))
                except OSError as exc:
                    problem = "it cannot be read (%s)" % (exc.strerror or type(exc).__name__)
                if problem:
                    wrong.append("%s: %s" % (name, problem))
            facts.update(segment_headers_checked=len(later), segment_headers_wrong=len(wrong))
            if wrong:
                problems.append("%d archived WAL segment(s) are not what their names say, so "
                                "recovery cannot pass them (%s%s)"
                                % (len(wrong), "; ".join(wrong[:3]),
                                   " and %d more" % (len(wrong) - 3) if len(wrong) > 3 else ""))
            elif later:
                notes.append("the header of each of them is its own")
    if problems:
        raise Fail("; ".join(problems))
    message = "WAL archive and base backups are healthy: " + "; ".join(notes)
    return message, message


# ---------------------------------------------------------------------------
# A new data directory, recovered to a moment


MINIMAL_CONF = """\
# Written by pitr_lab.py prepare-restore: the base backup had no
# postgresql.conf (the server kept it outside its data directory). The
# settings this restore needs are in postgresql.auto.conf.
"""

MINIMAL_HBA_POSIX = """\
# Written by pitr_lab.py prepare-restore: the base backup had no pg_hba.conf.
# Local connections only.
local   all  all                 peer
host    all  all  127.0.0.1/32   scram-sha-256
host    all  all  ::1/128        scram-sha-256
"""

MINIMAL_HBA_NT = """\
# Written by pitr_lab.py prepare-restore: the base backup had no pg_hba.conf.
# Local connections only.
host    all  all  127.0.0.1/32   scram-sha-256
host    all  all  ::1/128        scram-sha-256
"""


def port_in_use(port):
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=1):
                return True
        except OSError:
            continue
    return False


def sets_data_directory(conf_path):
    with open(conf_path, encoding="utf-8", errors="replace") as src:
        return any(re.match(r"\s*data_directory\s*=?", line) for line in src)


def prepare_restore(pg, args, run=None):
    target, archive, base_dir = args.target_dir, args.archive_dir, args.base_dir
    to_end = args.end_of_archive
    moment = args.target_time
    if moment and moment > datetime.datetime.now(UTC):
        raise Fail("the target time %s has not happened yet (use --end-of-archive for "
                   "everything in the archive)" % iso(moment))
    if os.path.lexists(target):
        if os.path.islink(target) or not os.path.isdir(target):
            raise Fail("%s exists and is not a folder" % target)
        if os.listdir(target):
            raise Fail("%s is not empty; a restore is built only in a new or empty folder, "
                       "and an existing data directory is never touched" % target)
        created = False
    else:
        parent = os.path.dirname(os.path.abspath(target))
        if not os.path.isdir(parent):
            raise Fail("the folder %s does not exist" % parent)
        created = True
    if port_in_use(args.new_port):
        raise Fail("something answers on port %d here; choose a free one" % args.new_port)

    marker = read_marker(archive)
    backups, _other, _foreign = backups_of(base_dir, marker["system_identifier"])
    if args.backup:
        chosen = [b for b in backups if b.name == args.backup]
        if not chosen:
            raise Fail("%s is not a complete base backup of this archive's server in %s"
                       % (args.backup, base_dir))
        backup = chosen[0]
        if moment and backup.finished > moment:
            raise Fail("%s ended at %s, after the target time %s"
                       % (backup.name, iso(backup.finished), iso(moment)))
    elif moment:
        usable = [b for b in backups if b.finished <= moment]
        if not usable:
            raise Fail("no base backup in %s ended before %s%s; that moment cannot be "
                       "recovered from these (a daily dump may hold it)"
                       % (base_dir, iso(moment),
                          " (the oldest ended at %s)" % iso(backups[0].finished)
                          if backups else ""))
        backup = usable[-1]
    else:
        if not backups:
            raise Fail("%s holds no complete base backup of this archive's server" % base_dir)
        backup = backups[-1]

    seg_size, timeline = int(backup.info["wal_segment_size"]), int(backup.info["timeline"])
    later, missing = missing_segments(archive, backup.info["start_wal_file"], seg_size)
    coverage = ("the archive holds %d segment(s) from %s on" % (len(later),
                backup.info["start_wal_file"]) if later else
                "the archive holds no segment from %s on" % backup.info["start_wal_file"])
    if missing and to_end:
        raise Fail("%s, but lacks %s: replay would stop there without an error; recover to "
                   "a time before it with --target-time instead"
                   % (coverage, describe_missing(missing, timeline, seg_size)))
    restore = restore_command(archive)        # refuses a path it cannot quote

    settings = [
        ("port", str(args.new_port)),
        ("listen_addresses", conf_value("localhost")),
        ("archive_mode", "off"),
        ("hot_standby", "on"),
        ("external_pid_file", conf_value("")),
        ("log_directory", conf_value("log")),
        ("synchronous_standby_names", conf_value("")),
        ("restore_command", conf_value(restore)),
        ("recovery_target_timeline", conf_value("latest")),
    ]
    if moment:
        settings += [
            ("recovery_target_time", conf_value(moment.strftime("%Y-%m-%d %H:%M:%S.%f+00"))),
            ("recovery_target_inclusive", "on"),
            ("recovery_target_action", conf_value(args.target_action)),
        ]
    goal = "to %s" % iso(moment) if moment else "to the end of the WAL archive"

    try:
        if created:
            os.mkdir(target)          # on Windows: with its parent's permissions
        allow_this_account(target)    # before the copy, so that every file gets it
        shutil.copytree(backup.data, target, dirs_exist_ok=True)
        if os.name != "nt":
            os.chmod(target, 0o700)
        problem = verify_problem(pg, target)
        if problem:
            raise Fail("the copy of %s in %s does not verify: %s" % (backup.name, target, problem))
        conf = os.path.join(target, "postgresql.conf")
        if os.path.isfile(conf):
            if sets_data_directory(conf):
                raise Fail("the backup's postgresql.conf sets data_directory, which would "
                           "point the restored server at another folder; restore by hand")
        else:
            with open(conf, "x", encoding="utf-8", newline="\n") as out:
                out.write(MINIMAL_CONF)
        hba = os.path.join(target, "pg_hba.conf")
        if not os.path.isfile(hba):
            with open(hba, "x", encoding="utf-8", newline="\n") as out:
                out.write(MINIMAL_HBA_NT if os.name == "nt" else MINIMAL_HBA_POSIX)
        with open(os.path.join(target, "postgresql.auto.conf"), "a", encoding="utf-8",
                  newline="\n") as out:
            out.write("\n# pitr_lab.py prepare-restore, %s: %s, recovered %s.\n"
                      "# Read last, so these win over everything above and postgresql.conf.\n"
                      % (iso(datetime.datetime.now(UTC)), backup.name, goal))
            for key, value in settings:
                out.write("%s = %s\n" % (key, value))
            out.flush()
            os.fsync(out.fileno())
        with open(os.path.join(target, "recovery.signal"), "x") as out:
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        if created:
            shutil.rmtree(target, ignore_errors=True)
        else:
            for name in os.listdir(target):
                path = os.path.join(target, name)
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    remove_quietly(path)
        raise

    stops = ("the restored server stops with \"recovery ended before configured recovery "
             "target was reached\"")
    if missing:
        print("%s: WARNING: %s, but lacks %s: if the target lies after them, %s"
              % (PROG, coverage, describe_missing(missing, timeline, seg_size), stops),
              file=sys.stderr)
    if moment and later:
        newest = archived_segments(archive, seg_size)[max(later)]
        archived_at = datetime.datetime.fromtimestamp(
            os.path.getmtime(os.path.join(archive, newest)), UTC)
        if moment > archived_at:
            print("%s: WARNING: the newest archived segment %s was written at %s, before the "
                  "target: if no commit after the target was archived, %s (--end-of-archive "
                  "recovers everything archived)" % (PROG, newest, iso(archived_at), stops),
                  file=sys.stderr)
    action = ("then %s" % args.target_action if moment else
              "then opens for writing (archiving off)")
    message = ("%s holds %s (ended %s), to be recovered %s, %s; %s. Start it with: pg_ctl "
               "-D %s -l %s start; it listens on localhost port %d"
               % (target, backup.name, iso(backup.finished), goal, action, coverage,
                  shell_word(target), shell_word(os.path.join(target, "restore.log")),
                  args.new_port))
    return message, message


# ---------------------------------------------------------------------------
# Command line


def build_parser():
    parser = argparse.ArgumentParser(
        prog=PROG, description="WAL archive, base backups and point-in-time restore of the "
                               "CarasLabDB server.",
        epilog="See the module docstring (top of this file) for details.")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)

    def connection(sub):
        sub.add_argument("--pg-bin", metavar="DIR",
                         help="directory holding the PostgreSQL programs")
        sub.add_argument("-U", "--username", help="database login (default: $PGUSER)")
        sub.add_argument("--host", help="database host (default: $PGHOST)")
        sub.add_argument("--port", help="database port (default: $PGPORT)")

    sub = commands.add_parser("init-archive", help="mark an empty folder as this server's "
                                                   "WAL archive; print the conf lines")
    sub.add_argument("archive_dir", metavar="ARCHIVE_DIR")
    connection(sub)

    sub = commands.add_parser("archive-wal", help='archive_command: ARCHIVE_DIR "%%p" "%%f"')
    sub.add_argument("archive_dir", metavar="ARCHIVE_DIR")
    sub.add_argument("wal_path", metavar="WAL_PATH", help='"%%p"')
    sub.add_argument("wal_name", metavar="WAL_NAME", help='"%%f"')

    commands.add_parser("restore-wal", help='restore_command: ARCHIVE_DIR "%%f" "%%p"')

    sub = commands.add_parser("base-backup", help="take, verify and prune base backups")
    sub.add_argument("base_dir", metavar="BASE_DIR")
    sub.add_argument("--archive-dir", required=True, metavar="DIR", help="the WAL archive")
    sub.add_argument("--keep", type=int, default=2, metavar="N",
                     help="base backups kept (default 2); older archived WAL is removed")
    sub.add_argument("--archive-wait", type=int, default=300, metavar="SECONDS",
                     help="how long to wait for the backup's last WAL segment to be "
                          "archived before pruning (default 300)")
    connection(sub)
    sub.add_argument("--log-file", metavar="FILE",
                     help="append one line per run (OK or ERROR) to FILE")
    task_status.add_arguments(sub)

    sub = commands.add_parser("check", help="succeed only if archiving and base backups "
                                            "are healthy")
    sub.add_argument("base_dir", metavar="BASE_DIR")
    sub.add_argument("--archive-dir", required=True, metavar="DIR", help="the WAL archive")
    sub.add_argument("--max-wal-wait", type=int, default=60, metavar="MINUTES",
                     help="longest WAL may wait for the archive (default 60)")
    sub.add_argument("--max-base-age", type=int, default=192, metavar="HOURS",
                     help="oldest the newest base backup may be (default 192)")
    sub.add_argument("--verify-base-every", type=int, default=0, metavar="HOURS",
                     help="run pg_verifybackup on the newest base backup only when the last "
                          "run that passed is older than this (default 0: at every check)")
    connection(sub)
    sub.add_argument("--log-file", metavar="FILE",
                     help="append one line per run (OK or ERROR) to FILE")
    task_status.add_arguments(sub)

    sub = commands.add_parser("prepare-restore", help="build a new data directory "
                                                      "recovered to a moment")
    sub.add_argument("base_dir", metavar="BASE_DIR")
    sub.add_argument("target_dir", metavar="TARGET_DIR",
                     help="the new data directory (must not exist, or be empty)")
    sub.add_argument("--archive-dir", required=True, metavar="DIR", help="the WAL archive")
    goal = sub.add_mutually_exclusive_group(required=True)
    goal.add_argument("--target-time", type=zoned_time, metavar="TIME",
                      help="recover to this moment, with its UTC offset "
                           "(e.g. 2026-11-29T14:05:00+01:00)")
    goal.add_argument("--end-of-archive", action="store_true",
                      help="recover everything in the archive")
    sub.add_argument("--new-port", type=int, required=True, metavar="PORT",
                     help="the port the restored server listens on (localhost only)")
    sub.add_argument("--backup", metavar="NAME",
                     help="this base backup (base_<stamp>) instead of the newest usable one")
    sub.add_argument("--target-action", choices=("pause", "promote", "shutdown"),
                     default="pause",
                     help="at the target time (default pause: inspect, then "
                          "SELECT pg_wal_replay_resume() to open it)")
    sub.add_argument("--pg-bin", metavar="DIR", help="directory holding pg_verifybackup")
    return parser


def main(argv=None):
    """Run the tool; returns its exit code."""
    given = sys.argv[1:] if argv is None else list(argv)
    if given and given[0] == "restore-wal":
        return restore_wal(given[1:])          # every problem stops recovery
    return task_status.run_task(STATUS_TASKS.get(given[0]) if given else None, _main, given)


def _main(run, argv):
    parser = build_parser()
    args = run.parse_args(parser, argv)
    run.task = STATUS_TASKS.get(args.command)
    os.umask(0o077)
    if args.command == "archive-wal":
        return archive_wal(args)
    if getattr(args, "keep", 1) < 1:
        parser.error("--keep must be at least 1")
    for option in ("max_wal_wait", "max_base_age", "archive_wait"):
        if getattr(args, option, 1) < 1:
            parser.error("--%s must be at least 1" % option.replace("_", "-"))
    if getattr(args, "verify_base_every", 0) < 0:
        parser.error("--verify-base-every must be 0 or more")
    if args.command == "prepare-restore" and not 0 < args.new_port < 65536:
        parser.error("--new-port must be a TCP port")
    handler = {"init-archive": init_archive, "base-backup": base_backup, "check": check,
               "prepare-restore": prepare_restore}[args.command]
    log_file = getattr(args, "log_file", None)
    try:
        message, run.summary = handler(Pg(args), args, run)
    except (Fail, OSError) as failure:
        print("%s: ERROR: %s" % (PROG, failure), file=sys.stderr)
        run.summary = "ERROR: %s" % failure
        log_line(log_file, "ERROR %s" % failure)
        return 1
    print("%s: OK: %s" % (PROG, message))
    log_line(log_file, "OK %s" % message)
    return 0


if __name__ == "__main__":
    sys.exit(main())

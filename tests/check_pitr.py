#!/usr/bin/env python3
r"""End-to-end drill of tools/pitr_lab.py with the local PostgreSQL programs.

    python tests/check_pitr.py [--pg-bin DIR]

Run it as an account PostgreSQL accepts, not root (initdb refuses root). It
needs initdb, pg_ctl, postgres, psql, pg_basebackup, pg_verifybackup and
pg_waldump of one version, from --pg-bin, else `pg_config --bindir`, else the
newest /usr/lib/postgresql/<v>/bin, else the PATH (else, on Windows, the
newest C:\Program Files\PostgreSQL\<v>\bin). On Windows an administrator may
run it: pg_ctl and initdb drop that group for the server. Everything happens in a temporary folder, on
free ports of 127.0.0.1; no other server is touched, and the PG* environment
variables are not used. Standard library only.

First, as text: the archive_command a Windows server gets (quoted for cmd.exe
and postgresql.conf) is the line deployment-windows.md shows, and the grant
prepare-restore makes there is made as it should be. Every path of the drill
has a space in it. Then it
initialises a cluster that archives through `pitr_lab.py archive-wal`
(init-archive marks the folder), applies design_docs/schema.sql and
grants.sql, and checks the helpers on real segments: the same bytes again is
success; other bytes, the header of another segment or of another system are
refused and nothing is replaced; restore-wal exits 1 for a file not archived
and 126 when the archive cannot be read. It takes a base backup (status
file), commits rows before and after a recorded target time, and one more
row after the last archived segment; `check` passes (status file) and fails
on a folder that is not the archive. A restore to the end of the archive
holds every archived row and not that last one. prepare-restore refuses a
time without an offset, a non-empty folder, a moment before every base
backup and a port in use; then builds a restore to the target, which is
started on another port and pauses there with exactly the rows committed up
to the target. It is promoted, and the database taken out with backup_lab.py
and put into the first cluster with restore_lab.py, as the deployment guide
says; neither restore wrote into the archive. A second base backup with
--keep 1 removes the first and the WAL before it. With archiving broken,
`check` exits 1 and a base backup is kept but prunes nothing (exit 1), and
both status files say so; `check` also fails on a base backup damaged since,
or older than --max-base-age. Exits non-zero on the first problem.
"""
import argparse
import ctypes
import glob
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
sys.path.insert(0, TOOLS)

import pitr_lab  # noqa: E402

PROGRAMS = ("initdb", "pg_ctl", "postgres", "psql", "pg_basebackup", "pg_verifybackup",
            "pg_waldump")
EXE = ".exe" if os.name == "nt" else ""
STATUS_KEYS = ["format", "task", "host", "started_at", "finished_at", "exit_code", "ok",
               "summary", "stale_after_hours"]


def fail(msg):
    sys.exit("check_pitr: " + msg)


def find_pg_bin(given):
    def complete(folder):
        return folder and all(os.path.isfile(os.path.join(folder, p + EXE)) for p in PROGRAMS)

    if given:
        if not complete(given):
            fail("--pg-bin %s lacks one of %s" % (given, ", ".join(PROGRAMS)))
        return given
    candidates = []
    if shutil.which("pg_config"):
        out = subprocess.run(["pg_config", "--bindir"], capture_output=True, text=True)
        candidates.append(out.stdout.strip())

    def version(path):
        return [int(n) for n in re.findall(r"\d+", path)]

    candidates += sorted(glob.glob("/usr/lib/postgresql/*/bin"), key=version, reverse=True)
    if shutil.which("initdb"):
        candidates.append(os.path.dirname(shutil.which("initdb")))
    candidates += sorted(glob.glob(r"C:\Program Files\PostgreSQL\*\bin"), key=version,
                         reverse=True)
    for folder in candidates:
        if complete(folder):
            return folder
    fail("no folder with %s found; pass --pg-bin" % ", ".join(PROGRAMS))


ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
ap.add_argument("--pg-bin", metavar="DIR", help="folder of the PostgreSQL programs")
args = ap.parse_args()
if hasattr(os, "geteuid") and os.geteuid() == 0:
    fail("run it as an account PostgreSQL accepts, not root (initdb refuses root)")
PG_BIN = find_pg_bin(args.pg_bin)
BASE_ENV = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
BASE_ENV.update(PGHOST="127.0.0.1", PGUSER="postgres", PGCLIENTENCODING="UTF8")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def program(name):
    return os.path.join(PG_BIN, name + EXE)


def run(cmd, port=None, check=True):
    env = dict(BASE_ENV)
    if port:
        env["PGPORT"] = str(port)
    proc = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding="utf-8")
    out = proc.stdout + proc.stderr
    if check and proc.returncode != 0:
        fail("%s exited %d: %s" % (" ".join(cmd[:3]), proc.returncode, out))
    return proc.returncode, out


def psql(port, sql, db="lab"):
    proc = subprocess.run([program("psql"), "-X", "-At", "-q", "-v", "ON_ERROR_STOP=1",
                           "-p", str(port), "-d", db, "-c", sql],
                          env=dict(BASE_ENV, PGPORT=str(port)), capture_output=True,
                          text=True, encoding="utf-8")
    if proc.returncode != 0:
        fail("psql on port %d: %s: %s" % (port, sql[:60], proc.stderr))
    return proc.stdout.strip()


def tool(name, *tool_args, port=None):
    return run([sys.executable, os.path.join(TOOLS, name + ".py"), *tool_args], port,
               check=False)


def pitr(*tool_args, port=None):
    return tool("pitr_lab", *tool_args, port=port)


def expect(result, code, text, what):
    got, out = result
    if got != code or text not in out:
        fail("%s: expected exit %d and %r, got exit %d: %s" % (what, code, text, got, out))
    return out


def wait_until(what, test, timeout=90):
    deadline = time.monotonic() + timeout
    while True:
        value = test()
        if value:
            return value
        if time.monotonic() > deadline:
            fail("timed out waiting for %s" % what)
        time.sleep(0.3)


def status_of(folder, task, code, stale, *texts):
    with open(os.path.join(folder, task + ".json"), encoding="utf-8") as src:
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
    if [n for n in os.listdir(folder) if n.endswith(".tmp")]:
        fail("a temporary status file was left in %s" % folder)
    return doc


def detail_of(folder, task):
    """The facts of FOLDER/<task>.detail.json, its envelope checked."""
    with open(os.path.join(folder, task + ".detail.json"), encoding="utf-8") as src:
        doc = json.load(src)
    if list(doc) != ["format", "task", "host", "started_at", "written_at", "facts"] \
            or doc["format"] != "caraslabdb-task-detail/1" or doc["task"] != task \
            or not isinstance(doc["facts"], dict):
        fail("%s.detail.json is %s" % (task, doc))
    with open(os.path.join(folder, task + ".json"), encoding="utf-8") as src:
        if json.load(src)["started_at"] != doc["started_at"]:
            fail("%s.detail.json is not of the run its status file is of" % task)
    return doc["facts"]


def sha(path):
    return pitr_lab.sha256_of(path)


tag = uuid.uuid4().hex[:8]
# Every path of the drill has a space in it, as "C:\Program Files" does.
work = tempfile.mkdtemp(prefix="check pitr.")
# Windows: mkdtemp lets in SYSTEM, Administrators and the owner, and initdb and
# pg_ctl run the server without the Administrators group (the owner, for an
# administrator): the account is granted by name, as on a server's folders.
pitr_lab.allow_this_account(work)
primary, archive, base, sock, status, out_dir, scratch = (
    os.path.join(work, n) for n in ("primary", "archive", "base", "sock", "status", "out",
                                    "scratch"))
for folder in (archive, base, sock, status, out_dir, scratch):
    os.mkdir(folder)          # inside work, which only this account may enter
port, port2 = free_port(), free_port()
while port2 == port:
    port2 = free_port()
conn = ["--pg-bin", PG_BIN, "-U", "postgres", "--host", "127.0.0.1", "--port", str(port)]
clusters = []


def names_in(at_port, db="lab"):
    rows = psql(at_port, "SELECT name FROM lab.project WHERE name LIKE 'pitr-%%-%s' "
                         "ORDER BY name" % tag, db)
    return rows.split("\n") if rows else []


def add_row(kind, n=1):
    for i in range(n):              # one transaction each
        psql(port, "INSERT INTO lab.project (name) VALUES ('pitr-%s%d-%s')" % (kind, i, tag))
    return ["pitr-%s%d-%s" % (kind, i, tag) for i in range(n)]


def switch_and_archive():
    """Switch to a new segment and wait until the archive holds the old one."""
    segment = psql(port, "SELECT pg_walfile_name(pg_switch_wal())", "postgres")
    wait_until("segment %s in the archive" % segment,
               lambda: os.path.isfile(os.path.join(archive, segment)))
    return segment


def start(data, logname):
    clusters.append(data)
    # pg_ctl's own output goes to a file, never a pipe: on Windows the server
    # inherits the pipe, and reading it to its end would wait for the server.
    ctl_out = os.path.join(work, logname + ".pg_ctl")
    with open(ctl_out, "wb") as sink:
        proc = subprocess.run([program("pg_ctl"), "-D", data, "-l", os.path.join(work, logname),
                               "-w", "-t", "120", "start"], env=dict(BASE_ENV),
                              stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.STDOUT)
    if proc.returncode != 0:
        with open(ctl_out, encoding="utf-8", errors="replace") as src:
            fail("pg_ctl start exited %d: %s" % (proc.returncode, src.read()))


def stop(data):
    run([program("pg_ctl"), "-D", data, "-m", "fast", "-w", "stop"])
    clusters.remove(data)


def server_log(logname):
    try:
        with open(os.path.join(work, logname), encoding="utf-8", errors="replace") as src:
            return src.read()[-3000:]
    except OSError:
        return "(no log)"


def wait_for_restore(data, logname, sql, wanted, what):
    """Wait until SQL gives WANTED on the restored server at port2; fail with
    its log if it stops (as it does when recovery cannot reach its target)."""
    def reached():
        proc = subprocess.run([program("psql"), "-X", "-At", "-q", "-p", str(port2), "-d",
                               "postgres", "-c", sql], env=dict(BASE_ENV, PGPORT=str(port2)),
                              capture_output=True, text=True, encoding="utf-8")
        if proc.returncode == 0:
            return proc.stdout.strip() == wanted
        running = subprocess.run([program("pg_ctl"), "-D", data, "status"],
                                 capture_output=True).returncode == 0
        if not running:
            clusters.remove(data)
            fail("the restored server stopped before %s; its log:\n%s"
                 % (what, server_log(logname)))
        return False
    wait_until(what, reached)


# The archive_command a Windows server gets: every path in double quotes for
# cmd.exe, every backslash doubled for postgresql.conf; this is the line
# deployment-windows.md shows. A pure string rule, checked here off Windows.
real_os_name = pitr_lab.os.name
pitr_lab.os.name = "nt"
try:
    windows = pitr_lab.conf_value(pitr_lab.command_line(
        [r"C:\Program Files\Python312\python.exe", r"C:\src\CarasLabDB\tools\pitr_lab.py",
         "archive-wal", r"\\fileserver\labshare\caraslabdb-wal"], ["%p", "%f"]))
    refused = None
    try:
        pitr_lab.command_line([r"C:\100%\python.exe"], [])
    except pitr_lab.Fail as exc:
        refused = str(exc)
finally:
    pitr_lab.os.name = real_os_name
WINDOWS_LINE = (r"""'"C:\\Program Files\\Python312\\python.exe" """
                r""""C:\\src\\CarasLabDB\\tools\\pitr_lab.py" archive-wal """
                r""""\\\\fileserver\\labshare\\caraslabdb-wal" "%p" "%f"'""")
if windows != WINDOWS_LINE:
    fail("the Windows archive_command is %s, not %s" % (windows, WINDOWS_LINE))
with open(os.path.join(ROOT, "design_docs", "deployment-windows.md"), encoding="utf-8") as src:
    if "\narchive_command = %s\n" % WINDOWS_LINE not in src.read():
        fail("deployment-windows.md does not show the archive_command line %s" % WINDOWS_LINE)
if not refused or "cmd.exe" not in refused:
    fail("a Windows path with %% was not refused: %s" % refused)
if pitr_lab.conf_value("/a b/it's 100%") != "'/a b/it''s 100%'":
    fail("conf_value does not double a single quote")
# command_line quotes by os.name, so the POSIX rule is checked with os.name
# set to "posix", as the Windows rule above is with "nt" (a pure string rule).
pitr_lab.os.name = "posix"
try:
    posix = pitr_lab.command_line(["/opt/x y/python3", "/srv/100%/t.py"], ["%p"])
finally:
    pitr_lab.os.name = real_os_name
if posix != """'/opt/x y/python3' /srv/100%%/t.py "%p\"""":
    fail("a POSIX command line is %s" % posix)

def acl(path, *changes):
    """Windows: icacls on PATH; its listing, when no CHANGES are given."""
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "icacls.exe")
    return run([exe, path, *changes])[1]


def shown(path):
    """PATH as prepare-restore writes it into the command it prints."""
    return '"%s"' % path if os.name == "nt" else shlex.quote(path)


# What prepare-restore does on Windows alone, as calls (checked here off
# Windows): the account that builds a data directory is granted it by its SID.
class Ran:
    def __init__(self, out):
        self.returncode, self.stdout, self.stderr = 0, out, b""


calls = []
real_run = pitr_lab.subprocess.run
pitr_lab.os.name = "nt"
pitr_lab.subprocess.run = lambda cmd, **kw: calls.append(cmd) or Ran(
    b'"lab\\someone","S-1-5-21-1-2-3-1001"\r\n' if "whoami" in cmd[0] else b"")
try:
    pitr_lab.allow_this_account("restored")
finally:
    pitr_lab.os.name = real_os_name
    pitr_lab.subprocess.run = real_run
if len(calls) != 2 or "icacls" not in calls[1][0] \
        or calls[1][1:] != ["restored", "/grant", "*S-1-5-21-1-2-3-1001:(OI)(CI)F"]:
    fail("the grant on Windows is made as %s" % calls)

try:
    # -- The helpers, before any server: refusals that need no segment.
    expect(pitr("archive-wal", archive, os.path.join(scratch, "000000010000000000000001"),
                "000000010000000000000001"), 1, "has no .caraslabdb-wal-archive.json",
           "archive-wal into a folder without the marker")
    expect(pitr("archive-wal", archive, "pg_wal/notawal", "notawal"), 2, "expects",
           "archive-wal with a name that is no WAL file")
    expect(pitr("restore-wal", archive, "000000010000000000000001",
                os.path.join(scratch, "x")), 126, "recovery stops",
           "restore-wal from a folder without the marker")
    expect(pitr("restore-wal", archive, "../../etc/passwd", os.path.join(scratch, "x")), 126,
           "not a WAL file name", "restore-wal with a name that is no WAL file")
    expect(pitr("restore-wal", archive), 126, "", "restore-wal with too few arguments")

    # -- A cluster that archives through the helper.
    run([program("initdb"), "-D", primary, "-U", "postgres", "--auth=trust", "-E", "UTF8",
         "--locale=C"])
    with open(os.path.join(primary, "postgresql.conf"), "a", encoding="utf-8") as conf:
        conf.write("\nport = %d\nlisten_addresses = '127.0.0.1'\n"
                   "unix_socket_directories = %s\narchive_mode = on\narchive_timeout = 3600\n"
                   "archive_command = %s\n"
                   % (port, pitr_lab.conf_value("" if os.name == "nt" else sock),
                      pitr_lab.conf_value(pitr_lab.archive_command(archive))))
    start(primary, "primary.log")
    system = psql(port, "SELECT system_identifier FROM pg_control_system()", "postgres")

    expect(pitr("init-archive", os.path.join(work, "no-such-folder"), *conn), 1,
           "does not exist", "init-archive of a folder that does not exist")
    printed = expect(pitr("init-archive", archive, *conn), 0, "is now the WAL archive",
                     "init-archive")
    if pitr_lab.conf_value(pitr_lab.archive_command(archive)) not in printed:
        fail("init-archive did not print the archive_command line: %s" % printed)
    with open(os.path.join(archive, pitr_lab.MARKER), encoding="utf-8") as src:
        if json.load(src)["system_identifier"] != system:
            fail("the marker does not name the server's system identifier")
    expect(pitr("init-archive", archive, *conn), 0, "already", "init-archive again")
    with open(os.path.join(scratch, "a-file"), "w") as fh:
        fh.write("x")
    expect(pitr("init-archive", scratch, *conn), 1, "not empty",
           "init-archive of a folder that is not empty")
    os.remove(os.path.join(scratch, "a-file"))

    run([program("psql"), "-X", "-q", "-p", str(port), "-d", "postgres", "-c",
         "CREATE DATABASE lab"], port)
    for script in ("schema.sql", "grants.sql"):
        run([program("psql"), "-X", "-q", "-v", "ON_ERROR_STOP=1", "-p", str(port), "-d", "lab",
             "-f", os.path.join(ROOT, "design_docs", script)], port)

    # -- The helpers on a real segment.
    early = add_row("early")
    segment = switch_and_archive()
    archived = os.path.join(archive, segment)
    original = sha(archived)
    same_bytes = os.path.join(scratch, segment)
    shutil.copyfile(archived, same_bytes)
    expect(pitr("archive-wal", archive, same_bytes, segment), 0, "",
           "archive-wal of a segment already archived with the same bytes")
    other_bytes = same_bytes
    with open(other_bytes, "r+b") as fh:
        fh.seek(1000)
        byte = fh.read(1)
        fh.seek(1000)
        fh.write(bytes([byte[0] ^ 0xFF]))
    expect(pitr("archive-wal", archive, other_bytes, segment), 1, "never overwritten",
           "archive-wal of other bytes under an archived name")
    if sha(archived) != original:
        fail("archive-wal replaced an archived segment")
    seg_size = int(psql(port, "SELECT setting FROM pg_settings WHERE name = 'wal_segment_size'",
                        "postgres"))
    later_name = pitr_lab.segment_name(1, pitr_lab.segment_number(segment, seg_size) + 50,
                                       seg_size)
    renamed = os.path.join(scratch, later_name)
    shutil.copyfile(archived, renamed)
    expect(pitr("archive-wal", archive, renamed, later_name), 1, "not where segment",
           "archive-wal of a segment under another segment's name")
    if os.path.exists(os.path.join(archive, later_name)):
        fail("a segment with the header of another was archived")
    foreign = os.path.join(work, "foreign-archive")
    os.mkdir(foreign)
    with open(os.path.join(foreign, pitr_lab.MARKER), "w", encoding="utf-8") as fh:
        json.dump({"format": pitr_lab.MARKER_FORMAT, "system_identifier": "42"}, fh)
    expect(pitr("archive-wal", foreign, archived, segment), 1, "database system",
           "archive-wal of a segment of another system")
    restored_file = os.path.join(scratch, "RECOVERYXLOG")
    expect(pitr("restore-wal", archive, segment, restored_file), 0, "", "restore-wal")
    if sha(restored_file) != original:
        fail("restore-wal did not copy the segment exactly")
    expect(pitr("restore-wal", archive, later_name, restored_file), 1, "not in the archive",
           "restore-wal of a segment not archived")
    os.remove(restored_file)

    # -- Base backup 1.
    expect(pitr("base-backup", base, "--archive-dir", archive, *conn, "--status-dir",
           status), 0, "verified by pg_verifybackup", "the first base backup")
    first = sorted(n for n in os.listdir(base) if n.startswith("base_"))
    if len(first) != 1 or os.listdir(base) != first:
        fail("the base backup folder holds %s" % os.listdir(base))
    status_of(status, "base_backup", 0, 192, first[0], "verified by pg_verifybackup")
    facts = detail_of(status, "base_backup")
    if facts["name"] != first[0] or facts["verified"] is not True \
            or facts["archive_has_last_segment"] is not True \
            or [b["name"] for b in facts["backups"]] != first:
        fail("base_backup.detail.json says %s" % facts)
    # The backup has the permissions of the folder it is in: on Windows the
    # grants made there reach it (inherited entries), elsewhere it is private.
    made = os.path.join(base, first[0])
    if os.name == "nt":
        if "(I)" not in acl(made):
            fail("the base backup does not inherit its folder's permissions: %s" % acl(made))
    elif os.stat(made).st_mode & 0o777 != 0o700:
        fail("the base backup is mode %o" % (os.stat(made).st_mode & 0o777))
    with open(os.path.join(base, first[0], "backup.json"), encoding="utf-8") as src:
        info1 = json.load(src)
    if info1["system_identifier"] != system or not info1["verified"]:
        fail("backup.json is %s" % info1)

    # -- Rows before and after a target time, the target by the server's clock.
    before = add_row("before", 3)
    time.sleep(1.5)
    target = psql(port, "SELECT to_char(clock_timestamp() AT TIME ZONE 'UTC', "
                        "'YYYY-MM-DD\"T\"HH24:MI:SS.US\"+00:00\"')", "postgres")
    time.sleep(1.5)
    after = add_row("after", 2)
    switch_and_archive()
    unarchived = add_row("unarchived")
    open_segment = psql(port, "SELECT pg_walfile_name(pg_current_wal_lsn())", "postgres")

    # -- The check: healthy (status file), and refused for another folder.
    expect(pitr("check", base, "--archive-dir", archive, *conn, "--status-dir", status), 0,
           "healthy", "check of a healthy archive")
    status_of(status, "wal_check", 0, 26, "healthy", "verified again",
              "the header of each of them is its own")
    facts = detail_of(status, "wal_check")
    if facts["problems"] or facts["caught_up"] is not False or facts["segments"] < 1 \
            or facts["segment_headers_checked"] != facts["segments"] \
            or facts["segment_headers_wrong"] != 0 or facts["segments_missing"] != 0 \
            or [b["name"] for b in facts["backups"]] != first \
            or not facts["newest_base_verified_at"] \
            or facts["recoverable_from"] != info1["finished_at"]:
        fail("wal_check.detail.json says %s" % facts)

    # An archived segment whose header is not its own (cut short, overwritten,
    # another file under its name) is found by the check, not first by a
    # recovery: here the base backup's first segment, in a copy of the archive.
    archive_bad = os.path.join(work, "archive bad")
    shutil.copytree(archive, archive_bad)
    with open(os.path.join(archive_bad, info1["start_wal_file"]), "r+b") as fh:
        fh.write(b"\0" * 64)
    expect(pitr("check", base, "--archive-dir", archive_bad, *conn, "--status-dir", status), 1,
           "not what their names say", "check of an archive with a damaged segment")
    facts = detail_of(status, "wal_check")
    if facts["segment_headers_wrong"] != 1 or len(facts["problems"]) != 1:
        fail("wal_check.detail.json of a damaged archive says %s" % facts)
    shutil.rmtree(archive_bad)

    # --verify-base-every: the base backup is read again only when the last
    # reading that passed is older; one that failed is read at every check.
    record = os.path.join(base, first[0], pitr_lab.VERIFY_INFO)
    with open(record, encoding="utf-8") as src:
        if json.load(src)["problem"] is not None:
            fail("%s does not say that the base backup verified" % record)
    spoiled = os.path.join(work, "spoiled")
    shutil.copytree(base, spoiled)
    with open(os.path.join(spoiled, first[0], "data", "PG_VERSION"), "a") as fh:
        fh.write("\n")
    expect(pitr("check", spoiled, "--archive-dir", archive, *conn, "--verify-base-every", "24"),
           0, "verified again at", "check within --verify-base-every of a reading that passed")
    expect(pitr("check", spoiled, "--archive-dir", archive, *conn), 1, "does not verify",
           "check of a base backup damaged since, read again")
    expect(pitr("check", spoiled, "--archive-dir", archive, *conn, "--verify-base-every", "24"),
           1, "does not verify", "check after a reading that failed, within --verify-base-every")
    shutil.rmtree(spoiled)
    expect(pitr("check", base, "--archive-dir", scratch, *conn, "--status-dir", status,
                "--status-stale-hours", "30"), 1, "has no .caraslabdb-wal-archive.json",
           "check against a folder that is not the archive")
    status_of(status, "wal_check", 1, 30, "ERROR")

    # -- prepare-restore refuses what it cannot do right.
    restored = os.path.join(work, "restored")
    goal = ["--archive-dir", archive, "--new-port", str(port2), "--pg-bin", PG_BIN]
    expect(pitr("prepare-restore", base, restored, "--target-time", target[:-6], *goal), 2,
           "no UTC offset", "prepare-restore to a time without an offset")
    occupied = os.path.join(work, "occupied")
    os.mkdir(occupied)
    with open(os.path.join(occupied, "PG_VERSION"), "w") as fh:
        fh.write("16\n")
    expect(pitr("prepare-restore", base, occupied, "--target-time", target, *goal), 1,
           "not empty", "prepare-restore into a folder that is not empty")
    if os.listdir(occupied) != ["PG_VERSION"]:
        fail("prepare-restore wrote into a folder that was not empty")
    expect(pitr("prepare-restore", base, restored, "--target-time", info1["started_at"],
                *goal), 1, "ended before", "prepare-restore to before every base backup")
    expect(pitr("prepare-restore", base, restored, "--target-time", target, "--archive-dir",
                archive, "--new-port", str(port), "--pg-bin", PG_BIN), 1, "answers on port",
           "prepare-restore to a port in use")
    if os.path.exists(restored):
        fail("a refused prepare-restore left %s" % restored)

    # -- To the end of the archive: every archived row, not the one after it.
    holder = os.path.join(work, "restores")
    os.mkdir(holder)
    if os.name == "nt" and ctypes.windll.shell32.IsUserAnAdmin():
        # A folder that lets an administrator in through that group only: the
        # server pg_ctl starts reads its data only by prepare-restore's grant.
        acl(holder, "/inheritance:r", "/grant:r", "*S-1-5-32-544:(OI)(CI)F",
            "*S-1-5-18:(OI)(CI)F")
    restored_end = os.path.join(holder, "restored_end")
    expect(pitr("prepare-restore", base, restored_end, "--end-of-archive", *goal), 0,
           "pg_ctl -D %s -l %s start" % (shown(restored_end), shown(os.path.join(
               restored_end, "restore.log"))), "prepare-restore to the end of the archive")
    if os.name != "nt" and os.stat(restored_end).st_mode & 0o777 != 0o700:
        fail("the restored data directory is mode %o" % (os.stat(restored_end).st_mode & 0o777))
    start(restored_end, "restored_end.log")
    wait_for_restore(restored_end, "restored_end.log", "SELECT NOT pg_is_in_recovery()", "t",
                     "the restore to the end to open")
    got = names_in(port2)
    if got != sorted(early + before + after):
        fail("the restore to the end of the archive holds %s, expected %s (not %s)"
             % (got, sorted(early + before + after), unarchived))
    stop(restored_end)
    if os.path.exists(os.path.join(archive, open_segment)):
        fail("segment %s, which holds the row written after the last switch, was archived "
             "meanwhile: the assertion above proves nothing" % open_segment)

    # -- The restore to the target: it pauses there with exactly the rows up to it.
    expect(pitr("prepare-restore", base, restored, "--target-time", target, *goal), 0,
           "to be recovered to", "prepare-restore to the target")
    with open(os.path.join(restored, "postgresql.auto.conf"), encoding="utf-8") as src:
        auto = src.read()
    for line in ("port = %d" % port2, "archive_mode = off", "recovery_target_action = 'pause'",
                 "recovery_target_time = '"):
        if line not in auto:
            fail("postgresql.auto.conf of the restore lacks %r" % line)
    if not os.path.isfile(os.path.join(restored, "recovery.signal")):
        fail("the restore has no recovery.signal")
    start(restored, "restored.log")
    wait_for_restore(restored, "restored.log", "SELECT pg_get_wal_replay_pause_state()",
                     "paused", "the restore to pause at its target")
    got = names_in(port2)
    if got != sorted(early + before):
        fail("the restore to %s holds %s, expected %s; its log: %s"
             % (target, got, sorted(early + before), server_log("restored.log")))

    # Promoted, then the database is taken out with the existing tools.
    psql(port2, "SELECT pg_wal_replay_resume()", "postgres")
    wait_for_restore(restored, "restored.log", "SELECT NOT pg_is_in_recovery()", "t",
                     "the restore to be promoted")
    expect(tool("backup_lab", "--pg-bin", PG_BIN, "-U", "postgres", "--host", "127.0.0.1",
                "--port", str(port2), "-d", "lab", out_dir), 0, "backup_lab: OK",
           "backup_lab.py of the restored cluster")
    dump = glob.glob(os.path.join(out_dir, "lab_*.dump"))
    expect(tool("restore_lab", "--pg-bin", PG_BIN, "-U", "postgres", "--host", "127.0.0.1",
                "--port", str(port), dump[0], "lab_recovered"), 0, "restore_lab: OK",
           "restore_lab.py of that set into the first cluster")
    if names_in(port, "lab_recovered") != sorted(early + before):
        fail("the database taken out of the restore holds %s" % names_in(port, "lab_recovered"))
    stop(restored)
    if [n for n in os.listdir(archive) if not n.startswith(("00000001", "."))]:
        fail("a restored cluster wrote into the archive: %s" % sorted(os.listdir(archive)))

    # -- Base backup 2 with --keep 1: the first and the WAL before the second go.
    expect(pitr("base-backup", base, "--archive-dir", archive, "--keep", "1", *conn,
                "--status-dir", status), 0, "removed 1 older base backup(s)",
           "the second base backup")
    second = sorted(n for n in os.listdir(base) if n.startswith("base_"))
    if len(second) != 1 or second == first:
        fail("after the second base backup with --keep 1 the folder holds %s" % second)
    with open(os.path.join(base, second[0], "backup.json"), encoding="utf-8") as src:
        info2 = json.load(src)
    older = [n for n in os.listdir(archive) if pitr_lab.SEGMENT.match(n)
             and n[8:24] < info2["start_wal_file"][8:24]]
    if older:
        fail("WAL older than the kept base backup stayed: %s" % older)
    expect(pitr("check", base, "--archive-dir", archive, *conn), 0, "healthy",
           "check after the second base backup")
    expect(pitr("prepare-restore", base, os.path.join(work, "too_early"), "--target-time",
                target, *goal), 1, "ended before",
           "prepare-restore to a moment whose base backup was pruned")

    # -- Archiving broken: check fails, and a base backup prunes nothing.
    psql(port, "ALTER SYSTEM SET archive_command = %s"
         % pitr_lab.conf_value(pitr_lab.archive_command(os.path.join(work, "gone"))),
         "postgres")
    psql(port, "SELECT pg_reload_conf()", "postgres")
    time.sleep(1)
    add_row("broken")
    psql(port, "SELECT pg_switch_wal()", "postgres")
    wait_until("archiving to fail", lambda: psql(
        port, "SELECT last_failed_time > coalesce(last_archived_time, '-infinity') "
              "FROM pg_stat_archiver", "postgres") == "t")
    expect(pitr("check", base, "--archive-dir", archive, *conn, "--status-dir", status), 1,
           "has not succeeded since", "check with archiving broken")
    status_of(status, "wal_check", 1, 26, "has not succeeded since")
    expect(pitr("base-backup", base, "--archive-dir", archive, "--keep", "1", "--archive-wait",
                "3", *conn, "--status-dir", status), 1, "nothing was pruned",
           "a base backup with archiving broken")
    status_of(status, "base_backup", 1, 192, "nothing was pruned")
    if len([n for n in os.listdir(base) if n.startswith("base_")]) != 2:
        fail("a base backup with archiving broken pruned: %s" % os.listdir(base))

    # -- check reads the newest base backup again, and holds it to its age.
    damaged = os.path.join(work, "damaged")
    shutil.copytree(base, damaged)
    newest = sorted(n for n in os.listdir(damaged) if n.startswith("base_"))[-1]
    with open(os.path.join(damaged, newest, "data", "PG_VERSION"), "a") as fh:
        fh.write("\n")
    expect(pitr("check", damaged, "--archive-dir", archive, *conn), 1, "does not verify",
           "check of a base backup damaged since")
    shutil.rmtree(damaged)
    shutil.copytree(base, damaged)
    for day, name in enumerate(sorted(n for n in os.listdir(damaged) if n.startswith("base_"))):
        info_path = os.path.join(damaged, name, "backup.json")
        with open(info_path, encoding="utf-8") as src:
            aged = json.load(src)
        aged["finished_at"] = "2020-01-0%dT00:00:00.000000+00:00" % (day + 1)
        with open(info_path, "w", encoding="utf-8") as dst:
            json.dump(aged, dst)
    expect(pitr("check", damaged, "--archive-dir", archive, *conn, "--max-base-age", "24"), 1,
           "the newest base backup %s is" % newest, "check of a base backup older than allowed")
finally:
    for data in list(clusters):
        subprocess.run([program("pg_ctl"), "-D", data, "-m", "immediate", "-w", "stop"],
                       capture_output=True)
    shutil.rmtree(work, ignore_errors=True)

print("check_pitr: OK (PostgreSQL programs in %s)" % PG_BIN)

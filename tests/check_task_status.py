#!/usr/bin/env python3
"""Check of `tools/task_status.py check`, which reads the scheduled tasks'
status files back and says which one needs somebody.

    python tests/check_task_status.py

No database and no network: status files written by hand into a temporary
folder, one for each state (ok, failed, stale, both, missing, unreadable),
and a small SMTP server of its own on 127.0.0.1 that keeps what it is sent.
The files the writer makes are read back too, so the two cannot drift apart.
Standard library only. Exits non-zero on the first problem.
"""
import datetime
import email
import email.policy
import json
import os
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "tools", "task_status.py")
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

import task_status  # noqa: E402

received = []       # (recipients, message) of every mail the server below got


def fail(msg):
    sys.exit("check_task_status: " + msg)


class Smtp(socketserver.StreamRequestHandler):
    """Enough of SMTP for smtplib to hand over a message."""

    def say(self, line):
        self.wfile.write((line + "\r\n").encode("ascii"))

    def handle(self):
        self.say("220 check ESMTP")
        recipients = []
        for raw in self.rfile:
            command = raw.decode("ascii", "replace").strip()
            verb = command.split(" ", 1)[0].upper()
            if verb == "RCPT":
                recipients.append(command.split(":", 1)[1].strip(" <>"))
            if verb == "DATA":
                self.say("354 go on")
                lines = []
                for line in self.rfile:
                    if line == b".\r\n":
                        break
                    lines.append(line[1:] if line.startswith(b".") else line)
                received.append((recipients, email.message_from_bytes(
                    b"".join(lines), policy=email.policy.default)))
                self.say("250 kept")
            elif verb == "QUIT":
                self.say("221 bye")
                return
            else:
                self.say("250 ok")


def run(*args):
    proc = subprocess.run([sys.executable, TOOL, *args], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def write(folder, name, code=0, hours_ago=1.0, **changes):
    """A status file as the contract has it, finished HOURS_AGO."""
    finished = task_status.utc_now() - datetime.timedelta(hours=hours_ago)
    document = task_status.status_document(name, finished, code, "summary of " + name,
                                           finished_at=finished)
    document.update(changes)
    with open(os.path.join(folder, name + ".json"), "w", encoding="utf-8") as out:
        json.dump(document, out)


def line_of(out, task):
    found = [line for line in out.splitlines() if line.startswith(task + ": ")]
    if len(found) != 1:
        fail("%d lines for %s in:\n%s" % (len(found), task, out))
    return found[0]


server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Smtp)
server.daemon_threads = True
threading.Thread(target=server.serve_forever, daemon=True).start()
mail = ("--mail-to", "admin@example.edu", "--smtp", "127.0.0.1:%d" % server.server_address[1])
all_tasks = list(task_status.DEFAULT_STALE_HOURS)

# The names are shared with the tools and the dashboard: add, never rename.
if list(task_status.DEFAULT_STALE_HOURS.items()) != [
        ("backup", 26), ("backup_check", 26), ("backup_copy_check", 26), ("restore_drill", 192),
        ("verify_artifacts", 192), ("base_backup", 192),
        ("wal_check", 26), ("forms_csv_rebuild", 26), ("schema_drift", 26), ("nas_search", 26),
        ("nas_search_check", 26), ("integrity_check", 26)]:
    fail("the tasks and their defaults are %s" % task_status.DEFAULT_STALE_HOURS)
# Known, and expected only where a deployment names it.
if task_status.OPTIONAL_STALE_HOURS != {"master_log_sync": 26, "backup_pull": 26}:
    fail("the tasks run for a time only are %s" % task_status.OPTIONAL_STALE_HOURS)

with tempfile.TemporaryDirectory() as folder:
    # Every task written by the writer itself, all fine: exit 0, no mail.
    for task in all_tasks:
        task_status.write_status(folder, task, task_status.utc_now(), 0, "fine")
    code, out, err = run("check", "--status-dir", folder, *mail)
    if code != 0 or received or err:
        fail("all tasks ok gave exit %d, %d mail(s): %s%s" % (code, len(received), out, err))
    for task in all_tasks:
        if not line_of(out, task).startswith(task + ": ok"):
            fail("an ok task is reported as: " + line_of(out, task))

    # --mail-always: the report is sent although nothing is wrong, so that its
    # absence says the check or the mail stopped working.
    code, out, err = run("check", "--status-dir", folder, *mail, "--mail-always")
    if code != 0 or len(received) != 1 or err:
        fail("--mail-always with all tasks ok gave exit %d, %d mail(s): %s%s"
             % (code, len(received), out, err))
    recipients, message = received.pop()
    if "all %d scheduled task(s) are ok" % len(all_tasks) not in message["Subject"] \
            or "backup: ok" not in message.get_content():
        fail("the mail of --mail-always is %s" % message)
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        gone = closed.getsockname()[1]
    code, out, err = run("check", "--status-dir", folder, "--mail-to", "admin@example.edu",
                         "--smtp", "127.0.0.1:%d" % gone, "--mail-always")
    if code != 1 or "could not be sent" not in err:
        fail("--mail-always to a server that is not there gave exit %d: %s%s" % (code, out, err))
    code, out, err = run("check", "--status-dir", folder, "--mail-always")
    if code != 2:
        fail("--mail-always without --mail-to gave exit %d: %s%s" % (code, out, err))

    # A task's detail file: beside its status file, of the same run, and no
    # task of its own for the check.
    def body(this_run, _argv):
        this_run.status_dir = folder
        this_run.summary = "fine"
        this_run.detail = {"set": "lab_20261224_023000", "rows": 12, "sets": [{"n": 1}],
                           "copy_to": None, "read_back": True}
        return 0

    if task_status.run_task("backup", body, []) != 0:
        fail("a task with a detail did not return its exit code")
    with open(os.path.join(folder, "backup.detail.json"), encoding="utf-8") as src:
        detail = json.load(src)
    with open(os.path.join(folder, "backup.json"), encoding="utf-8") as src:
        status_doc = json.load(src)
    if list(detail) != ["format", "task", "host", "started_at", "written_at", "facts"] \
            or detail["format"] != "caraslabdb-task-detail/1" or detail["task"] != "backup" \
            or detail["started_at"] != status_doc["started_at"] \
            or detail["facts"]["sets"] != [{"n": 1}] or detail["facts"]["copy_to"] is not None:
        fail("backup.detail.json is %s" % detail)
    for bad in ({"hours": 1.5}, {"n": 2 ** 53}, ["a list"], {"x": {1: "key"}}, {"x": b"bytes"}):
        if task_status.write_detail(folder, "backup", task_status.utc_now(), bad) is not None:
            fail("a detail of %r was written" % (bad,))
    with open(os.path.join(folder, "backup.detail.json"), encoding="utf-8") as src:
        if json.load(src) != detail:
            fail("a detail that was refused replaced the file")
    if [name for name in os.listdir(folder) if name.endswith(".tmp")]:
        fail("a temporary file was left in %s" % folder)
    code, out, err = run("check", "--status-dir", folder)
    if code != 0 or "detail" in out:
        fail("a detail file changed the check (exit %d): %s%s" % (code, out, err))

    if "master_log_sync" in out:
        fail("a task run for a time only is expected by default: " + out)
    task_status.write_status(folder, "master_log_sync", task_status.utc_now(), 1, "2 held")
    code, out, err = run("check", "--status-dir", folder)
    if code != 0 or "master_log_sync" in out:
        fail("the file of a task that is not expected gave exit %d: %s%s" % (code, out, err))
    code, out, err = run("check", "--status-dir", folder, "--expect", "backup", "master_log_sync")
    if code != 1 or "failed with exit code 1: 2 held" not in line_of(out, "master_log_sync"):
        fail("--expect master_log_sync gave exit %d: %s%s" % (code, out, err))
    os.remove(os.path.join(folder, "master_log_sync.json"))

    # A summary that quotes a file name that is not UTF-8 is still written.
    if task_status.write_status(folder, "nas_search", task_status.utc_now(), 2,
                                "no folder /x/\udcff here") is None:
        fail("a summary with a surrogate was not written")
    code, out, err = run("check", "--status-dir", folder, "--expect", "nas_search")
    if code != 1 or "failed with exit code 2: no folder /x/\\udcff here" not in out:
        fail("a summary with a surrogate reads back as: %s%s" % (out, err))
    write(folder, "nas_search")

    # One of each state.
    write(folder, "backup", code=1, summary="ERROR: pg_dump of lab failed")
    write(folder, "backup_check", hours_ago=27)                     # 26 h
    write(folder, "verify_artifacts", hours_ago=191)                # 192 h: still fine
    write(folder, "base_backup", code=3, hours_ago=500)
    os.remove(os.path.join(folder, "wal_check.json"))
    with open(os.path.join(folder, "forms_csv_rebuild.json"), "w", encoding="utf-8") as out_file:
        out_file.write('{"format": "caraslabdb-task-status/1", "task"')
    write(folder, "schema_drift", finished_at="2026-12-01T00:00:00")     # no zone
    code, out, err = run("check", "--status-dir", folder, *mail, "--mail-from",
                         "server@example.edu")
    if code != 1 or err:
        fail("problems gave exit %d: %s%s" % (code, out, err))
    for task, said in (("backup", "failed with exit code 1: ERROR: pg_dump of lab failed"),
                       ("backup_check", "stale: no new file for 27.0 h (stale after 26 h)"),
                       ("verify_artifacts", "ok, 191.0 h ago"),
                       ("base_backup", "failed with exit code 3, and no new file for 500.0 h"),
                       ("wal_check", "missing"),
                       ("forms_csv_rebuild", "unreadable"),
                       ("schema_drift", "unreadable")):
        if said not in line_of(out, task):
            fail("%s is reported as %r, not %r" % (task, line_of(out, task), said))
    if len(received) != 1:
        fail("%d mails were sent" % len(received))
    recipients, message = received.pop()
    body = message.get_content()
    if recipients != ["admin@example.edu"] or message["From"] != "server@example.edu" \
            or "6 scheduled task(s) need attention" not in message["Subject"]:
        fail("the mail went to %s: %s" % (recipients, message))
    for text in out.splitlines():
        if text not in body:
            fail("the mail lacks the line %r:\n%s" % (text, body))

    # --expect: only those, and a file of another task is not one of them.
    code, out, err = run("check", "--status-dir", folder, "--expect", "verify_artifacts")
    if code != 0 or len(out.splitlines()) != 1:
        fail("--expect of an ok task gave exit %d: %s%s" % (code, out, err))
    write(folder, "wal_check", task="backup")
    code, out, err = run("check", "--status-dir", folder, "--expect", "verify_artifacts",
                         "--expect", "wal_check", "no_such_task")
    if code != 1 or "it is the file of task 'backup'" not in line_of(out, "wal_check") \
            or "missing" not in line_of(out, "no_such_task") or len(out.splitlines()) != 3:
        fail("--expect gave exit %d: %s%s" % (code, out, err))
    for change in ({"format": "caraslabdb-task-status/2"}, {"exit_code": "0"},
                   {"stale_after_hours": 0}):
        write(folder, "wal_check", **change)
        code, out, err = run("check", "--status-dir", folder, "--expect", "wal_check")
        if code != 1 or "unreadable" not in out:
            fail("a file with %s gave exit %d: %s%s" % (change, code, out, err))

    # A folder that is not there is every task missing, not a success.
    code, out, err = run("check", "--status-dir", os.path.join(folder, "no-such"))
    if code != 1 or out.count(": missing: ") != len(all_tasks):
        fail("a status folder that does not exist gave exit %d: %s%s" % (code, out, err))

    # A report that cannot be sent is said on stderr, and the run fails.
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
    code, out, err = run("check", "--status-dir", folder, "--expect", "backup", "--mail-to",
                         "admin@example.edu", "--smtp", "127.0.0.1:%d" % port)
    if code != 1 or "could not be sent" not in err or "failed with exit code 1" not in out:
        fail("a mail server that is not there gave exit %d: %s%s" % (code, out, err))
    # A server that offers no STARTTLS when it is asked for: nothing is sent.
    code, out, err = run("check", "--status-dir", folder, "--expect", "backup", *mail,
                         "--starttls")
    if code != 1 or "could not be sent" not in err or received:
        fail("--starttls without it offered gave exit %d: %s%s" % (code, out, err))

    for usage in ((), ("check",), ("check", "--status-dir", folder, "--mail-to", "a@b"),
                  ("check", "--status-dir", folder, "--smtp", "localhost"),
                  ("check", "--status-dir", folder, *mail[:2], "--smtp", "host:port"),
                  ("check", "--status-dir", folder, "--expect", "../backup")):
        code, out, err = run(*usage)
        if code != 2:
            fail("%s gave exit %d, not 2: %s%s" % (usage, code, out, err))

server.shutdown()
server.server_close()
print("check_task_status: OK")

#!/usr/bin/env python3
"""Mirror the lab's master log (a Google Sheet) into the database, one way.

For the transition only (design_docs/master-log-sync.md): while lab members
still keep the colony in the Sheet, the Sheet is where colony facts are
entered and it takes precedence; this tool brings the database in line with
it, on a schedule or by hand. It never writes to the Sheet and never deletes,
retracts or clears anything in the database. After the cut-over the task is
removed.

Where the colony is entered is the database's to say (lab.colony_entry, which
only its owner changes). While it says 'master_log' the database takes the
Sheet's facts from this tool's login and refuses them to members; while it says
'database', before the transition and after the cut-over, ``sync`` writes
nothing. ``check`` and ``verify`` work in both states and say which they found.

    python tools/sync_master_log.py check  --credentials KEY.json \\
        --snapshot-dir D --report-dir R
    python tools/sync_master_log.py sync   --credentials KEY.json \\
        --snapshot-dir D --report-dir R --log-file L --status-dir S
    python tools/sync_master_log.py verify --from-snapshot D/master_log_....json \\
        --sync-report R/..._master_log_sync.csv --report-dir R

Commands
--------
``check``   What a ``sync`` would add, change, hold and report. Writes nothing
            to the database and needs no more than ``lab_ro``. Of what the
            database will refuse it says what a read can tell: a protocol that
            is not registered, an experiment title or a marking, lab member,
            slide box or housing text its CHECK does not take. Any other
            refusal is known when a sync sends the record.
``sync``    Adds what the database does not have, record by record, each in
            its own transaction; changes a value that differs only where the
            value there is the sync's own (decided by the logins the database
            stamps), by the database's own correction paths, so the old value
            stays; reports everything else (tools/master_log/engine.py states
            the rules). A second run over the same Sheet writes nothing.
            ``--dry-run`` is ``check`` as the sync's own login.
``verify``  The reconciliation: reads back from the database as text and
            compares with the snapshot cell by cell, in both directions
            (tools/master_log/verify.py). For the cut-over.

Where the log comes from
------------------------
--credentials FILE     the key file of the service account the Sheet is shared
                       with (else GOOGLE_APPLICATION_CREDENTIALS)
--spreadsheet-id ID    the part of the Sheet's address between /d/ and /edit
                       (else CARASLABDB_MASTER_LOG_ID)
--snapshot-dir DIR     where what was read is saved, before it is judged
                       (tools/master_log/snapshot.py); required with the live
                       Sheet, must exist, and holds people's names. An answer
                       byte for byte the newest one's is not saved again
--keep-snapshots DAYS  after a live read, remove the snapshots not read for DAYS
                       days (default 90; 0 keeps all). Never the newest, nor one
                       a report of --report-dir written within those days names;
                       a file that cannot be removed is said, and changes no
                       exit status
--from-snapshot FILE   run from a saved snapshot instead of the live Sheet. An
                       old one never replaces a value written after it was read

The Sheet is read once per run, all tabs in one request, with the scope
spreadsheets.readonly. Neither the key, the account nor the spreadsheet's id
is written to a log, a report, a snapshot or a status file. When the Sheet is
not shared with the account, its address is added to the message on a
terminal only. What a first run can meet, and what each message means:
design_docs/master-log-sync.md, First connection.

Other options
-------------
--report-dir DIR       a CSV and a text report of the run (tools/master_log/
                       report.py). They quote the log. Without it the text
                       report is printed.
--log-file FILE        append one line per run (OK, ATTENTION or ERROR)
--max-identity-changes N   (check, sync) how many records may differ in what
                       identifies them -- an animal's sex, litter or date of
                       birth, a litter's pair, number or date of birth, a
                       pair's dam or sire -- before the run stops with
                       nothing written, because rows have shifted (default 3).
                       Up to N, each is held.
--sync-login LOGIN     (check, verify) whose writes are the sync's own, when
                       the connected login is not the sync's (default: the
                       connected login if it is in lab_log_sync, else the one
                       login that is)
--sync-report FILE     (verify) the CSV report of the sync of the same
                       snapshot: the reasons for what is absent
--status-dir DIR, --status-stale-hours H   (sync) write DIR/master_log_sync.json
                       (tools/task_status.py). ``--dry-run`` and
                       ``--from-snapshot`` are runs by hand and write none.
                       The task is not among those expected by default: a
                       deployment names it with ``--expect`` while the
                       transition lasts.

What stops a run before any write (exit 1): lab.colony_entry says 'database'
(``sync`` only, ``--dry-run`` excepted; it is looked at before the Sheet is
read, and cannot be changed until the run has ended); an id column that is still a
formula, an id in two rows, a header row that is not as expected, too many
identity changes. A cell that no rule reads (tools/master_log/log.py), a date
among them, holds its own record and what needs it; the rest goes on.

Connection settings come from the PG* environment variables. ``sync`` runs as
a login of its own in the group role ``lab_log_sync`` (design_docs/grants.sql),
mapped to a person with ``lab.person.db_login``; it refuses any other login,
since what it may change later is what its login wrote. Needs psycopg (v3) and,
to read the live Sheet, cryptography:
``pip install "psycopg[binary]" cryptography``.

Exit status: 0 nothing needs a person; 1 something was refused, held or
reported (``verify``: a cell or value is not accounted for), a report could
not be written, or the run stopped before any write for a reason above; 2 a
usage error, the credentials, Google or the database unreachable, or a login
that may not run it. After a connection lost half way every record is either
written whole or not at all, and the next run goes on.
"""

import argparse
import dataclasses
import datetime
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import task_status  # noqa: E402
from master_log import engine, google, report, verify  # noqa: E402
from master_log import log as log_module  # noqa: E402
from master_log import snapshot as snapshot_module  # noqa: E402
from master_log.database import ROLE, ConnectionLost, Database  # noqa: E402

PROG = "sync_master_log"
TASK = "master_log_sync"
ID_VARIABLE = "CARASLABDB_MASTER_LOG_ID"
KEY_VARIABLE = "GOOGLE_APPLICATION_CREDENTIALS"
KEEP_DAYS = 90                       # --keep-snapshots
# The tests' stand-in for Google (loopback addresses only, see google._opener).
TEST_TOKEN_URL = "CARASLABDB_TEST_GOOGLE_TOKEN_URL"
TEST_SHEETS_URL = "CARASLABDB_TEST_GOOGLE_SHEETS_URL"

_secrets = []                        # texts that must not be said anywhere


class Usage(Exception):
    """A usage, credentials or connection error: message on stderr, exit status 2."""


class Stopped(Exception):
    """A precondition does not hold: nothing was written, exit status 1."""


def redact(text):
    for secret in _secrets:
        text = text.replace(secret, "(hidden)")
    return re.sub(r"[\w.+-]+@[\w-]+\.iam\.gserviceaccount\.com", "(the service account)", text)


def note_secrets(argv):
    """What must not be said, from the arguments as given and the environment."""
    del _secrets[:]
    found = [os.environ.get(ID_VARIABLE)]
    for i, word in enumerate(argv):
        if word.startswith("--spreadsheet"):
            found.append(word.partition("=")[2] or (argv[i + 1] if i + 1 < len(argv) else ""))
    _secrets.extend(s for s in found if s and not s.startswith("--"))


def test_url(name, default):
    given = os.environ.get(name)
    if given and not given.startswith("http://127.0.0.1:"):
        raise Usage("%s is for the tests and takes a http://127.0.0.1: address only" % name)
    return given or default


def said_of_snapshots(args, text):
    """What could not be done with old snapshots: said, never a reason to fail a run."""
    text = redact("old snapshots: " + text)
    print("%s: %s" % (PROG, text), file=sys.stderr)
    try:
        report.log_line(args.log_file, "NOTE " + text)
    except OSError:
        pass


def get_snapshot(args):
    """The Snapshot: read live and saved, or the one given. After a live read, old
    snapshots are pruned."""
    try:
        if args.from_snapshot:
            if args.credentials or args.spreadsheet_id or args.snapshot_dir \
                    or args.keep_snapshots is not None:
                raise Usage("--from-snapshot goes with none of --credentials, --spreadsheet-id, "
                            "--snapshot-dir and --keep-snapshots")
            return snapshot_module.load(args.from_snapshot)
        key = args.credentials or os.environ.get(KEY_VARIABLE)
        sheet = args.spreadsheet_id or os.environ.get(ID_VARIABLE)
        if not key or not sheet or not args.snapshot_dir:
            raise Usage("give --credentials (or %s), --spreadsheet-id (or %s) and --snapshot-dir, "
                        "or --from-snapshot" % (KEY_VARIABLE, ID_VARIABLE))
        if not os.path.isdir(args.snapshot_dir):
            raise Usage("the snapshot folder %s does not exist (it is not created)"
                        % args.snapshot_dir)
        read_at = datetime.datetime.now(datetime.timezone.utc)
        answer = google.fetch(key, sheet, log_module.TABS,
                              test_url(TEST_TOKEN_URL, google.TOKEN_URL),
                              test_url(TEST_SHEETS_URL, google.SHEETS_URL))
        earlier = snapshot_module.same_as_newest(args.snapshot_dir, answer)
        if earlier:
            # This run's read, that file's bytes: what is newer than this read is kept.
            held = snapshot_module.load(earlier)
            snapshot = dataclasses.replace(held, read_at=read_at, first_read_at=held.read_at)
        else:
            snapshot = snapshot_module.load(
                snapshot_module.save(args.snapshot_dir, answer, read_at))
        days = KEEP_DAYS if args.keep_snapshots is None else args.keep_snapshots
        _removed, problems = snapshot_module.prune(args.snapshot_dir, days, snapshot.path,
                                                   args.report_dir)
        for problem in problems:
            said_of_snapshots(args, problem)
        return snapshot
    except (google.GoogleError, snapshot_module.SnapshotError) as exc:
        raise Usage(str(exc)) from exc


def read_log(snapshot):
    """The Log; Stopped when a precondition does not hold."""
    log = log_module.read(snapshot)
    if log.stops:
        raise Stopped("the Sheet is not as it must be, nothing was written: %s" % "; ".join(
            log.stops[:20]) + ("; and %d more" % (len(log.stops) - 20) if len(log.stops) > 20
                               else ""))
    return log


def connect():
    db = Database(PROG)
    try:
        db.connect()
    except ImportError:
        raise Usage('needs psycopg (v3): pip install "psycopg[binary]"') from None
    except Exception as exc:                 # driver-specific connection errors
        raise Usage("cannot connect to the database: %s" % " ".join(str(exc).split())) from None
    return db


def require_transition(db):
    """Stop unless the database says that the colony is entered in the master log."""
    try:
        state = db.hold_switch()
    except Exception as exc:
        raise Usage("cannot read lab.colony_entry: %s" % " ".join(str(exc).split())) from None
    if state != "master_log":
        raise Stopped("lab.colony_entry says '%s': colony records are entered in the database, "
                      "because the transition from the master log is over or has not begun. "
                      "Nothing was written. To begin it, the database's owner runs: UPDATE "
                      "lab.colony_entry SET entered_in = 'master_log'; if it is over, remove this "
                      "task (design_docs/master-log-sync.md)" % state)


def sync_login(db, args):
    """Whose writes are the sync's own."""
    if args.sync_login:
        return args.sync_login
    login = db.login()
    if db.is_member():
        return login
    logins = db.sync_logins()
    if len(logins) > 1:
        raise Usage("more than one login is in %s (%s): name the sync's with --sync-login"
                    % (ROLE, ", ".join(logins)))
    return logins[0] if logins else login


def may_sync(db):
    """Refuse a login whose stamps could not be told from a person's, or that may not write."""
    login = db.login()
    if not db.is_member():
        raise Usage("the login %s is not in the role %s: a sync runs as a login of its own, "
                    "since it may later change only what that login wrote (design_docs/grants.sql)"
                    % (login, ROLE))
    if db.me() is None:
        raise Usage("the login %s is mapped to no person (lab.person.db_login): without one the "
                    "litters, pairs, protocols and projects it adds would name nobody as their "
                    "creator" % login)
    lacking = db.missing_privileges()
    if lacking:
        raise Usage("the login %s lacks %s (design_docs/grants.sql)" % (login, ", ".join(lacking)))
    if not db.lock():
        raise Usage("another sync is running")


def entry_line(command, state):
    line = "Colony records are entered in the %s (lab.colony_entry: %s)" % (
        "master log" if state == "master_log" else "database", state)
    if state != "master_log" and command != "verify":
        line += ": a sync would write nothing until its owner sets it to master_log"
    return line


def head(command, snapshot, login, dry, state):
    return ["Master log %s%s" % (command, ": nothing was written to the database" if dry else ""),
            "Snapshot %s" % snapshot.path,
            "read at %s, SHA-256 %s" % (snapshot.read_at.isoformat(), snapshot.sha256),
            *(["The Sheet's answer is byte for byte that of the read at %s: no new copy was saved"
               % snapshot.first_read_at.isoformat()] if snapshot.first_read_at else []),
            "The sync's login: %s" % login, entry_line(command, state)]


def stem(command):
    return "%s_master_log_%s" % (datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y%m%dT%H%M%S_%fZ"), command)


def finish(args, run, code, text, write):
    """Write the reports with WRITE(), the log line and the summary; the exit status."""
    if args.report_dir:
        try:
            print("report: %s" % write()[1])
        except OSError as exc:
            text += "; the report could not be written to %s: %s" % (args.report_dir, exc)
            code = 1
    text = redact(text)
    run.summary = text
    word = "OK" if code == 0 else "ATTENTION"
    print("%s: %s: %s" % (PROG, word, text), file=sys.stdout if code == 0 else sys.stderr)
    report.log_line(args.log_file, "%s %s" % (word, text))
    return code


def cmd_sync(args, run):
    dry = args.command == "check" or args.dry_run
    db = None
    try:
        if not dry:
            db = connect()
            require_transition(db)
        snapshot = get_snapshot(args)
        run.summary = "snapshot %s" % snapshot.sha256
        log = read_log(snapshot)
        db = db or connect()
        if args.command == "sync":
            may_sync(db)
            me = db.login()
        else:
            me = sync_login(db, args)
        names = list(log_module.SUBJECT_VARIABLES) + list(log_module.PROJECT_VARIABLES)
        try:
            entered_in = db.entered_in()
            state = db.read_state(me, names, engine.texts_to_judge(log))
        except Exception as exc:
            raise Usage("cannot read the database: %s" % " ".join(str(exc).split())) from None
        work = engine.Engine(log, state, snapshot, me, None if dry else db,
                             args.max_identity_changes)
        lost = None
        try:
            work.run()
        except engine.Shifted as exc:
            raise Stopped("%s. Nothing was written. If every one of them is a correction, run once "
                          "with a higher --max-identity-changes" % exc) from None
        except ConnectionLost as exc:
            lost = str(exc)
    finally:
        if db is not None:
            db.close()
    needs = sum(i.outcome in engine.NEEDS_A_PERSON for i in work.items)
    said = report.counts(work.items)
    text = "%s%s: %s; snapshot %s%s; lab.colony_entry: %s" % (
        args.command, " (dry run)" if dry else "", said, snapshot.sha256,
        " (unchanged since %s)" % os.path.basename(snapshot.path) if snapshot.first_read_at
        else "", entered_in)
    lines = head(args.command, snapshot, me, dry, entered_in)
    if lost is not None:
        lines.append("STOPPED: the database connection was lost; what is listed was done before")
    body = report.text_of(lines, work.items, log.conversions, work.same)
    if not args.report_dir:
        print(body)

    def write():
        return report.write(args.report_dir, stem(args.command), work.items, snapshot.sha256, body)

    code = finish(args, run, 1 if needs or lost is not None else 0, text, write)
    if lost is not None:
        raise Usage("%s; stopped: the database connection was lost (%s); the next run goes on"
                    % (text, lost))
    return code


def cmd_verify(args, run):
    snapshot = get_snapshot(args)
    read_log(snapshot)
    reasons = None
    if args.sync_report:
        try:
            reasons = verify.read_reasons(args.sync_report, snapshot.sha256)
        except (OSError, ValueError) as exc:
            raise Usage("--sync-report %s: %s" % (args.sync_report, exc)) from None
    db = connect()
    try:
        me = sync_login(db, args)
        try:
            entered_in = db.entered_in()
            result = verify.reconcile(snapshot, db, me, reasons)
        except (KeyError, TypeError):
            raise
        except Exception as exc:
            raise Usage("cannot read the database: %s" % " ".join(str(exc).split())) from None
    finally:
        db.close()
    failing = result.failing
    explained = sum(f.what == "absent" and not f.fails for f in result.findings)
    text = ("verify: %d of %d mapped cells are in the database as written, %d absent for a stated "
            "reason, %d not accounted for (%s); snapshot %s; lab.colony_entry: %s" % (
                sum(result.same.values()), sum(result.cells.values()), explained, len(failing),
                ", ".join("%d %s" % (sum(f.what == w for f in failing), w.replace("_", " "))
                          for w in ("absent", "different", "database_only", "repeated")),
                snapshot.sha256, entered_in))
    body = report.verify_text(head("verify", snapshot, me, True, entered_in), result,
                              verify._column)
    if not args.report_dir:
        print(body)
    return finish(args, run, 1 if failing else 0, text,
                  lambda: report.write_verify(args.report_dir, stem("verify"), result, body))


def by_hand(argv):
    return any(word.startswith("--from-snap") or word == "--dry-run" for word in argv)


def main(argv=None):
    """Run the tool; returns its exit status."""
    given = sys.argv[1:] if argv is None else list(argv)
    note_secrets(given)
    task = TASK if given[:1] == ["sync"] and not by_hand(given) else None
    return task_status.run_task(task, _main, given)


def _count(text):
    if not text.isascii() or not text.isdigit():
        raise argparse.ArgumentTypeError("needs a whole number of 0 or more, not %r" % text)
    return int(text)


def _main(run, argv):
    for stream in (sys.stdout, sys.stderr):      # a name the console cannot show is escaped
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(
        prog=PROG, description="Mirror the master log (a Google Sheet) into the database.",
        epilog="See the module docstring (top of this file) for details. Connection settings "
               "come from the PG* environment variables.", allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True
    for name, text in (("check", "say what a sync would do; write nothing"),
                       ("sync", "bring the database in line with the Sheet"),
                       ("verify", "compare the database with the Sheet cell by cell")):
        p = sub.add_parser(name, help=text, description=text[:1].upper() + text[1:] + ".",
                           epilog="Exit status: 0 when nothing needs a person, 1 when something "
                                  "does or the Sheet is not as it must be, 2 on a usage, "
                                  "credentials or connection error.", allow_abbrev=False)
        p.add_argument("--credentials", metavar="FILE",
                       help="the service account's key file (else %s)" % KEY_VARIABLE)
        p.add_argument("--spreadsheet-id", metavar="ID",
                       help="the Sheet's id, from its address (else %s)" % ID_VARIABLE)
        p.add_argument("--snapshot-dir", metavar="DIR",
                       help="where what was read is saved (the folder must exist)")
        p.add_argument("--from-snapshot", metavar="FILE",
                       help="use a saved snapshot, not the live Sheet")
        p.add_argument("--keep-snapshots", type=_count, metavar="DAYS",
                       help="after reading the live Sheet, remove snapshots not read for DAYS days "
                            "(default %d; 0 keeps all)" % KEEP_DAYS)
        p.add_argument("--report-dir", metavar="DIR", help="write a CSV and a text report there")
        p.add_argument("--log-file", metavar="FILE", help="append one line per run to FILE")
        if name != "verify":
            p.add_argument("--max-identity-changes", type=_count, default=3, metavar="N",
                           help="how many records may differ in what identifies them before the "
                                "run stops (default 3)")
        if name == "sync":
            p.add_argument("--dry-run", action="store_true", help="write nothing to the database")
            task_status.add_arguments(p)
        else:
            p.add_argument("--sync-login", metavar="LOGIN",
                           help="whose writes are the sync's own (default: the login in %s)"
                                % ROLE)
        if name == "verify":
            p.add_argument("--sync-report", metavar="FILE",
                           help="the CSV report of the sync of the same snapshot")
        p.set_defaults(func=cmd_verify if name == "verify" else cmd_sync)
    try:
        args = run.parse_args(parser, argv)
    except SystemExit:
        run.summary = redact(run.summary)
        raise
    if run.task is None and getattr(args, "status_dir", None):
        print("%s: no status file: a run made by hand (--dry-run, --from-snapshot) does not stand "
              "for the scheduled sync" % PROG, file=sys.stderr)
    try:
        return args.func(args, run)
    except (Usage, Stopped) as failure:
        text = redact(str(failure))
        run.summary = text
        # The account's address is what a person shares the Sheet with: said to a
        # terminal only. Output a task sends to a file keeps to the rule of the logs.
        account = getattr(failure.__cause__, "account", None)
        shown = "%s; the address is %s" % (text, account) if account and sys.stderr.isatty() \
            else text
        print("%s: ERROR: %s" % (PROG, shown), file=sys.stderr)
        try:
            report.log_line(args.log_file, "ERROR %s" % text)
        except OSError:
            pass
        return 1 if isinstance(failure, Stopped) else 2


if __name__ == "__main__":
    sys.exit(main())

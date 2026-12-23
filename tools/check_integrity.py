#!/usr/bin/env python3
"""Run lab.fn_check_integrity() and say what it found: the scheduled integrity
report.

    python tools/check_integrity.py [--log-file FILE] [--status-dir DIR]

The function is called once and every row it returns is printed on a line of
its own,

    <time>|<severity>|<check_name>|<subject>|<detail>

errors first, then by check, subject and detail; <time> is the database's
now(). Every value is the text the database gives (a control character in one
is written as its \\xNN escape, so that a row stays a line). The last line is
check_integrity: OK or ERROR with the number of rows of each severity; an OK
with no row above it means the database is healthy. --log-file FILE appends
the rows, then OK or ERROR with the counts, each line with the local time in
front.

It only reads, inside a READ ONLY transaction. The function is SECURITY
INVOKER, so the login needs SELECT on the tables of schema lab: a member of
lab_ro is enough (lab_dashboard). Connection settings come from the standard
libpq environment variables (PGHOST, PGPORT, PGDATABASE, PGUSER, PGPASSWORD
or the password file). Needs psycopg (v3) or psycopg2:
pip install "psycopg[binary]"

Exit status: 0 when no row has severity 'error' (warnings do not change it);
1 when one does; 2 on a usage, connection or database error.

--status-dir DIR writes DIR/integrity_check.json when the run ends, whatever
the outcome, with the counts and the names of the failing checks: see
tools/task_status.py.
"""

import argparse
import datetime
import re
import sys

import task_status

PROG = "check_integrity"

# Rows in a stable order: 'error' sorts before 'warning'.
CHECK_SQL = """
SELECT now()::text, severity, check_name, subject, detail
FROM lab.fn_check_integrity()
ORDER BY severity, check_name, subject, detail
"""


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


def die(message):
    print("%s: ERROR: %s" % (PROG, message), file=sys.stderr)
    raise task_status.Exit(2, message)


def one_row(row):
    """ROW as its line: the values as given, control characters escaped."""
    return "|".join(re.sub(r"[\x00-\x1f\x7f]", lambda m: "\\x%02x" % ord(m.group()),
                           "" if value is None else str(value)) for value in row)


def fetch_rows():
    """The function's rows, read in a READ ONLY transaction."""
    try:
        conn, db_error = connect()
    except Exception as exc:                 # driver-specific connection errors
        die("cannot connect to the database: %s" % str(exc).strip())
    try:
        cur = conn.cursor()
        cur.execute("BEGIN TRANSACTION READ ONLY")
        cur.execute(CHECK_SQL)
        rows = cur.fetchall()
        cur.execute("ROLLBACK")
    except db_error as exc:
        die("database error: %s" % str(exc).strip())
    finally:
        conn.close()
    return rows


def summary_of(rows):
    """'<n> error(s), <n> warning(s)', then the checks of each severity with
    their rows, errors first (the status file's line is cut at its end)."""
    counts = {}                             # severity -> check -> rows, in order
    for _time, severity, check, _subject, _detail in rows:
        checks = counts.setdefault(severity, {})
        checks[check] = checks.get(check, 0) + 1
    text = "%d error(s), %d warning(s)" % (sum(counts.get("error", {}).values()),
                                           sum(counts.get("warning", {}).values()))
    for severity, checks in counts.items():
        text += "; %s: %s" % (severity, ", ".join("%s (%d)" % item for item in checks.items()))
    return text


def log_lines(path, lines):
    """Append LINES to PATH, each with the local time; a file that cannot be
    written is a warning."""
    if not path:
        return
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(path, "a", encoding="utf-8", errors="backslashreplace") as out:
            out.writelines("%s %s\n" % (stamp, " ".join(line.splitlines())) for line in lines)
    except OSError as exc:
        print("%s: WARNING: cannot write the log file %s: %s" % (PROG, path, exc),
              file=sys.stderr)


def main(argv=None):
    """Run the tool; returns its exit status."""
    for stream in (sys.stdout, sys.stderr):  # what the console cannot show is escaped
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    return task_status.run_task("integrity_check", _main, argv)


def _main(run, argv):
    parser = argparse.ArgumentParser(
        prog=PROG, description="Report what lab.fn_check_integrity() finds; reads only.",
        epilog="Exit status: 0 when no row is an error (warnings do not change it), 1 when one "
               "is, 2 on a usage, connection or database error. Connection settings come from "
               "the PG* environment variables; a login in lab_ro is enough.")
    parser.add_argument("--log-file", metavar="FILE",
                        help="append the report to FILE, each line with the time")
    task_status.add_arguments(parser)
    args = run.parse_args(parser, argv)

    try:
        rows = fetch_rows()
    except task_status.Exit as stop:
        log_lines(args.log_file, ["ERROR %s" % stop.summary])
        raise
    for row in rows:
        print(one_row(row))
    run.summary = summary_of(rows)
    code = 1 if any(row[1] == "error" for row in rows) else 0
    last = "%s: %s: %s" % (PROG, "ERROR" if code else "OK", run.summary)
    print(last)
    log_lines(args.log_file, [one_row(row) for row in rows]
              + ["%s %s" % ("ERROR" if code else "OK", run.summary)])
    return code


if __name__ == "__main__":
    sys.exit(main())

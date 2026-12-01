#!/usr/bin/env python3
"""End-to-end check of tools/check_schema_drift.py.

Run as a PostgreSQL superuser (it creates throw-away roles and databases):

    python tests/check_schema_drift.py [--pg-exec CMD] [--db-prefix P]

It sets up a database as the deployment guide sets up lab
(deployment-windows.md §1.2 and §1.3: owned by a throw-away owner role,
ALL on it revoked from PUBLIC, schema.sql and grants.sql applied as the
owner) and runs the tool against it:

- unchanged: exit 0, and the status file has exactly the contract's keys;
  again as the owner role itself, given LOGIN and CREATEDB (not through
  --pg-exec, whose -U cannot reach the programs in a container);
- with the deployment guide's grants by name (INSERT on the three scan logs
  to a scanner role, INSERT and UPDATE on lab.scan_directory and EXECUTE on
  lab.fn_rename_subject to a member): each listed as deployment-specific,
  exit 1 without --expected-grants, 0 with a file listing them, 1 with a
  file that also lists a grant not made;
- after an ALTER TABLE, a changed function body and a revoked grant: exit 1,
  each difference named in the output and in the report file;
- a scratch name already taken (exit 2, that database left as it was), a
  database that does not exist, a usage error, an exception inside the run
  and a status directory that cannot be written.

After every run no scratch database is left. Everything it creates is
dropped at the end. Exits non-zero on the first problem.
"""
import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
TOOL = os.path.join(REPO, "tools", "check_schema_drift.py")
sys.path.insert(0, os.path.join(REPO, "tools"))

import check_schema_drift as drift  # noqa: E402

STATUS_KEYS = {"format", "task", "host", "started_at", "finished_at", "exit_code", "ok",
               "summary", "stale_after_hours"}
UTC_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}\+00:00\Z")


def fail(message):
    sys.exit("check_schema_drift (end to end): FAILED: " + message)


ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
ap.add_argument("--pg-exec", metavar="CMD", help="passed to the tool as it is")
ap.add_argument("--db-prefix", default="check_drift_", metavar="PREFIX",
                help="start of the names of the databases and roles created")
args = ap.parse_args()
pg_exec = ["--pg-exec", args.pg_exec] if args.pg_exec else []
pg = drift.Pg(args.pg_exec)
token = secrets.token_hex(4)
prefix = args.db_prefix + token + "_"
prod, owner = prefix + "prod", prefix + "owner"
scanner, member = prefix + "scanner", prefix + "member"
scratch = prefix + "scratch"
work = tempfile.mkdtemp(prefix="check_schema_drift.")
status_dir = os.path.join(work, "status")
report_dir = os.path.join(work, "reports")
os.mkdir(status_dir)


def sql(db, text, role=None):
    code, err = pg.script(db, text.encode("utf-8"), set_role=role)
    if code != 0:
        fail("SQL on %s failed: %s\n%s" % (db, err, text))


def databases_like(pattern):
    return [row[0] for row in pg.query("postgres", "SELECT datname FROM pg_database WHERE "
                                                   "datname LIKE %s ORDER BY 1"
                                       % drift.quote_literal(pattern))]


def tool(*extra, env=None):
    proc = subprocess.run([sys.executable, TOOL, *pg_exec, "-d", prod, "--scratch-db", scratch,
                           "--report-dir", report_dir, "--status-dir", status_dir, *extra],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding="utf-8", env=env)
    if pg.database_exists("postgres", scratch):
        fail("a run left the scratch database %s: %s" % (scratch, proc.stdout + proc.stderr))
    return proc.returncode, proc.stdout, proc.stderr


def status(expected_code):
    path = os.path.join(status_dir, "schema_drift.json")
    with open(path, encoding="utf-8") as src:
        doc = json.load(src)
    if set(doc) != STATUS_KEYS:
        fail("the status file has the keys %s" % sorted(doc))
    stray = [name for name in os.listdir(status_dir) if name != "schema_drift.json"]
    if stray:
        fail("the status directory holds %s besides schema_drift.json" % stray)
    checks = [
        (doc["format"] == "caraslabdb-task-status/1", "format"),
        (doc["task"] == "schema_drift", "task"),
        (isinstance(doc["host"], str) and doc["host"], "host"),
        (UTC_TIME.match(doc["started_at"]) and UTC_TIME.match(doc["finished_at"]), "times"),
        (doc["started_at"] <= doc["finished_at"], "started_at <= finished_at"),
        (type(doc["exit_code"]) is int and doc["exit_code"] == expected_code, "exit_code"),
        (doc["ok"] is (expected_code == 0), "ok"),
        (isinstance(doc["summary"], str) and 0 < len(doc["summary"]) <= 500
         and "\n" not in doc["summary"], "summary"),
        (type(doc["stale_after_hours"]) is int, "stale_after_hours"),
    ]
    for good, what in checks:
        if not good:
            fail("the status file's %s is wrong: %s" % (what, doc))
    os.remove(path)
    return doc


def expect(code, out, err, want, phrases=(), absent=()):
    said = out + err
    if code != want:
        fail("exit %d, expected %d:\n%s" % (code, want, said))
    for phrase in phrases:
        if phrase not in said:
            fail("the output does not say %r:\n%s" % (phrase, said))
    for phrase in absent:
        if phrase in said:
            fail("the output says %r:\n%s" % (phrase, said))


def report_of(out):
    match = re.search(r"^  report: (.+)$", out, re.M)
    if not match:
        fail("no report named in:\n%s" % out)
    with open(match.group(1), encoding="utf-8") as src:
        return src.read()


try:
    # The database as deployment-windows.md §1.2 and §1.3 set it up.
    sql("postgres", """
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lab_rw') THEN
                CREATE ROLE lab_rw NOLOGIN; END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lab_ro') THEN
                CREATE ROLE lab_ro NOLOGIN; END IF;
        END $$;
        CREATE ROLE %s NOLOGIN;
        CREATE ROLE %s NOLOGIN;
        CREATE ROLE %s NOLOGIN;
        """ % (drift.quote_ident(owner), drift.quote_ident(scanner), drift.quote_ident(member)))
    pg.command("postgres", "CREATE DATABASE %s OWNER %s" % (drift.quote_ident(prod),
                                                           drift.quote_ident(owner)))
    pg.command("postgres", "REVOKE ALL ON DATABASE %s FROM PUBLIC" % drift.quote_ident(prod))
    pg.command(prod, "REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    for name in ("schema.sql", "grants.sql"):
        with open(os.path.join(REPO, "design_docs", name), encoding="utf-8") as src:
            sql(prod, src.read(), role=owner)

    # 1. Unchanged.
    code, out, err = tool("--status-stale-hours", "5")
    expect(code, out, err, 0, ["check_schema_drift: OK: database %s matches" % prod],
           ["deployment-specific"])
    if status(0)["stale_after_hours"] != 5:
        fail("--status-stale-hours 5 is not in the status file")
    code, out, err = tool()
    expect(code, out, err, 0)
    if status(0)["stale_after_hours"] != 26:
        fail("the status file's default stale_after_hours is not 26")
    print("ok   unchanged: exit 0, status file as the contract has it")

    if args.pg_exec:
        print("--   as the owner role: not run through --pg-exec (its -U does not reach "
              "the programs in the container)")
    else:
        password = secrets.token_hex(16)
        sql("postgres", "ALTER ROLE %s LOGIN CREATEDB PASSWORD %s"
            % (drift.quote_ident(owner), drift.quote_literal(password)))
        env = dict(os.environ, PGPASSWORD=password,
                   PGHOST=os.environ.get("PGHOST") or "localhost")
        code, out, err = tool("-U", owner, env=env)
        expect(code, out, err, 0, ["check_schema_drift: OK"])
        status(0)
        sql("postgres", "ALTER ROLE %s NOLOGIN NOCREATEDB PASSWORD NULL"
            % drift.quote_ident(owner))
        print("ok   unchanged, as the owner role given CREATEDB: exit 0")

    # 1b. Line endings are not compared: every function of the database
    # re-created with CR LF in its body, as psql -f installs it from a
    # Windows checkout, is still "no differences" (made here, so that it
    # runs the same on Linux).
    sql(prod, r"""
        DO $$
        DECLARE f oid; n int := 0;
        BEGIN
            FOR f IN SELECT p.oid FROM pg_proc p JOIN pg_namespace s ON s.oid = p.pronamespace
                     WHERE s.nspname = 'lab' AND p.prokind = 'f' LOOP
                EXECUTE replace(pg_get_functiondef(f), E'\n', E'\r\n');
                n := n + 1;
            END LOOP;
            IF n < 10 THEN RAISE EXCEPTION 'only % functions re-created', n; END IF;
        END $$;
        """, role=owner)
    if pg.query(prod, "SELECT count(*) FROM pg_proc p JOIN pg_namespace s ON s.oid = "
                      "p.pronamespace WHERE s.nspname = 'lab' AND p.prosrc LIKE '%' || "
                      "chr(13) || '%'") in ([("0",)], []):
        fail("no function body of the database holds a carriage return")
    code, out, err = tool()
    expect(code, out, err, 0, ["check_schema_drift: OK: database %s matches" % prod])
    status(0)
    print("ok   function bodies with CR LF line endings: exit 0 (line endings are not compared)")

    # 2. The deployment guide's grants by name.
    sql(prod, """
        GRANT INSERT ON lab.scan_run, lab.scan_run_result, lab.scan_file TO %(s)s;
        GRANT INSERT, UPDATE ON lab.scan_directory TO %(m)s;
        GRANT EXECUTE ON FUNCTION lab.fn_rename_subject(text, text) TO %(m)s;
        """ % {"s": drift.quote_ident(scanner), "m": drift.quote_ident(member)}, role=owner)
    granted = [
        "GRANT ALL ON FUNCTION lab.fn_rename_subject(p_old text, p_new text) TO %s;" % member,
        "GRANT INSERT ON TABLE lab.scan_file TO %s;" % scanner,
        "GRANT INSERT ON TABLE lab.scan_run TO %s;" % scanner,
        "GRANT INSERT ON TABLE lab.scan_run_result TO %s;" % scanner,
        "GRANT INSERT,UPDATE ON TABLE lab.scan_directory TO %s;" % member,
    ]
    code, out, err = tool()
    expect(code, out, err, 1,
           ["deployment-specific grant (NOT in --expected-grants): " + g for g in granted],
           ["only in database"])
    report = report_of(out)
    for g in granted:
        if g not in report:
            fail("the report does not list %s" % g)
    status(1)
    expected_file = os.path.join(work, "expected-grants.txt")
    with open(expected_file, "w", encoding="utf-8") as dst:
        dst.write("# the deployment's grants by name\n\n" + "\n".join(granted) + "\n")
    code, out, err = tool("--expected-grants", expected_file)
    expect(code, out, err, 0, ["%d deployment-specific grant(s), all expected" % len(granted)]
           + ["deployment-specific grant (expected): " + g for g in granted])
    status(0)
    not_made = "GRANT INSERT ON TABLE lab.scan_held TO %s;" % scanner
    with open(os.path.join(work, "too-many.txt"), "w", encoding="utf-8") as dst:
        dst.write("\n".join(granted + [not_made]) + "\n")
    code, out, err = tool("--expected-grants", os.path.join(work, "too-many.txt"))
    expect(code, out, err, 1, ["expected grant MISSING: " + not_made])
    status(1)
    print("ok   deployment-specific grants: listed apart; exit 1 unless --expected-grants "
          "lists exactly them")

    # 3. Drift: a column, a function body, a revoked grant.
    sql(prod, r"""
        ALTER TABLE lab.project ADD COLUMN drift_note text;
        DO $$
        DECLARE d text := pg_get_functiondef('lab.fn_normalized_path(text)'::regprocedure);
        BEGIN
            EXECUTE replace(d, 'AS $function$', E'AS $function$\n-- drifted');
        END $$;
        REVOKE SELECT ON lab.person FROM lab_ro;
        """, role=owner)
    code, out, err = tool("--expected-grants", expected_file)
    differences = ["differs: TABLE lab.project",
                   "differs: FUNCTION lab.fn_normalized_path(text)",
                   "privileges on TABLE lab.person: only in repository (design_docs/schema.sql "
                   "+ grants.sql): GRANT SELECT ON TABLE lab.person TO lab_ro;"]
    expect(code, out, err, 1, ["check_schema_drift: DIFFERS: database %s differs" % prod]
           + differences + ["deployment-specific grant (expected): " + g for g in granted])
    report = report_of(out)
    for phrase in differences + ["+    drift_note text", "+-- drifted",
                                 "-GRANT SELECT ON TABLE lab.person TO lab_ro;"]:
        if phrase not in report:
            fail("the report does not have %r:\n%s" % (phrase, report))
    doc = status(1)
    if "report: " not in doc["summary"] or "3 difference(s)" not in doc["summary"]:
        fail("the status summary does not count the differences and name the report: %s"
             % doc["summary"])
    print("ok   a column, a function body and a revoked grant: exit 1, each in the report")

    # 4. A scratch name that is taken is neither used nor dropped.
    pg.command("postgres", "CREATE DATABASE %s" % drift.quote_ident(scratch))
    pg.command(scratch, "CREATE TABLE keep_me (x int)")
    proc = subprocess.run([sys.executable, TOOL, *pg_exec, "-d", prod, "--scratch-db", scratch,
                           "--status-dir", status_dir], capture_output=True, text=True)
    expect(proc.returncode, proc.stdout, proc.stderr, 2, ["already exists; refusing to use it"])
    if pg.query(scratch, "SELECT to_regclass('keep_me') IS NOT NULL") != [("t",)]:
        fail("the database that had the scratch name was changed")
    status(2)
    pg.command("postgres", "DROP DATABASE %s" % drift.quote_ident(scratch))
    print("ok   a taken scratch name: exit 2, that database left as it was")

    # 5. Errors still end in the status file, with the exit code.
    proc = subprocess.run([sys.executable, TOOL, *pg_exec, "-d", prefix + "missing",
                           "--status-dir", status_dir], capture_output=True, text=True)
    expect(proc.returncode, proc.stdout, proc.stderr, 2, ["check_schema_drift: ERROR"])
    if not status(2)["summary"].startswith("error: "):
        fail("the summary of a connection error does not start with 'error: '")
    code, out, err = tool("--status-stale-hours", "0")
    expect(code, out, err, 2, ["--status-stale-hours must be a whole number greater than 0"])
    if not status(2)["summary"].startswith("usage error: "):
        fail("the summary of a usage error does not start with 'usage error: '")
    real = drift.database_privileges

    def broken(*a, **k):
        raise RuntimeError("injected")

    drift.database_privileges = broken
    print("--   an exception injected into the run (its traceback follows):", flush=True)
    try:
        code = drift.main([*pg_exec, "-d", prod, "--scratch-db", scratch,
                           "--status-dir", status_dir])
    finally:
        drift.database_privileges = real
    if code != 2 or pg.database_exists("postgres", scratch):
        fail("an exception inside the run gave exit %d (2 expected), or left the scratch "
             "database" % code)
    if not status(2)["summary"].startswith("unexpected error: RuntimeError: injected"):
        fail("the summary of an exception does not name it")
    blocked = os.path.join(work, "not-a-directory")
    with open(blocked, "w") as dst:
        dst.write("x")
    proc = subprocess.run([sys.executable, TOOL, *pg_exec, "-d", prod, "--scratch-db", scratch,
                           "--expected-grants", expected_file, "--report-dir", report_dir,
                           "--status-dir", blocked], capture_output=True, text=True)
    expect(proc.returncode, proc.stdout, proc.stderr, 1,
           ["WARNING: could not write the status file"])
    print("ok   errors: exit 2 and a status file; an unwritable status directory: a warning, "
          "the exit code unchanged")
finally:
    for db in databases_like(prefix.replace("_", r"\_") + "%"):
        pg.command("postgres", "DROP DATABASE %s" % drift.quote_ident(db))
    for role in (owner, scanner, member):
        pg.script("postgres", ("DROP ROLE IF EXISTS %s" % drift.quote_ident(role)).encode())
    shutil.rmtree(work, ignore_errors=True)

print("check_schema_drift (end to end): OK")

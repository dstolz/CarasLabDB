#!/usr/bin/env python3
"""Restore a backup_lab.py set into a NEW database, and report what arrived.

    python tools/restore_lab.py [options] DUMP_FILE TARGET_DB
    python tools/restore_lab.py --drill BACKUP_DIR [-d DBNAME] [options]

    DUMP_FILE   <db>_<stamp>.dump; the .globals.sql and .manifest of the same
                set are expected next to it
    TARGET_DB   name of the database to create, e.g. lab_restored

What it does, in order:

1. Roles, from <set>.globals.sql. A role that already exists on this server
   is left exactly as it is (password, LOGIN flag and memberships are not
   touched), so a restore drill on the live server cannot re-enable a login
   that was disabled after the backup was taken. Only missing roles are
   created.
2. A new database TARGET_DB with the owner, settings (those of one role in
   the database too: ALTER ROLE ... IN DATABASE ... SET) and database-level
   privileges the original had. An existing database is never overwritten.
   With --use-existing none of these are applied.
3. The dump, in one transaction, stopping on the first error: either the
   whole database is restored or TARGET_DB is removed again.
4. A report: schema version, and every table's row count and content digest
   compared with <set>.manifest (the digest is of every row as text, so the
   same count with one value changed is a difference; a set made before the
   manifest had digests is compared by its counts, and the report says so),
   object owners, grants per role, and lab.fn_check_integrity().

--drill BACKUP_DIR is the restore drill as a scheduled task: the newest
complete set of -d DBNAME (default lab) in BACKUP_DIR is restored into a new
database <DBNAME>_drill_<UTC time>, compared with its manifest as above, and
the database is dropped again whatever the comparison said. It first compares
the set's .dump and .globals.sql with the SHA-256 in the manifest, when it has
them. Point it at the copy on other storage and it is also a full read of
that copy. Exit 0 only when the restored database is the manifest's. With
--status-dir DIR it writes DIR/restore_drill.json (and .detail.json) when it
ends, whatever the outcome: see tools/task_status.py. --keep-drill leaves the
database for a look (drop it by hand).

Options: --no-roles (roles are managed elsewhere, or you are not a superuser;
every role the dump names must already exist) and --use-existing (restore
into TARGET_DB, which exists and has no lab schema -- a database created for
you by IT).

Run it as a PostgreSQL superuser. It never prompts for a password (password
file, PGPASSWORD or peer authentication, as for backup_lab.py). Restore to the PostgreSQL
major version the dump came from, or a newer one. Standard library only;
--pg-bin and --pg-exec work as in backup_lab.py.

To bring a restored copy into service under the original name, stop the
clients and rename it; see "Restore runbook" in the deployment guides.

Exit status: 0 restored and the row counts and content digests match the
manifest; 1 failure (nothing usable was restored); 2 usage error; 3 restored,
but the restored database differs from the manifest or there is no manifest.
"""

import argparse
import datetime
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys

import task_status

PROG = "restore_lab"

# Must stay identical to MANIFEST_SQL in backup_lab.py
# (tests/check_backup_restore.py compares them).
MANIFEST_SQL = """\
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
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
COMMIT;
"""

REPORT_QUERIES = (
    ("owners of the lab schema's tables",
     "SELECT string_agg(DISTINCT pg_get_userbyid(c.relowner), ', ') FROM pg_class c "
     "JOIN pg_namespace n ON n.oid = c.relnamespace "
     "WHERE n.nspname = 'lab' AND c.relkind = 'r';"),
    ("triggers in schema lab",
     "SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
     "JOIN pg_namespace n ON n.oid = c.relnamespace "
     "WHERE n.nspname = 'lab' AND NOT t.tgisinternal;"),
    ("table privileges granted (role|privilege|tables and views)",
     "SELECT g || '|' || p || '|' || n FROM ("
     "SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS g, "
     "a.privilege_type AS p, count(DISTINCT c.oid) AS n "
     "FROM pg_class c JOIN pg_namespace ns ON ns.oid = c.relnamespace "
     "CROSS JOIN LATERAL aclexplode(c.relacl) a "
     "WHERE ns.nspname = 'lab' AND c.relkind IN ('r', 'v') AND a.grantee <> c.relowner "
     "GROUP BY 1, 2) s ORDER BY g, p;"),
    ("lab.fn_check_integrity() (severity|check|rows)",
     "SELECT severity || '|' || check_name || '|' || count(*) FROM lab.fn_check_integrity() "
     "GROUP BY severity, check_name ORDER BY severity, check_name;"),
)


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

    def read_archive(self, args, path):
        """Run pg_restore on the archive `path`; stdout is captured."""
        if self.prefix:           # the container cannot see host paths
            with open(path, "rb") as src:
                return self.run("pg_restore", args, stdin=src, stdout=subprocess.PIPE)
        return self.run("pg_restore", list(args) + [path], stdout=subprocess.PIPE)

    def sql(self, database, text, variables=(), what="a query"):
        """Run SQL through psql, stopping on the first error; return its output."""
        args = ["-X", "-At", "-q", "-w", "-v", "ON_ERROR_STOP=1", "-d", database]
        for name, value in variables:
            args += ["-v", "%s=%s" % (name, value)]
        result = self.run("psql", args, input=text.encode("utf-8", "surrogateescape"),
                          stdout=subprocess.PIPE)
        if result.returncode != 0:
            raise Fail("%s failed: %s" % (what, stderr_of(result)))
        return result.stdout.decode("utf-8", "replace").replace("\r\n", "\n").strip()


def stderr_of(result):
    return result.stderr.decode("utf-8", "replace").strip() if result.stderr else ""


def leading_ident(text):
    """The SQL identifier at the start of `text`, exactly as written."""
    if not text.startswith('"'):
        match = re.match(r"[^ ;]+", text)
        return match.group(0) if match else ""
    i = 1
    while i < len(text):
        if text[i] == '"':
            if text[i + 1:i + 2] == '"':
                i += 2
                continue
            return text[:i + 1]
        i += 1
    return text


def filter_roles(globals_sql, have):
    """Drop every statement about a role in `have` (roles that already exist).

    Covers CREATE ROLE, ALTER ROLE (attributes, password and settings),
    COMMENT ON ROLE, and the membership GRANTs whose member already exists.
    Returns (sql, number of roles it creates, names left alone).
    """
    kept, skipped, created = [], set(), 0
    for line in globals_sql.splitlines():
        match = re.match(r"(CREATE|ALTER) ROLE ", line)
        if match:
            role = leading_ident(line[match.end():])
            if role in have:
                skipped.add(role)
                continue
            if match.group(1) == "CREATE":
                created += 1
        elif line.startswith("COMMENT ON ROLE "):
            if leading_ident(line[len("COMMENT ON ROLE "):]) in have:
                continue
        elif line.startswith("GRANT "):
            group = leading_ident(line[len("GRANT "):])
            rest = line[len("GRANT ") + len(group):]
            if rest.startswith(" TO ") and leading_ident(rest[len(" TO "):]) in have:
                continue
        kept.append(line)
    return "\n".join(kept) + "\n", created, sorted(skipped)


def database_statements(script, target_q):
    """CREATE DATABASE, ALTER DATABASE, ALTER ROLE ... IN DATABASE and
    database-level GRANT/REVOKE from a `pg_restore --create` script, renamed to
    the target database.

    pg_restore applies these only with --create, which would also force the
    original database name."""
    orig_q = None
    for line in script.splitlines():
        if line.startswith("CREATE DATABASE "):
            orig_q = leading_ident(line[len("CREATE DATABASE "):])
            break
    if not orig_q:
        raise Fail("could not find the original database name in the dump")

    def renamed(line):
        return line.replace("DATABASE " + orig_q, "DATABASE " + target_q, 1)

    create, after = None, []
    for line in script.splitlines():
        if create is None and line.startswith("CREATE DATABASE " + orig_q + " "):
            create = renamed(line)
        elif line.startswith("ALTER DATABASE " + orig_q + " "):
            after.append(renamed(line))
        elif line.startswith("ALTER ROLE "):
            role = leading_ident(line[len("ALTER ROLE "):])
            rest = line[len("ALTER ROLE ") + len(role):]
            here = " IN DATABASE %s SET " % orig_q
            if rest.startswith(here):
                after.append("ALTER ROLE %s IN DATABASE %s SET %s"
                             % (role, target_q, rest[len(here):]))
        elif re.match(r"(GRANT|REVOKE) ", line) and (" ON DATABASE " + orig_q + " ") in line:
            after.append(renamed(line))
    return create, after


def parse_manifest(text):
    return dict(line.split("|", 1) for line in text.splitlines() if "|" in line)


def compared(values):
    """The members of a manifest that a restore is compared by."""
    return {key: value for key, value in values.items()
            if key == "schema_version" or key.startswith(("rows.", "digest."))}


def restore(pg, args, outcome=None):
    """Restore; returns the exit code. OUTCOME (a dict) is told what happened,
    for the drill: target_q once the database was created, and the report."""
    outcome = {} if outcome is None else outcome
    dump, target = args.dump_file, args.target_db
    stem = dump[:-len(".dump")] if dump.endswith(".dump") else dump
    globals_file, manifest_file = stem + ".globals.sql", stem + ".manifest"

    if not os.path.isfile(dump) or os.path.getsize(dump) == 0:
        raise Fail("dump file %s is missing or empty" % dump)
    if not args.no_roles and not (os.path.isfile(globals_file) and os.path.getsize(globals_file)):
        raise Fail("roles file %s is missing or empty (use --no-roles if the roles "
                   "already exist)" % globals_file)

    # 0. The dump is readable, and the target is free.
    listing = pg.read_archive(["--list"], dump)
    if listing.returncode != 0:
        raise Fail("pg_restore cannot read %s: %s" % (dump, stderr_of(listing)))
    if b" TABLE DATA lab event " not in listing.stdout:
        raise Fail("%s holds no lab.event table: not a CarasLabDB dump" % dump)

    try:
        exists = pg.sql("postgres", "SELECT count(*) FROM pg_database WHERE datname = :'t';",
                        [("t", target)], "looking up the target database") == "1"
    except Fail as failure:          # the first connection: say how a password is given
        if re.search(r"no password supplied|password authentication failed", str(failure)):
            raise Fail("%s\n%s: it never prompts for a password: put a line "
                       "HOST:PORT:*:USER:PASSWORD in the password file of the account that "
                       "runs it (%%APPDATA%%\\postgresql\\pgpass.conf on Windows, ~/.pgpass "
                       "elsewhere), or set PGPASSWORD for this one command." % (failure, PROG))
        raise
    if args.use_existing:
        if not exists:
            raise Fail("database %s does not exist (drop --use-existing to have it created)"
                       % target)
        if pg.sql(target, "SELECT count(*) FROM pg_namespace WHERE nspname = 'lab';") != "0":
            raise Fail("database %s already has a lab schema; refusing to restore over it"
                       % target)
    elif exists:
        raise Fail("database %s already exists; choose a new name (nothing is ever "
                   "overwritten)" % target)
    target_q = pg.sql("postgres", "SELECT quote_ident(:'t');", [("t", target)])

    # 1. Roles: create the missing ones, leave existing ones alone.
    if args.no_roles:
        print("%s: roles: not restored (--no-roles)" % PROG)
    else:
        have = set(pg.sql("postgres", "SELECT quote_ident(rolname) FROM pg_roles;").splitlines())
        with open(globals_file, encoding="utf-8", errors="surrogateescape") as src:
            roles_sql, created, skipped = filter_roles(src.read(), have)
        pg.sql("postgres", roles_sql, what="restoring roles from %s" % globals_file)
        print("%s: roles: %d created; already here and left as they are: %s"
              % (PROG, created, " ".join(skipped) or "(none)"))

    # 2. The database, with its original owner, settings and privileges.
    script = pg.read_archive(["--create", "--schema-only", "--file=-"], dump)
    if script.returncode != 0:
        raise Fail("pg_restore could not script %s: %s" % (dump, stderr_of(script)))
    create, after = database_statements(script.stdout.decode("utf-8", "surrogateescape"),
                                        target_q)
    if not args.use_existing:
        if not create:
            raise Fail("could not build CREATE DATABASE for %s" % target)
        try:
            pg.sql("postgres", create, what="creating database %s" % target)
        except Fail as failure:
            raise Fail("%s (if its locale does not exist on this server, create the database "
                       "yourself from template0 and use --use-existing)" % failure)
        outcome["target_q"] = target_q

    loaded = pg.read_archive(["--single-transaction", "--exit-on-error", "--no-password",
                              "--dbname=" + target], dump)
    if loaded.returncode != 0:
        if args.use_existing:
            raise Fail("pg_restore failed; database %s was left as it was (the restore is one "
                       "transaction): %s" % (target, stderr_of(loaded)))
        pg.sql("postgres", "DROP DATABASE %s;" % target_q, what="removing the failed restore")
        outcome.pop("target_q", None)
        raise Fail("pg_restore failed; database %s was removed again. If a role is missing, "
                   "restore roles (omit --no-roles) or create it first: %s"
                   % (target, stderr_of(loaded)))
    if stderr_of(loaded):
        print("%s: pg_restore succeeded but printed:\n%s" % (PROG, stderr_of(loaded)),
              file=sys.stderr)
    if after and not args.use_existing:
        pg.sql("postgres", "\n".join(after) + "\n",
               what="restoring the owner and privileges of database %s" % target)

    # 3. Report.
    now = pg.sql(target, MANIFEST_SQL, what="counting rows in %s" % target)
    counts = compared(parse_manifest(now))
    tables = sorted(key for key in counts if key.startswith("rows."))
    outcome.update(schema_version=counts.get("schema_version"), tables=len(tables),
                   rows=sum(int(counts[key]) for key in tables))
    print("== restored %s into database %s" % (dump, target))
    print("== schema version: %s" % counts.get("schema_version", "?"))
    print("== row counts (table|rows):")
    for key in tables:
        print("%s|%s" % (key[len("rows."):], counts[key]))
    print("== database owner: %s" % pg.sql(
        "postgres", "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = :'t';",
        [("t", target)]))
    for title, query in REPORT_QUERIES:
        answer = pg.sql(target, query, what=title)
        if title.startswith("lab.fn_check_integrity()"):
            outcome["integrity"] = [line for line in answer.splitlines() if line]
        print("== %s:%s" % (title, ("\n" + answer) if "\n" in answer or "|" in answer
                            else " " + answer))

    if not os.path.isfile(manifest_file):
        print("%s: WARNING: no manifest %s; the row counts above were not compared"
              % (PROG, manifest_file), file=sys.stderr)
        outcome["problem"] = "the set has no manifest, so nothing was compared"
        return 3
    with open(manifest_file, encoding="utf-8", errors="surrogateescape") as src:
        expected = parse_manifest(src.read())
    # The manifest says more (the set's files, the --also-copy files): not rows.
    expected = compared(expected)
    # A set of an earlier backup_lab.py has no content digests: by its counts.
    digests = any(key.startswith("digest.") for key in expected)
    if not digests:
        counts = {key: value for key, value in counts.items() if not key.startswith("digest.")}
    outcome["digests_compared"] = digests
    differences = ["%s: %s -> %s" % (key, expected.get(key, "absent"), counts.get(key, "absent"))
                   for key in sorted(set(expected) | set(counts))
                   if expected.get(key) != counts.get(key)]
    outcome["differences"] = differences
    if not differences:
        if digests:
            print("== manifest: schema version, every row count and every table's content "
                  "digest match %s" % manifest_file)
        else:
            print("== manifest: schema version and every row count match %s (it lists no "
                  "content digests, a set of an earlier backup_lab.py: the rows' content was "
                  "not compared)" % manifest_file)
        print("%s: OK" % PROG)
        return 0
    print("== manifest: DIFFERENCES (item: backup manifest -> restored database):",
          file=sys.stderr)
    for line in differences:
        print(line, file=sys.stderr)
    print("%s: WARNING: the restored database does not match the manifest, which "
          "backup_lab.py reads in the snapshot the dump is taken in: this needs "
          "investigating. (A digest that differs while its count is the same says that a "
          "row's content differs; restored into a newer PostgreSQL major version, look first "
          "whether that version writes a type of the table differently.)" % PROG,
          file=sys.stderr)
    return 3


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as src:
        for block in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def drill(pg, args, run):
    """--drill: the newest set of BACKUP_DIR into a new database, compared,
    dropped again. Returns the exit code."""
    directory, db = args.drill, args.dbname
    if not os.path.isdir(directory):
        raise Fail("backup directory %s does not exist or cannot be reached" % directory)
    pattern = re.compile(r"^%s_\d{8}_\d{6}\.dump$" % re.escape(db))
    dumps = sorted(name for name in os.listdir(directory) if pattern.match(name))
    if not dumps:
        raise Fail("%s holds no %s_*.dump" % (directory, db))
    dump = os.path.join(directory, dumps[-1])
    base = dumps[-1][:-len(".dump")]
    target = "%s_drill_%s" % (db, datetime.datetime.now(datetime.timezone.utc)
                              .strftime("%Y%m%d_%H%M%S"))
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_$]*$", target):
        raise Fail("the drill's database would be named %r: restore this set by hand, with "
                   "DUMP_FILE TARGET_DB" % target)
    facts = {"set": base, "directory": os.path.abspath(directory), "target": target,
             "dump_bytes": os.path.getsize(dump), "sha256_compared": False,
             "restored": False, "dropped": False}
    run.detail = facts

    # The set's two files are the ones the backup read back.
    listed = {}
    try:
        with open(os.path.join(directory, base + ".manifest"), encoding="utf-8",
                  errors="surrogateescape") as src:
            for line in src:
                parts = line.rstrip("\n").split("|")
                if len(parts) == 3 and parts[0] == "sha256":
                    listed[parts[2]] = parts[1]
    except FileNotFoundError:
        pass
    for name in (base + ".dump", base + ".globals.sql"):
        if name in listed:
            facts["sha256_compared"] = True
            path = os.path.join(directory, name)
            if not os.path.isfile(path) or sha256_of(path) != listed[name]:
                raise Fail("%s does not have the SHA-256 its manifest lists; nothing was "
                           "restored" % path)

    args.dump_file, args.target_db = dump, target
    outcome = {}
    try:
        code = restore(pg, args, outcome)
    finally:
        facts["restored"] = "rows" in outcome
        if "target_q" in outcome and not args.keep_drill:
            pg.sql("postgres", "DROP DATABASE %s;" % outcome["target_q"],
                   what="dropping the drill's database %s" % target)
            facts["dropped"] = True
    integrity = outcome.get("integrity") or []
    facts.update(
        schema_version=outcome.get("schema_version"), rows=outcome.get("rows"),
        tables=outcome.get("tables"), digests_compared=outcome.get("digests_compared"),
        matches=code == 0, differences=(outcome.get("differences") or [])[:20],
        integrity_errors=sum(int(line.rsplit("|", 1)[1]) for line in integrity
                             if line.startswith("error|")),
        integrity_warnings=sum(int(line.rsplit("|", 1)[1]) for line in integrity
                               if line.startswith("warning|")))
    kept = "" if facts["dropped"] else "; the database %s was kept" % target
    if code == 0:
        run.summary = ("%s restored into %s%s: schema version %s, %d rows in %d lab tables, "
                       "every row count%s as in its manifest%s"
                       % (dump, target, " and dropped again" if facts["dropped"] else "",
                          facts["schema_version"], facts["rows"], facts["tables"],
                          " and content digest" if facts["digests_compared"] else
                          " (the manifest lists no content digests)", kept))
    else:
        run.summary = ("ERROR: %s restored into %s, which is not what its manifest says: %s%s"
                       % (dump, target, outcome.get("problem")
                          or "; ".join(facts["differences"][:5]) or "see the output", kept))
    return code


def main(argv=None):
    """Run the tool; returns its exit code."""
    given = sys.argv[1:] if argv is None else list(argv)
    is_drill = any(a == "--drill" or a.startswith("--drill=") for a in given)
    return task_status.run_task("restore_drill" if is_drill else None, _main, given)


def _main(run, argv):
    parser = argparse.ArgumentParser(
        prog=PROG, description="Restore a backup_lab.py set into a new database.",
        epilog="See the module docstring (top of this file) for details.", allow_abbrev=False)
    parser.add_argument("dump_file", metavar="DUMP_FILE", nargs="?")
    parser.add_argument("target_db", metavar="TARGET_DB", nargs="?")
    parser.add_argument("--drill", metavar="BACKUP_DIR",
                        help="in place of DUMP_FILE TARGET_DB: restore the newest set of "
                             "BACKUP_DIR into a new database, compare it, drop it again")
    parser.add_argument("-d", "--dbname", default="lab",
                        help="with --drill: the database whose sets BACKUP_DIR holds "
                             "(default lab)")
    parser.add_argument("--keep-drill", action="store_true",
                        help="with --drill: do not drop the restored database")
    parser.add_argument("--no-roles", action="store_true",
                        help="do not restore roles; every role the dump names must exist")
    parser.add_argument("--use-existing", action="store_true",
                        help="restore into TARGET_DB, which exists and has no lab schema")
    parser.add_argument("--pg-bin", metavar="DIR", help="directory holding psql and pg_restore")
    parser.add_argument("--pg-exec", metavar="CMD",
                        help="command put in front of every PostgreSQL program")
    parser.add_argument("-U", "--username", help="database login (default: $PGUSER)")
    parser.add_argument("--host", help="database host (default: $PGHOST)")
    parser.add_argument("--port", help="database port (default: $PGPORT)")
    task_status.add_arguments(parser)
    args = run.parse_args(parser, argv)
    if args.drill is not None:
        run.task = "restore_drill"
        if args.dump_file is not None or args.use_existing:
            parser.error("--drill takes BACKUP_DIR only: no DUMP_FILE, TARGET_DB or "
                         "--use-existing")
        if not re.match(r"^[A-Za-z0-9_.-]+$", args.dbname):
            parser.error("database name %r cannot be used in a file name" % args.dbname)
    else:
        run.task = None
        if args.dump_file is None or args.target_db is None:
            parser.error("DUMP_FILE and TARGET_DB are required (or --drill BACKUP_DIR)")
        if args.keep_drill:
            parser.error("--keep-drill goes with --drill")
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_$]*$", args.target_db):
            parser.error("target database name %r: use letters, digits and underscores"
                         % args.target_db)

    try:
        if args.drill is not None:
            return drill(Pg(args), args, run)
        return restore(Pg(args), args)
    except (Fail, OSError) as failure:
        print("%s: ERROR: %s" % (PROG, failure), file=sys.stderr)
        run.summary = "ERROR: %s" % failure
        return 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Check that a deployed CarasLabDB database still has the repository's schema.

    python tools/check_schema_drift.py [options]

It builds the schema the repository describes and compares it with the
deployed one:

1. It creates a scratch database on the same server (named by --scratch-db,
   default <db>_drift_<UTC time>). A database that already has that name is
   never used and never dropped: the run stops with exit 2.
2. It sets the scratch database up as the deployment guides set up lab
   (deployment-windows.md §1.2 and §1.3): owned by the deployed database's
   owner, ALL on it revoked from PUBLIC, CREATE on schema public revoked from
   PUBLIC, then design_docs/schema.sql and design_docs/grants.sql applied as
   the owner of the deployed schema lab (directly, or with SET ROLE).
3. It compares pg_dump --schema-only of the two databases, privileges
   included, and the privileges on the two databases themselves
   (pg_database.datacl, which pg_dump --schema-only leaves out).
4. It drops the scratch database, whatever happened, and only that one.

What the comparison leaves out, because it is not schema: the dump's header
lines naming the server's and pg_dump's versions, the random key of pg_dump's
\\restrict / \\unrestrict lines, and the order of the GRANT and REVOKE lines
within one object's privileges (it is the order the grants were made in).
Everything else must be byte for byte the same, entries in the same order.
Data is not compared, nor settings made with ALTER DATABASE or ALTER ROLE.

Deployment-specific grants. The deployment guides grant some privileges to
logins by name, which grants.sql cannot know: the NAS search's INSERT on the
three scan logs (lab_scanner), INSERT and UPDATE on lab.scan_directory to a
member who manages the list, EXECUTE on lab.fn_rename_subject to a delegate.
A GRANT in the deployed database to a role that the repository's grants do not
grant anything to (anything but PUBLIC, the objects' owner, lab_rw and lab_ro)
is listed apart, as deployment-specific. Each one must be listed, one line as
printed, in the file given with --expected-grants (blank lines and lines
starting with # are ignored): a deployment-specific grant not in the file, and
a line of the file not granted, are differences (exit 1). Without
--expected-grants the list is empty, so any deployment-specific grant is a
difference: review what the first run prints, then put it in the file.

Who runs it. The login needs to create a database (superuser, or CREATEDB)
and to install the scratch copy as the deployed objects' owner: a superuser
(postgres, which the backup job already uses), or the owner itself
(lab_admin) given CREATEDB. On PostgreSQL 14 only a superuser can revoke
CREATE on schema public from PUBLIC, as the guides do for lab, so there it
must run as a superuser; otherwise it stops with exit 2. It never prompts for
a password (password file or peer authentication, as backup_lab.py). The
repository's two scripts run on the server with that login's privileges:
keep the checkout as protected as the one backup_lab.py runs from.

Standard library only. The PostgreSQL programs (psql, pg_dump) come from
--pg-bin or the PATH; --pg-exec puts a command in front of each, for a server
in a container (as in backup_lab.py). Connection settings come from -U /
--host / --port or the PG* environment variables.

Output: one line, check_schema_drift: OK | DIFFERS | ERROR, followed by the
differences and the deployment-specific grants. When something differs, the
full report (the list, and a unified diff of the two normalised dumps) is
written to a file in --report-dir (default: the system's temporary
directory), whose path is printed. --log-file appends one line per run.
--status-dir DIR writes DIR/schema_drift.json when the run ends, whatever the
outcome (format caraslabdb-task-status/1; --status-stale-hours, default 26).

Exit status: 0 the same (deployment-specific grants all as expected); 1 a
difference, an unexpected deployment-specific grant or an expected one
missing; 2 usage, connection or another error (also when the scratch database
could not be dropped).
"""

import argparse
import collections
import datetime
import difflib
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import traceback

PROG = "check_schema_drift"
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

STATUS_TASK = "schema_drift"
STATUS_STALE_HOURS = 26

# Separators of psql's unaligned output (-F, -R): never in a name or a value
# the queries below return.
FIELD_SEP = "\x1f"
RECORD_SEP = "\x1e"


class Fail(Exception):
    """An error that stops the run: exit 2."""


class Usage(Exception):
    """A usage error: exit 2."""


def quote_ident(name):
    return '"' + name.replace('"', '""') + '"'


def quote_literal(text):
    return "'" + text.replace("'", "''") + "'"


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc)


def decode(data):
    return data.decode("utf-8", "replace") if data else ""


def tail(text, lines=25):
    kept = [line for line in text.splitlines() if line.strip()]
    return "\n".join(kept[-lines:])


# ---------------------------------------------------------------------------
# The PostgreSQL programs
# ---------------------------------------------------------------------------
class Pg:
    """Runs psql and pg_dump, directly or through a prefix (--pg-exec).

    Scripts go to psql on its standard input and dumps come back on its
    standard output, so the same calls work when the programs run in a
    container that cannot see this machine's files."""

    def __init__(self, pg_exec=None, pg_bin=None, username=None, host=None, port=None):
        self.prefix = shlex.split(pg_exec) if pg_exec else []
        self.pg_bin = pg_bin
        self.env = dict(os.environ)
        self.env["PGCLIENTENCODING"] = "UTF8"
        for name, value in (("PGUSER", username), ("PGHOST", host), ("PGPORT", port)):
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

    def run(self, name, args, stdin=b""):
        try:
            return subprocess.run(self.prefix + [self.tool(name)] + list(args), input=stdin,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env)
        except OSError as exc:
            raise Fail("could not run %s: %s" % (name, exc))

    def script(self, db, data, single_transaction=False, set_role=None):
        """Run the SQL script `data` (bytes) on `db`, stopping at its first
        error. Returns (exit status, stderr text)."""
        args = ["-X", "-q", "-w", "-v", "ON_ERROR_STOP=1", "-d", db]
        if single_transaction:
            args.append("-1")
        if set_role:
            args += ["-c", "SET ROLE " + quote_ident(set_role)]
        args += ["-f", "-"]
        proc = self.run("psql", args, stdin=data)
        return proc.returncode, decode(proc.stderr)

    def command(self, db, sql):
        """Run one SQL command outside a transaction block; raise Fail on error."""
        proc = self.run("psql", ["-X", "-q", "-w", "-v", "ON_ERROR_STOP=1", "-d", db, "-c", sql])
        if proc.returncode != 0:
            raise Fail("%s on database %s failed: %s" % (sql, db, tail(decode(proc.stderr))))

    def query(self, db, sql):
        """Rows of `sql` on `db`, each a tuple of text (NULL reads as '')."""
        proc = self.run("psql", ["-X", "-q", "-w", "-At", "-v", "ON_ERROR_STOP=1",
                                 "-F", FIELD_SEP, "-R", RECORD_SEP, "-d", db, "-c", sql])
        if proc.returncode != 0:
            raise Fail("a query on database %s failed: %s" % (db, tail(decode(proc.stderr))))
        out = decode(proc.stdout)
        if out.endswith("\r\n"):        # psql on Windows writes text mode
            out = out[:-2]
        elif out.endswith("\n"):
            out = out[:-1]
        if out == "":
            return []
        return [tuple(record.split(FIELD_SEP)) for record in out.split(RECORD_SEP)]

    def dump_schema(self, db):
        """pg_dump --schema-only of `db`, privileges included, as text."""
        proc = self.run("pg_dump", ["--schema-only", "--no-password", "--encoding=UTF8",
                                    "--lock-wait-timeout=5min", "--dbname=" + db])
        if proc.returncode != 0:
            raise Fail("pg_dump of %s failed: %s" % (db, tail(decode(proc.stderr))))
        data = proc.stdout
        # pg_dump's own first line is "--". Written through a text-mode stream
        # (Windows) every newline became CR LF: undo exactly that, which keeps
        # a CR LF that a function body holds (it arrives as CR CR LF).
        if data.startswith(b"--\r\n"):
            data = data.replace(b"\r\n", b"\n")
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise Fail("pg_dump of %s is not UTF-8: %s" % (db, exc))

    def database_exists(self, maintenance_db, name):
        return bool(self.query(maintenance_db, "SELECT 1 FROM pg_database WHERE datname = %s"
                               % quote_literal(name)))

    def create_database(self, maintenance_db, name, owner=None):
        """Create `name`; raise Fail, having created nothing, if it exists."""
        if self.database_exists(maintenance_db, name):
            raise Fail("a database named %s already exists; refusing to use it (it is "
                       "not dropped either): choose another name" % name)
        sql = "CREATE DATABASE " + quote_ident(name)
        if owner:
            sql += " OWNER " + quote_ident(owner)
        proc = self.run("psql", ["-X", "-q", "-w", "-v", "ON_ERROR_STOP=1",
                                 "-d", maintenance_db, "-c", sql])
        if proc.returncode != 0:
            raise Fail("could not create database %s: %s" % (name, tail(decode(proc.stderr))))

    def drop_database(self, maintenance_db, name):
        self.command(maintenance_db, "DROP DATABASE " + quote_ident(name))


def database_privileges(pg, db, display_name):
    """The privileges on database `db` (pg_database.datacl), as an ACL entry
    in the dump's own format, naming the database `display_name`."""
    rows = pg.query(db, """
        SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC'
                    ELSE quote_ident(pg_get_userbyid(a.grantee)) END,
               quote_ident(pg_get_userbyid(a.grantor)),
               a.is_grantable::text,
               string_agg(a.privilege_type, ',' ORDER BY a.privilege_type),
               quote_ident(pg_get_userbyid(d.datdba))
        FROM pg_database d
        CROSS JOIN LATERAL aclexplode(coalesce(d.datacl, acldefault('d', d.datdba))) a
        WHERE d.datname = current_database()
        GROUP BY 1, 2, 3, 5""")
    if not rows:
        raise Fail("could not read the privileges on database %s" % db)
    owner = rows[0][4]
    units = []
    for grantee, grantor, grantable, privileges, _owner in rows:
        statement = "GRANT %s ON DATABASE %s TO %s%s;" % (
            privileges, display_name, grantee, " WITH GRANT OPTION" if grantable == "true" else "")
        units.append((None if grantor == owner else grantor, statement))
    header = ("ACL", "-", "DATABASE " + display_name)
    lines = ["--", "-- Name: DATABASE %s; Type: ACL; Schema: -; Owner: %s" % (display_name, owner),
             "--", ""]
    units.sort(key=_unit_sort_key)
    lines += [render_unit(unit) for unit in units] + ["", ""]
    return Entry(header, owner, lines, units)


# ---------------------------------------------------------------------------
# Normalising and comparing schema dumps (tests/check_migrations.py uses these)
# ---------------------------------------------------------------------------
HEADER = re.compile(r"-- Name: (?P<name>.*); Type: (?P<type>[A-Z][A-Z ]*); "
                    r"Schema: (?P<schema>.*); Owner: (?P<owner>.*)\Z")
RESTRICT = re.compile(r"\\(?:un)?restrict [A-Za-z0-9]+\Z")
VERSION_LINE = re.compile(r"-- Dumped (?:from database|by pg_dump) version .*\Z")
COMPLETE = "-- PostgreSQL database dump complete"
ACL_TYPES = ("ACL", "DEFAULT ACL")
ACL_STATEMENT = re.compile(r"(?:GRANT|REVOKE|ALTER DEFAULT PRIVILEGES) .*;\Z")
SET_AUTHORIZATION = re.compile(r"SET SESSION AUTHORIZATION (?P<role>.+);\Z")
RESET_AUTHORIZATION = "RESET SESSION AUTHORIZATION;"


class Entry:
    """One entry of a dump: its header key (type, schema, name), its owner,
    its lines as compared, and, for privileges, its statements as units
    (grantor, statement), sorted; None for any other entry. `raw` is the
    lines before the statements were sorted."""

    __slots__ = ("key", "owner", "lines", "units", "raw")

    def __init__(self, key, owner, lines, units=None, raw=None):
        self.key, self.owner, self.lines, self.units = key, owner, lines, units
        self.raw = lines if raw is None else raw


class Dump:
    def __init__(self, entries):
        self.entries = entries

    def lines(self):
        out = []
        for entry in self.entries:
            out.extend(entry.lines)
        return out

    def raw_lines(self):
        out = []
        for entry in self.entries:
            out.extend(entry.raw)
        return out


def _unit_sort_key(unit):
    return (unit[0] or "", unit[1])


def render_unit(unit):
    grantor, statement = unit
    if grantor is None:
        return statement
    return "SET SESSION AUTHORIZATION %s; %s %s" % (grantor, statement, RESET_AUTHORIZATION)


def _acl_units(body):
    """The statements of an ACL entry's body as (grantor, statement) units,
    or None when a line is not one pg_dump writes there (the entry is then
    compared exactly as it is)."""
    units, grantor = [], None
    for line in body:
        if line == "":
            continue
        match = SET_AUTHORIZATION.match(line)
        if match:
            grantor = match.group("role")
        elif line == RESET_AUTHORIZATION:
            grantor = None
        elif ACL_STATEMENT.match(line):
            units.append((grantor, line))
        else:
            return None
    if grantor is not None:
        return None
    return sorted(units, key=_unit_sort_key)


def normalise_dump(text):
    """Parse the plain-format output of pg_dump into entries, normalised.

    Removed: the server's and pg_dump's version lines of the header and the
    random key lines (\\restrict, \\unrestrict) of the header and the end.
    Reordered: the statements of each ACL and DEFAULT ACL entry, sorted, since
    pg_dump writes them in the order the grants were made. Nothing else is
    changed."""
    lines = text.split("\n")
    starts = [i for i in range(len(lines) - 2)
              if lines[i] == "--" and HEADER.match(lines[i + 1]) and lines[i + 2] == "--"]
    end = None
    for i in range(len(lines) - 2, 0, -1):
        if lines[i] == COMPLETE and lines[i - 1] == "--" and lines[i + 1] == "--":
            end = i - 1
            break
    if end is None or (starts and end < starts[-1] + 3):
        raise Fail("the pg_dump output does not end with its completion line; it is cut short")
    first = starts[0] if starts else end
    preamble = [line for line in lines[:first]
                if not RESTRICT.match(line) and not VERSION_LINE.match(line)]
    entries = [Entry(("PREAMBLE", "", ""), "", preamble)]
    bounds = starts + [end]
    for k, start in enumerate(starts):
        chunk = lines[start:bounds[k + 1]]
        head = HEADER.match(chunk[1])
        key = (head.group("type"), head.group("schema"), head.group("name"))
        if key[0] == "DEFAULT ACL":     # one entry per role that defines them
            key = (key[0], key[1], "%s of role %s" % (key[2], head.group("owner")))
        units = _acl_units(chunk[3:]) if key[0] in ACL_TYPES else None
        compared = chunk
        if units is not None:
            compared = chunk[:3] + [""] + [render_unit(unit) for unit in units] + ["", ""]
        entries.append(Entry(key, head.group("owner"), compared, units, raw=chunk))
    trailer = [line for line in lines[end:] if not RESTRICT.match(line)]
    entries.append(Entry(("TRAILER", "", ""), "", trailer))
    return Dump(entries)


def describe(key):
    kind, schema, name = key
    if kind == "PREAMBLE":
        return "the dump's opening lines"
    if kind == "TRAILER":
        return "the dump's closing lines"
    if kind == "ACL":
        what, _, rest = name.partition(" ")
        if schema != "-" and rest:
            rest = schema + "." + rest
        return "privileges on %s %s" % (what, rest)
    if kind == "DEFAULT ACL":
        return "%s in schema %s" % (name.lower(), schema)
    return "%s %s" % (kind, name if schema == "-" else schema + "." + name)


def unit_grantee(statement):
    """(verb, grantee) of a GRANT, REVOKE or ALTER DEFAULT PRIVILEGES line:
    verb is GRANT (the role follows TO) or REVOKE (it follows FROM), else
    None; the grantee as the dump writes it."""
    text = statement[:-1] if statement.endswith(";") else statement
    if text.endswith(" WITH GRANT OPTION"):
        text = text[:-len(" WITH GRANT OPTION")]
    if text.endswith('"'):            # a quoted name, which may hold spaces
        i = len(text) - 2
        while i >= 0:
            if text[i] == '"':
                if i > 0 and text[i - 1] == '"':
                    i -= 2
                    continue
                break
            i -= 1
        grantee, before = text[i:], text[:i]
    else:
        before, _, grantee = text.rpartition(" ")
        before += " "
    if before.endswith(" TO "):
        return "GRANT", grantee
    if before.endswith(" FROM "):
        return "REVOKE", grantee
    return None, grantee


class Comparison:
    def __init__(self):
        self.same = False
        self.differences = []         # one line each
        self.deployment_grants = []   # rendered units, each one line
        self.diff = []                # unified diff lines


def compare_dumps(expected, actual, expected_label, actual_label, local_roles=None):
    """Compare two normalised dumps. With `local_roles` (a set of grantees as
    the dump writes them), a GRANT in `actual` to a role not in it, that
    `expected` does not have, is a deployment-specific grant rather than a
    difference. Without it every difference is one."""
    result = Comparison()
    expected_lines, actual_lines = expected.lines(), actual.lines()
    if expected_lines == actual_lines:
        result.same = True
        return result

    def keyed(dump):
        found, seen = collections.OrderedDict(), collections.Counter()
        for entry in dump.entries:
            found[(entry.key, seen[entry.key])] = entry
            seen[entry.key] += 1
        return found

    def each_unit(what, label, units):
        for unit in sorted(units, key=_unit_sort_key):
            result.differences.append("%s: only in %s: %s" % (what, label, render_unit(unit)))

    left, right = keyed(expected), keyed(actual)
    for key, entry in left.items():
        other = right.get(key)
        what = describe(key[0])
        if other is None:
            if entry.units:
                each_unit(what, expected_label, entry.units)
            else:
                result.differences.append("only in %s: %s" % (expected_label, what))
        elif entry.lines == other.lines:
            continue
        elif entry.units is not None and other.units is not None:
            missing = collections.Counter(entry.units) - collections.Counter(other.units)
            extra = collections.Counter(other.units) - collections.Counter(entry.units)
            each_unit(what, expected_label, missing.elements())
            for unit in sorted(extra.elements(), key=_unit_sort_key):
                if _deployment_grant(unit, local_roles):
                    result.deployment_grants.append(render_unit(unit))
                else:
                    each_unit(what, actual_label, [unit])
            if entry.owner != other.owner:
                result.differences.append("%s: owner %s in %s, %s in %s"
                                          % (what, entry.owner, expected_label,
                                             other.owner, actual_label))
        else:
            result.differences.append("differs: %s" % what)
    for key, entry in right.items():
        if key in left:
            continue
        what = describe(key[0])
        if entry.units and all(_deployment_grant(unit, local_roles) for unit in entry.units):
            result.deployment_grants.extend(render_unit(unit) for unit in entry.units)
        elif entry.units:
            each_unit(what, actual_label, entry.units)
        else:
            result.differences.append("only in %s: %s" % (actual_label, what))
    # The entries both have must come in the same order.
    order_left = [key for key in left if key in right]
    order_right = [key for key in right if key in left]
    if order_left != order_right:
        first = next(i for i, (a, b) in enumerate(zip(order_left, order_right)) if a != b)
        result.differences.append(
            "the entries come in another order, from %s in %s and %s in %s: pg_dump "
            "orders by type, name and dependency, so the objects depend on each other "
            "differently (or an older pg_dump put objects of one name in the order they "
            "were created)" % (describe(order_left[first][0]), expected_label,
                               describe(order_right[first][0]), actual_label))
    if not result.differences and not result.deployment_grants:
        result.differences.append("the dumps differ (see the diff)")   # never silently same
    result.diff = list(difflib.unified_diff(expected_lines, actual_lines, expected_label,
                                            actual_label, n=3, lineterm=""))
    return result


def _deployment_grant(unit, local_roles):
    if local_roles is None:
        return False
    verb, grantee = unit_grantee(unit[1])
    return verb == "GRANT" and grantee not in local_roles


def local_roles_of(dump):
    """PUBLIC, the owners named in the dump's headers and every role its
    privileges name: the roles the repository's scripts grant to."""
    roles = {"PUBLIC"}
    for entry in dump.entries:
        if entry.owner:
            roles.add(entry.owner)
        for unit in entry.units or ():
            roles.add(unit_grantee(unit[1])[1])
            if unit[0]:
                roles.add(unit[0])
    return roles


# ---------------------------------------------------------------------------
# Task status file (format caraslabdb-task-status/1).
# PRIVATE COPY: a shared writer for this contract is being added to tools/;
# replace write_task_status with it once it is there.
# ---------------------------------------------------------------------------
def write_task_status(directory, task, started_at, finished_at, exit_code, summary,
                      stale_after_hours):
    """Write DIRECTORY/<task>.json atomically. A failure is a warning on stderr
    and never changes the exit code."""
    summary = " ".join(str(summary).split())
    if len(summary) > 500:
        summary = summary[:497] + "..."
    document = {
        "format": "caraslabdb-task-status/1",
        "task": task,
        "host": socket.gethostname(),
        "started_at": started_at.astimezone(datetime.timezone.utc).isoformat(
            timespec="microseconds"),
        "finished_at": finished_at.astimezone(datetime.timezone.utc).isoformat(
            timespec="microseconds"),
        "exit_code": int(exit_code),
        "ok": exit_code == 0,
        "summary": summary,
        "stale_after_hours": int(stale_after_hours),
    }
    path = os.path.join(directory, task + ".json")
    temporary = os.path.join(directory, ".%s.json.%d.tmp" % (task, os.getpid()))
    try:
        with open(temporary, "wb") as out:
            out.write((json.dumps(document, indent=2) + "\n").encode("utf-8"))
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        print("%s: WARNING: could not write the status file %s: %s" % (PROG, path, exc),
              file=sys.stderr)
        try:
            os.remove(temporary)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------
INFO_SQL = """
SELECT current_user,
       (SELECT rolsuper OR rolcreatedb FROM pg_roles WHERE rolname = current_user)::text,
       (SELECT rolsuper FROM pg_roles WHERE rolname = current_user)::text,
       coalesce((SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'lab'), ''),
       pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname = current_database())),
       current_setting('server_version'),
       (to_regclass('lab.schema_version') IS NOT NULL)::text,
       current_database()
"""

PUBLIC_CREATE_SQL = """
SELECT EXISTS (SELECT 1 FROM pg_namespace n,
                      aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) a
               WHERE n.nspname = 'public' AND a.grantee = 0 AND a.privilege_type = 'CREATE')::text
"""


def read_expected_grants(path):
    try:
        with open(path, encoding="utf-8") as src:
            lines = src.read().splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise Fail("cannot read --expected-grants %s: %s" % (path, exc))
    expected = []
    for line in lines:
        line = line.strip()
        if line and not line.startswith("#"):
            expected.append(line)
    return expected


def sha256_of(data):
    return hashlib.sha256(data).hexdigest()


def run_check(args, out):
    """Compare; return (exit code, summary). `out` collects the lines printed."""
    pg = Pg(args.pg_exec, args.pg_bin, args.username, args.host, args.port)
    sources = {}
    for name in ("schema.sql", "grants.sql"):
        path = os.path.join(args.repo, "design_docs", name)
        try:
            with open(path, "rb") as src:
                sources[name] = (path, src.read())
        except OSError as exc:
            raise Fail("cannot read %s: %s" % (path, exc))
    expected_grants = read_expected_grants(args.expected_grants) if args.expected_grants else []

    db = args.dbname
    info = pg.query(db, INFO_SQL)
    if len(info) != 1 or len(info[0]) != 8:
        raise Fail("could not read the connection's details from database %s" % db)
    me, may_create, superuser, schema_owner, db_owner, server, has_versions, db_name = info[0]
    if not schema_owner:
        raise Fail("database %s has no schema lab: is it a CarasLabDB database?" % db)
    db_version = ""
    if has_versions == "true":
        db_version = pg.query(db, "SELECT coalesce(max(version)::text, '') "
                                  "FROM lab.schema_version")[0][0]
    if may_create != "true":
        raise Fail("login %s may not create databases: run the check as a superuser, or as "
                   "the owner of schema lab (%s) given CREATEDB" % (me, schema_owner))
    set_role = None if schema_owner == me else schema_owner

    scratch = args.scratch_db or "%s_drift_%s" % (db_name, utc_now().strftime("%Y%m%d%H%M%S"))
    if len(scratch.encode("utf-8")) > 63:
        raise Fail("the scratch database name %s is longer than 63 bytes; pass --scratch-db"
                   % scratch)
    maintenance = args.maintenance_db
    warnings = []
    pg.create_database(maintenance, scratch, owner=db_owner)
    try:
        # As deployment-windows.md §1.2 sets up lab, then §1.3.
        pg.command(maintenance, "REVOKE ALL ON DATABASE %s FROM PUBLIC" % quote_ident(scratch))
        if superuser == "true":
            pg.command(scratch, "REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        for name in ("schema.sql", "grants.sql"):
            path, data = sources[name]
            code, err = pg.script(scratch, data, set_role=set_role)
            if code != 0:
                raise Fail("installing %s in the scratch database %s%s failed: %s"
                           % (path, scratch, " as " + set_role if set_role else "", tail(err)))
            warnings += ["%s: %s" % (name, line.strip()) for line in err.splitlines()
                         if "WARNING:" in line]
        if pg.query(scratch, PUBLIC_CREATE_SQL) != [("false",)]:
            raise Fail("every role may create objects in schema public of the scratch database, "
                       "and login %s cannot take that away (on PostgreSQL 14 only a superuser "
                       "can): run the check as a superuser" % me)
        repo_version = pg.query(scratch, "SELECT max(version)::text FROM lab.schema_version")
        repo_version = repo_version[0][0] if repo_version else ""
        raw_expected = pg.dump_schema(scratch)
        expected_acl = database_privileges(pg, scratch, db_name)
        raw_actual = pg.dump_schema(db)
        actual_acl = database_privileges(pg, db, db_name)
    except BaseException:
        # Created by this run, so dropped by it, whatever stopped the run.
        try:
            pg.drop_database(maintenance, scratch)
        except Fail as exc:
            print("%s: WARNING: the scratch database %s could not be dropped (drop it by "
                  "hand): %s" % (PROG, scratch, exc), file=sys.stderr)
        raise
    try:
        pg.drop_database(maintenance, scratch)
    except Fail as exc:
        raise Fail("the comparison was made, but the scratch database %s could not be "
                   "dropped (drop it by hand): %s" % (scratch, exc))

    expected = normalise_dump(raw_expected)
    expected.entries.append(expected_acl)
    actual = normalise_dump(raw_actual)
    actual.entries.append(actual_acl)
    repo_label = "repository (design_docs/schema.sql + grants.sql)"
    db_label = "database %s" % db_name
    result = compare_dumps(expected, actual, repo_label, db_label,
                           local_roles=local_roles_of(expected))

    found = list(result.deployment_grants)
    unexpected = [grant for grant in found if grant not in expected_grants]
    missing = [grant for grant in expected_grants if grant not in found]
    differs = bool(result.differences or unexpected or missing)

    versions = "%s, the repository's schema.sql installs version %s" % (
        "the database is at schema version " + db_version if db_version
        else "the database has no lab.schema_version", repo_version or "(none)")
    details = []
    for line in warnings:
        details.append("  install warning: %s" % line)
    for line in result.differences:
        details.append("  %s" % line)
    for grant in found:
        state = "expected" if grant in expected_grants else "NOT in --expected-grants"
        details.append("  deployment-specific grant (%s): %s" % (state, grant))
    for grant in missing:
        details.append("  expected grant MISSING: %s" % grant)

    if not differs:
        summary = "database %s matches the repository's schema.sql and grants.sql (%s)" % (
            db_name, versions)
        if found:
            summary += "; %d deployment-specific grant(s), all expected" % len(found)
        out.append("%s: OK: %s" % (PROG, summary))
        out.extend(details)
        return 0, summary

    counts = []
    if result.differences:
        counts.append("%d difference(s)" % len(result.differences))
    if unexpected:
        counts.append("%d unexpected deployment-specific grant(s)" % len(unexpected))
    if missing:
        counts.append("%d expected grant(s) missing" % len(missing))
    first = (result.differences + ["deployment-specific grant not expected: " + g
                                   for g in unexpected]
             + ["expected grant missing: " + g for g in missing])[0]
    report_lines = [
        "CarasLabDB schema drift report",
        "",
        "Checked:    database %s (server %s), %s" % (db_name, server,
                                                    utc_now().isoformat(timespec="seconds")),
        "Reference:  %s (sha256 %s)" % (sources["schema.sql"][0],
                                        sha256_of(sources["schema.sql"][1])),
        "            %s (sha256 %s)" % (sources["grants.sql"][0],
                                        sha256_of(sources["grants.sql"][1])),
        "            installed in the scratch database %s%s, then dropped"
        % (scratch, " as " + set_role if set_role else ""),
        "Versions:   %s" % versions,
        "",
        "Summary: %s" % ", ".join(counts),
        "",
    ] + [line[2:] for line in details] + [
        "",
        "Unified diff of the two schema dumps, normalised (see tools/check_schema_drift.py):",
        "",
    ] + result.diff
    report = None
    try:
        os.makedirs(args.report_dir, exist_ok=True)
        report = os.path.join(args.report_dir, "schema_drift_%s_%s.txt"
                              % (re.sub(r"[^A-Za-z0-9_.-]", "_", db_name),
                                 utc_now().strftime("%Y%m%dT%H%M%S%fZ")))
        with open(report, "x", encoding="utf-8", newline="\n") as dst:
            dst.write("\n".join(report_lines) + "\n")
    except OSError as exc:
        details.append("  the report could not be written to %s: %s; the diff follows"
                       % (args.report_dir, exc))
        details.extend(result.diff)
        report = None
    # The report's path before the first difference: the status file's summary
    # is cut at 500 characters.
    summary = "database %s differs from the repository's schema.sql and grants.sql: %s; %s; " \
              "first: %s (%s)" % (db_name, ", ".join(counts),
                                  "report: %s" % report if report else
                                  "the report could not be written", first, versions)
    out.append("%s: DIFFERS: %s" % (PROG, summary))
    out.extend(details)
    if report:
        out.append("  report: %s" % report)
    return 1, summary


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Usage(message)


def build_parser():
    parser = Parser(prog=PROG, allow_abbrev=False,
                    description="Check that a deployed CarasLabDB database still has the "
                                "repository's schema and privileges.",
                    epilog="See the module docstring (top of this file) for details.")
    parser.add_argument("-d", "--dbname", default=os.environ.get("PGDATABASE") or "lab",
                        help="database to check (default: $PGDATABASE, else lab)")
    parser.add_argument("-U", "--username", help="database login (default: $PGUSER)")
    parser.add_argument("--host", help="database host (default: $PGHOST)")
    parser.add_argument("--port", help="database port (default: $PGPORT)")
    parser.add_argument("--maintenance-db", default="postgres", metavar="DB",
                        help="database to connect to for CREATE and DROP DATABASE "
                             "(default postgres)")
    parser.add_argument("--scratch-db", metavar="NAME",
                        help="name of the scratch database to create and drop (default "
                             "<db>_drift_<UTC time>); a database of that name must not exist")
    parser.add_argument("--repo", default=REPO, metavar="DIR",
                        help="repository whose design_docs/schema.sql and grants.sql are "
                             "the reference (default: the one this script is in)")
    parser.add_argument("--expected-grants", metavar="FILE",
                        help="the deployment-specific grants expected, one per line as printed")
    parser.add_argument("--report-dir", default=tempfile.gettempdir(), metavar="DIR",
                        help="where the report of a difference is written (default: the "
                             "system's temporary directory)")
    parser.add_argument("--pg-bin", metavar="DIR", help="directory holding psql and pg_dump")
    parser.add_argument("--pg-exec", metavar="CMD",
                        help="command put in front of every PostgreSQL program, "
                             "e.g. 'docker exec -i -e PGUSER=postgres <container>'")
    parser.add_argument("--log-file", metavar="FILE",
                        help="append one line per run (OK, DIFFERS or ERROR) to FILE")
    parser.add_argument("--status-dir", metavar="DIR",
                        help="write DIR/%s.json when the run ends" % STATUS_TASK)
    parser.add_argument("--status-stale-hours", type=int, default=STATUS_STALE_HOURS,
                        metavar="H", help="stale_after_hours of the status file "
                                          "(whole number > 0, default %d)" % STATUS_STALE_HOURS)
    return parser


def status_args_of(argv):
    """--status-dir and --status-stale-hours as given, read without the parser,
    so that a usage error is still written to the status file."""
    directory, hours = None, STATUS_STALE_HOURS
    for i, arg in enumerate(argv):
        for name in ("--status-dir", "--status-stale-hours"):
            value = None
            if arg == name and i + 1 < len(argv):
                value = argv[i + 1]
            elif arg.startswith(name + "="):
                value = arg[len(name) + 1:]
            if value is None:
                continue
            if name == "--status-dir":
                directory = value
            elif re.fullmatch(r"[0-9]+", value) and int(value) > 0:
                hours = int(value)
    return directory, hours


def log_line(path, text):
    if not path:
        return
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(path, "a", encoding="utf-8") as out:
            out.write("%s %s\n" % (stamp, " ".join(text.split())))
    except OSError as exc:
        print("%s: WARNING: could not write the log file %s: %s" % (PROG, path, exc),
              file=sys.stderr)


def main(argv=None):
    started = utc_now()
    argv = sys.argv[1:] if argv is None else list(argv)
    status_dir, stale_hours = status_args_of(argv)
    log_file = None
    try:
        args = build_parser().parse_args(argv)
        if args.status_stale_hours < 1:
            raise Usage("--status-stale-hours must be a whole number greater than 0")
        if "=" in args.dbname or not args.dbname:
            raise Usage("--dbname takes a database name; give the server with --host and --port")
        if args.scratch_db is not None and not re.fullmatch(r"[a-z_][a-z0-9_]*", args.scratch_db):
            raise Usage("--scratch-db must be lower-case letters, digits and _, "
                        "starting with a letter or _")
        if args.scratch_db == args.dbname or args.scratch_db == args.maintenance_db:
            raise Usage("--scratch-db must name a database other than the checked one")
    except Usage as exc:
        build_parser().print_usage(sys.stderr)
        print("%s: ERROR: %s" % (PROG, exc), file=sys.stderr)
        if status_dir:
            write_task_status(status_dir, STATUS_TASK, started, utc_now(), 2,
                              "usage error: %s" % exc, stale_hours)
        return 2
    status_dir, stale_hours, log_file = args.status_dir, args.status_stale_hours, args.log_file

    out, errors = [], []
    try:
        code, summary = run_check(args, out)
        log_entry = ("OK " if code == 0 else "DIFFERS ") + summary
    except Fail as exc:
        code, summary = 2, "error: %s" % exc
        errors.append("%s: ERROR: %s" % (PROG, exc))
        log_entry = "ERROR %s" % exc
    except KeyboardInterrupt:
        code, summary, log_entry = 2, "error: interrupted", "ERROR interrupted"
        errors.append("%s: ERROR: interrupted" % PROG)
    except Exception as exc:  # anything unforeseen still ends in the status file
        errors.append(traceback.format_exc().rstrip())
        code, summary = 2, "unexpected error: %s: %s" % (type(exc).__name__, exc)
        errors.append("%s: ERROR: %s" % (PROG, summary))
        log_entry = "ERROR %s" % summary
    # Reporting cannot change the verdict: a closed output is only a warning.
    try:
        if out:
            print("\n".join(out), flush=True)
        if errors:
            print("\n".join(errors), file=sys.stderr, flush=True)
    except OSError as exc:
        try:
            print("%s: WARNING: could not write the output: %s" % (PROG, exc), file=sys.stderr)
        except OSError:
            pass
    log_line(log_file, log_entry)
    if status_dir:
        write_task_status(status_dir, STATUS_TASK, started, utc_now(), code, summary,
                          stale_hours)
    return code


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""The migrations reproduce a fresh install of design_docs/schema.sql.

    python tests/check_migrations.py [--pg-exec CMD] [--db-prefix P] [--client-dir DIR]
    python tests/check_migrations.py --self-test [--pg-exec CMD] [--db-prefix P]
    python tests/check_migrations.py --freeze-launch

Before launch (no launched schema in design_docs/migrations/launch/ and no
migration NNN_name.sql directly in design_docs/migrations/; pre-launch/ is an
archive and does not count) it only reads files: schema.sql must seed schema
version 1 and every client constant must be 1. It needs no database. From
FREEZE_DUE on (2027-02-01) this mode FAILS: a launch whose schema was never
frozen would let a later edit of schema.sql with no migration pass.

In both modes, when a CarasLabDB-client checkout is beside the repository (or
--client-dir names one), the three clients' schema-version constants are
printed and must equal the server's; without one it says so and passes.

From launch on (design_docs/migrations/launch/ exists) it checks:

- launch/ holds the schema as launched: launch/schema.sql and launch/grants.sql,
  byte for byte the files design_docs/schema.sql and design_docs/grants.sql
  of the commit launch/launch.json names, with the SHA-256 it records. A
  missing or unreadable launch/, or a commit that is not in this clone, fails:
  fetch the history (CI checks out with fetch-depth 0), or pass
  --no-history-check to leave that one comparison out, which is said.
- the migrations are design_docs/migrations/NNN_name.sql, numbered without a
  gap from the launched version + 1 (002), and nothing else is there but
  README.md, pre-launch/ and launch/;
- every function and view a migration defines (its last definition, unless a
  later DROP removes it) is byte for byte schema.sql's, from its name to its
  semicolon;
- on two new databases: launch/schema.sql, launch/grants.sql, every migration
  in order (each with psql -1, as the upgrade runbook applies them) and then
  design_docs/grants.sql on one; schema.sql and grants.sql on the other.
  After each migration lab.schema_version must hold exactly the versions from
  the launched one to the migration's own number; the fresh install must hold
  only schema.sql's version, which must be the last migration's number and
  every client constant. pg_dump --schema-only of the two, privileges
  included, must be the same, as normalised by tools/check_schema_drift.py
  (only the version lines and random keys of the dump's header and end are
  left out, and the grants within one object's privileges are compared in
  any order: they come in the order they were made), and so must the rows
  of every lab table but schema_version and row_history, without the columns
  whose default is the clock (now() and the like). Rows a migration wrote to
  row_history are reported, not compared: a fresh install has none.

The version constants of this repository are the MCP server's
db.SCHEMA_VERSION and the forms server's SCHEMA_VERSION, read as text: each
must be found exactly once. (The clients' constants are in CarasLabDB-client;
a change they must follow is a pull request there.)

--self-test proves the checker on fixtures in a temporary folder (a launched
schema frozen with --freeze-launch in a throw-away git repository, a
migration that reproduces the fresh schema, and variants that must fail: a
column in another position, a function or view text that differs, a missing
or wrong version row, a gap in the numbering, a stale privilege, a missing
seeded row, ...), and checks that the parser finds every function and view
of the real schema.sql. It needs the database server.

--freeze-launch is the launch step: it copies design_docs/schema.sql and
grants.sql, as committed at HEAD, to design_docs/migrations/launch/ with
launch.json. Commit what it writes.

The databases (named --db-prefix + upgraded_ / fresh_ + a random part) are
created on the server the PG* variables name, as the connecting login (a
superuser in CI, since grants.sql creates roles), and dropped at the end; an
existing name is never used. --pg-exec runs psql and pg_dump through a
prefix (pg_dump refuses a server newer than itself), as tools/backup_lab.py.
Standard library only.

Exit status: 0 the check passed; 1 it failed; 2 usage or environment error.
"""

import argparse
import datetime
import difflib
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "tools"))

import check_schema_drift as drift  # noqa: E402

PROG = "check_migrations"
PRE_LAUNCH_VERSION = 1
# The day after which "not launched yet" is no longer believed: without
# design_docs/migrations/launch/ the check fails from then on. Moved only in a
# commit of its own, when the launch has slipped (migrations/README.md).
FREEZE_DUE = datetime.date(2027, 2, 1)
LAUNCH_FORMAT = "caraslabdb-migration-launch/1"
MIGRATION_NAME = re.compile(r"(?P<number>[0-9]{3})_[a-z0-9][a-z0-9_]*\.sql\Z")
DIFF_LINES_SHOWN = 1000

# (what, file relative to the repository, pattern whose group 1 is the version)
CLIENT_CONSTANTS = (
    ("db.SCHEMA_VERSION (MCP server)", "mcp-server/src/caraslabdb_mcp/db.py",
     r"^SCHEMA_VERSION\s*=\s*([0-9]+)\s*$"),
    ("SCHEMA_VERSION (forms server)", "web/forms/server.py",
     r"^SCHEMA_VERSION\s*=\s*([0-9]+)\s*$"),
)
# The same, in a checkout of CarasLabDB-client (another repository: CI has
# none beside this one, so there these are not compared).
SIBLING_CONSTANTS = (
    ("SchemaVersionExpected (MATLAB client)", "matlab/@CarasLabDB/CarasLabDB.m",
     r"^\s*SchemaVersionExpected\s*=\s*([0-9]+)\s*(?:%.*)?$"),
    ("SCHEMA_VERSION_EXPECTED (Python client)", "python/src/caraslabdb/_base.py",
     r"^\s*SCHEMA_VERSION_EXPECTED\s*=\s*([0-9]+)\s*(?:#.*)?$"),
    ("schema_version_expected (R client)", "r/caraslabdb/R/client.R",
     r"^\s*schema_version_expected\s*=\s*([0-9]+)\s*,?\s*(?:#.*)?$"),
)


def today():
    """The date the FREEZE_DUE guard compares with (--self-test replaces it)."""
    return datetime.date.today()


class Layout:
    """Where the files are, relative to a repository root."""

    def __init__(self, root, constants=CLIENT_CONSTANTS, client_dir=None,
                 sibling_constants=SIBLING_CONSTANTS):
        self.root = root
        self.client_dir = client_dir          # a CarasLabDB-client checkout, or None
        self.sibling_constants = sibling_constants
        self.schema = os.path.join(root, "design_docs", "schema.sql")
        self.grants = os.path.join(root, "design_docs", "grants.sql")
        self.migrations = os.path.join(root, "design_docs", "migrations")
        self.launch = os.path.join(self.migrations, "launch")
        self.constants = constants

    def rel(self, path):
        return os.path.relpath(path, self.root).replace(os.sep, "/")


class Result:
    def __init__(self):
        self.problems = []     # each fails the check
        self.notes = []        # said, not failed
        self.mode = None
        self.raw_dumps_equal = None
        self.compared = False


def read_bytes(path):
    with open(path, "rb") as src:
        return src.read()


def indent(text, by="    "):
    return "\n".join(by + line if line else line for line in text.splitlines())


# ---------------------------------------------------------------------------
# SQL text: statements, and the functions and views they define
# ---------------------------------------------------------------------------
class SqlText(Exception):
    pass


IDENT_CHAR = re.compile(r"[A-Za-z0-9_$\u0080-\U0010ffff]")
DOLLAR_TAG = re.compile(r"\$(?:[A-Za-z_\u0080-\U0010ffff][A-Za-z0-9_\u0080-\U0010ffff]*)?\$")


def _skip_quoted(text, i, quote, backslash=False):
    """Index just past the quoted text that opens at i."""
    j, n = i + 1, len(text)
    while j < n:
        c = text[j]
        if backslash and c == "\\":
            j += 2
        elif c == quote:
            if text.startswith(quote, j + 1):
                j += 2
            else:
                return j + 1
        else:
            j += 1
    raise SqlText("a %s opened at offset %d is not closed" % (quote, i))


def statements(text):
    """(start, end) of every SQL statement in a psql script: start at its first
    character that is not white space or a comment, end at its semicolon
    (excluded). Comments, quoted text and dollar-quoted bodies are skipped
    whole; a backslash command (\\set, \\gexec, ...) ends what precedes it and
    runs to the end of its line."""
    found, start, i, n = [], None, 0, len(text)
    while i < n:
        c = text[i]
        if text.startswith("--", i):
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if text.startswith("/*", i):
            depth, i = 1, i + 2
            while i < n and depth:
                if text.startswith("/*", i):
                    depth, i = depth + 1, i + 2
                elif text.startswith("*/", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
            if depth:
                raise SqlText("a comment is not closed")
            continue
        if c.isspace():
            i += 1
            continue
        if c == "\\":
            if start is not None:
                found.append((start, i))
                start = None
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if start is None:
            start = i
        if c == "'":
            escape = (i > 0 and text[i - 1] in "eE"
                      and (i < 2 or not IDENT_CHAR.match(text[i - 2])))
            i = _skip_quoted(text, i, "'", backslash=escape)
        elif c == '"':
            i = _skip_quoted(text, i, '"')
        elif c == "$" and (i == 0 or not IDENT_CHAR.match(text[i - 1])):
            match = DOLLAR_TAG.match(text, i)
            if match:
                close = text.find(match.group(0), match.end())
                if close < 0:
                    raise SqlText("the dollar quote %s at offset %d is not closed"
                                  % (match.group(0), i))
                i = close + len(match.group(0))
            else:
                i += 1
        elif c == ";":
            found.append((start, i))
            start, i = None, i + 1
        else:
            i += 1
    if start is not None:
        found.append((start, n))
    return found


IDENT = r'(?:"(?:[^"]|"")+"|[A-Za-z_][A-Za-z0-9_$]*)'
QUALIFIED = re.compile(r"(?P<a>%s)(?:\s*\.\s*(?P<b>%s))?" % (IDENT, IDENT))
CREATE = re.compile(r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:TEMP|TEMPORARY)\s+)?(?:RECURSIVE\s+)?"
                    r"(?P<kind>FUNCTION|PROCEDURE|MATERIALIZED\s+VIEW|VIEW)\s+"
                    r"(?:IF\s+NOT\s+EXISTS\s+)?", re.I | re.A)
DROP = re.compile(r"DROP\s+(?P<kind>FUNCTION|PROCEDURE|ROUTINE|MATERIALIZED\s+VIEW|VIEW)\s+"
                  r"(?:IF\s+EXISTS\s+)?", re.I | re.A)
ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _ident(token):
    if token.startswith('"'):
        return token[1:-1].replace('""', '"')
    return token.translate(ASCII_LOWER)


def _name_at(text, pos):
    """(schema or None, name, end) of the qualified name at pos."""
    match = QUALIFIED.match(text, pos)
    if not match:
        raise SqlText("no name at %r" % text[pos:pos + 40])
    if match.group("b"):
        return _ident(match.group("a")), _ident(match.group("b")), match.end()
    return None, _ident(match.group("a")), match.end()


def _parens_at(text, pos):
    """End (just past) of the parenthesised text that opens at pos."""
    depth, i = 0, pos
    while i < len(text):
        c = text[i]
        if c == "'":
            i = _skip_quoted(text, i, "'")
            continue
        if c == '"':
            i = _skip_quoted(text, i, '"')
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise SqlText("a parenthesis is not closed")


def _family(kind):
    kind = " ".join(kind.lower().split())
    return {"procedure": "function", "routine": "function"}.get(kind, kind)


def definitions(text):
    """The CREATE and DROP of functions, procedures and views in a script, in
    order: ("define", family, schema, name, args, body, line) and ("drop",
    family, schema, name, None, None, line). `body` is the statement from the
    name to its end (the semicolon excluded); `args` the argument list with its
    white space collapsed (functions; '' for views)."""
    events = []
    for start, end in statements(text):
        statement = text[start:end]
        line = text.count("\n", 0, start) + 1
        match = CREATE.match(statement)
        if match:
            family = _family(match.group("kind"))
            schema, name, pos = _name_at(statement, match.end())
            args = ""
            if family == "function":
                open_at = pos + len(statement[pos:]) - len(statement[pos:].lstrip())
                if not statement.startswith("(", open_at):
                    raise SqlText("line %d: no argument list after %s" % (line, name))
                args = " ".join(statement[open_at:_parens_at(statement, open_at)].split())
            events.append(("define", family, schema, name, args, statement[match.end():], line))
            continue
        match = DROP.match(statement)
        if match:
            family = _family(match.group("kind"))
            pos = match.end()
            while True:
                schema, name, pos = _name_at(statement, pos)
                events.append(("drop", family, schema, name, None, None, line))
                rest = statement[pos:]
                pos += len(rest) - len(rest.lstrip())
                if statement.startswith("(", pos):
                    pos = _parens_at(statement, pos)
                    rest = statement[pos:]
                    pos += len(rest) - len(rest.lstrip())
                if not statement.startswith(",", pos):
                    break
                rest = statement[pos + 1:]
                pos += 1 + len(rest) - len(rest.lstrip())
    return events


def describe_definition(family, schema, name, args):
    qualified = name if schema is None else "%s.%s" % (schema, name)
    return "%s %s%s" % (family, qualified, args)


def check_definitions(layout, migrations, result):
    """Every function and view the migrations leave defined is schema.sql's,
    byte for byte from its name to its semicolon."""
    try:
        in_schema = {}
        for event in definitions(read_bytes(layout.schema).decode("utf-8")):
            if event[0] == "define":
                in_schema[event[1:5]] = event[5]
    except (SqlText, UnicodeDecodeError) as exc:
        result.problems.append("cannot read the definitions of %s: %s"
                               % (layout.rel(layout.schema), exc))
        return
    final = {}
    for _number, path in migrations:
        try:
            events = definitions(read_bytes(path).decode("utf-8"))
        except (SqlText, UnicodeDecodeError) as exc:
            result.problems.append("cannot read the definitions of %s: %s"
                                   % (layout.rel(path), exc))
            continue
        for action, family, schema, name, args, body, line in events:
            if action == "drop":
                for key in [k for k in final if k[0] == family and k[2] == name
                            and (schema is None or k[1] == schema)]:
                    del final[key]
            else:
                final[(family, schema, name, args)] = (path, line, body)
    for key, (path, line, body) in final.items():
        family, schema, name, args = key
        if schema == "pg_temp":
            continue          # a helper of the migration's own session
        where = "%s line %d" % (layout.rel(path), line)
        if key not in in_schema:
            others = [describe_definition(*k) for k in in_schema
                      if k[0] == family and k[2] == name]
            result.problems.append(
                "%s defines %s, which %s does not define%s" % (
                    where, describe_definition(*key), layout.rel(layout.schema),
                    "; it defines " + ", ".join(others) if others else
                    " (a migration's helper goes in a DO block or in pg_temp)"))
        elif body != in_schema[key]:
            diff = difflib.unified_diff(in_schema[key].splitlines(), body.splitlines(),
                                        layout.rel(layout.schema), layout.rel(path),
                                        n=2, lineterm="")
            result.problems.append(
                "%s: the definition of %s is not byte for byte the one in %s:\n%s" % (
                    where, describe_definition(*key), layout.rel(layout.schema),
                    indent("\n".join(diff) or "(they differ in their line endings)")))


# ---------------------------------------------------------------------------
# Versions
# ---------------------------------------------------------------------------
INSERT_VERSION = re.compile(r"INSERT\s+INTO\s+lab\s*\.\s*schema_version\b", re.I | re.A)


def seeded_version(layout, result):
    """The version schema.sql's one INSERT INTO lab.schema_version seeds, or None."""
    rel = layout.rel(layout.schema)
    try:
        text = read_bytes(layout.schema).decode("utf-8")
        found = [text[s:e] for s, e in statements(text) if INSERT_VERSION.match(text[s:e])]
    except (OSError, SqlText, UnicodeDecodeError) as exc:
        result.problems.append("cannot read %s: %s" % (rel, exc))
        return None
    if len(found) != 1:
        result.problems.append("%s has %d INSERT INTO lab.schema_version statements; it must "
                               "have one, seeding the version it installs" % (rel, len(found)))
        return None
    statement = found[0]
    match = re.search(r"\bVALUES\s*", statement, re.I)
    versions, pos = [], match.end() if match else len(statement)
    try:
        while match and statement.startswith("(", pos):
            close = _parens_at(statement, pos)
            row = re.match(r"\(\s*([0-9]+)\s*,", statement[pos:close])
            if not row:
                break
            versions.append(int(row.group(1)))
            rest = statement[close:]
            pos = close + len(rest) - len(rest.lstrip())
            if not statement.startswith(",", pos):
                break
            rest = statement[pos + 1:]
            pos += 1 + len(rest) - len(rest.lstrip())
    except SqlText:
        versions = []
    tail = statement[pos:]
    if len(versions) != 1 or not re.fullmatch(r"(?:ON\s+CONFLICT\b.*)?", tail, re.I | re.S):
        result.problems.append("cannot read the one version %s seeds from: %s"
                               % (rel, " ".join(statement.split())))
        return None
    return versions[0]


def client_versions(layout, result):
    """[(what, file, version)] of the client constants; None where not read."""
    found = []
    for what, rel, pattern in layout.constants:
        path = os.path.join(layout.root, rel)
        try:
            text = read_bytes(path).decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            result.problems.append("cannot read %s (%s): %s" % (rel, what, exc))
            found.append((what, rel, None))
            continue
        values = re.findall(pattern, text, re.M)
        if len(values) != 1:
            result.problems.append("%s: %s found %d times, not once (pattern %s): fix the "
                                   "file or this check's CLIENT_CONSTANTS"
                                   % (rel, what, len(values), pattern))
            found.append((what, rel, None))
        else:
            found.append((what, rel, int(values[0])))
    return found


def check_versions(layout, version, why, result):
    seeded = seeded_version(layout, result)
    if seeded is not None and seeded != version:
        result.problems.append("%s seeds schema version %d; %s it must be %d"
                               % (layout.rel(layout.schema), seeded, why, version))
    for what, rel, value in client_versions(layout, result):
        if value is not None and value != version:
            result.problems.append("%s in %s is %d; %s it must be %d"
                                   % (what, rel, value, why, version))
    return seeded


def check_siblings(layout, version, result):
    """The clients' constants in layout.client_dir must equal VERSION."""
    if layout.client_dir is None or version is None:
        return
    if not os.path.isdir(layout.client_dir):
        result.notes.append("no CarasLabDB-client checkout at %s: the clients' schema-version "
                            "constants are not compared" % layout.client_dir)
        return
    client = Layout(layout.client_dir, constants=layout.sibling_constants)
    for what, rel, value in client_versions(client, result):
        if value is None:
            continue
        result.notes.append("%s is %d (%s in %s)" % (what, value, rel, layout.client_dir))
        if value != version:
            result.problems.append("%s in %s of %s is %d; the server's schema version is %d"
                                   % (what, rel, layout.client_dir, value, version))


# ---------------------------------------------------------------------------
# The migrations and the launched schema
# ---------------------------------------------------------------------------
def list_migrations(layout, result):
    """[(number, path)] of design_docs/migrations/NNN_name.sql, in order."""
    try:
        names = sorted(os.listdir(layout.migrations))
    except OSError as exc:
        result.problems.append("cannot list %s: %s" % (layout.rel(layout.migrations), exc))
        return []
    found = []
    for name in names:
        path = os.path.join(layout.migrations, name)
        if name == "README.md" and os.path.isfile(path):
            continue
        if name in ("pre-launch", "launch") and os.path.isdir(path):
            continue
        match = MIGRATION_NAME.match(name)
        if match and os.path.isfile(path):
            found.append((int(match.group("number")), path))
            continue
        result.problems.append(
            "unexpected %s in %s: a migration is a file NNN_name.sql (three digits, a "
            "lower-case name) directly in it, and nothing else belongs there but "
            "README.md, pre-launch/ and launch/"
            % ("folder " + name + "/" if os.path.isdir(path) else "file " + name,
               layout.rel(layout.migrations)))
    return found


def check_numbering(layout, migrations, first, result):
    numbers = [number for number, _path in migrations]
    expected = list(range(first, first + len(numbers)))
    if numbers == expected:
        return
    seen = set()
    for number in numbers:
        if number in seen:
            result.problems.append("two migrations are numbered %03d" % number)
        seen.add(number)
    missing = [n for n in range(first, max(numbers + [first]) + 1) if n not in seen]
    result.problems.append(
        "the migrations must be numbered from %03d without a gap; found %s%s" % (
            first, ", ".join("%03d" % n for n in numbers),
            " (missing: %s)" % ", ".join("%03d" % n for n in missing) if missing else ""))


class Launch:
    def __init__(self, version, schema, grants):
        self.version, self.schema, self.grants = version, schema, grants


def git(layout, *args):
    try:
        proc = subprocess.run(["git", "-C", layout.root] + list(args), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE)
    except OSError as exc:
        return None, str(exc)
    if proc.returncode != 0:
        return None, drift.decode(proc.stderr).strip()
    return proc.stdout, None


def load_launch(layout, check_history, result):
    """The launched schema from design_docs/migrations/launch/, or None."""
    rel = layout.rel(layout.launch)
    try:
        names = sorted(os.listdir(layout.launch))
    except OSError as exc:
        result.problems.append("cannot list %s: %s" % (rel, exc))
        return None
    if names != ["grants.sql", "launch.json", "schema.sql"]:
        result.problems.append("%s must hold exactly grants.sql, launch.json and schema.sql; it "
                               "holds %s" % (rel, ", ".join(names) or "nothing"))
        return None
    try:
        record = json.loads(read_bytes(os.path.join(layout.launch, "launch.json")).decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        result.problems.append("cannot read %s/launch.json: %s" % (rel, exc))
        return None
    sources = {"schema.sql": "design_docs/schema.sql", "grants.sql": "design_docs/grants.sql"}
    shape_ok = (
        isinstance(record, dict)
        and set(record) == {"format", "version", "commit", "files"}
        and record["format"] == LAUNCH_FORMAT
        and type(record["version"]) is int and record["version"] >= 1
        and isinstance(record["commit"], str)
        and re.fullmatch(r"[0-9a-f]{40}", record["commit"]) is not None
        and isinstance(record["files"], dict) and set(record["files"]) == set(sources)
        and all(isinstance(record["files"][n], dict)
                and set(record["files"][n]) == {"source", "sha256"}
                and record["files"][n]["source"] == sources[n]
                and isinstance(record["files"][n]["sha256"], str)
                and re.fullmatch(r"[0-9a-f]{64}", record["files"][n]["sha256"]) is not None
                for n in sources))
    if not shape_ok:
        result.problems.append("%s/launch.json is not a %s record (as --freeze-launch writes "
                               "it)" % (rel, LAUNCH_FORMAT))
        return None
    copies = {}
    for name in sources:
        data = read_bytes(os.path.join(layout.launch, name))
        copies[name] = data
        if hashlib.sha256(data).hexdigest() != record["files"][name]["sha256"]:
            result.problems.append("%s/%s does not have the SHA-256 launch.json records: the "
                                   "launched schema is never edited" % (rel, name))
    if not check_history:
        result.notes.append("NOT CHECKED (--no-history-check): that %s holds the files of "
                            "commit %s" % (rel, record["commit"]))
    else:
        top, err = git(layout, "rev-parse", "--show-toplevel")
        present = None
        if top is not None:
            present, err = git(layout, "cat-file", "-e", record["commit"] + "^{commit}")
        if top is None or present is None:
            result.problems.append(
                "commit %s, which launch.json names, cannot be read from this clone (%s): "
                "fetch the full history (git fetch --unshallow), or pass --no-history-check "
                "to leave this one comparison out" % (record["commit"], err))
        else:
            top = top.decode("utf-8").strip()
            for name, source in sources.items():
                path = os.path.relpath(os.path.join(layout.root, source), top)
                blob, err = git(layout, "show", "%s:%s" % (record["commit"],
                                                          path.replace(os.sep, "/")))
                if blob is None:
                    result.problems.append("cannot read %s at commit %s: %s"
                                           % (source, record["commit"], err))
                elif blob != copies[name]:
                    hint = ""
                    if blob.replace(b"\r\n", b"\n") == copies[name].replace(b"\r\n", b"\n"):
                        hint = " (only in their line endings: check out with LF)"
                    result.problems.append("%s/%s differs from %s at commit %s%s"
                                           % (rel, name, source, record["commit"], hint))
    return Launch(record["version"], copies["schema.sql"], copies["grants.sql"])


# ---------------------------------------------------------------------------
# Building the two databases and comparing them
# ---------------------------------------------------------------------------
VERSIONS_SQL = ("SELECT coalesce(string_agg(version::text, ',' ORDER BY version), '') "
                "FROM lab.schema_version")
TABLES_SQL = r"""
SELECT c.relname,
       coalesce(string_agg(quote_literal(a.attname), ',' ORDER BY a.attnum)
                FILTER (WHERE pg_get_expr(d.adbin, d.adrelid) ~
                    '^((now|clock_timestamp|statement_timestamp|transaction_timestamp)\(\)|CURRENT_TIMESTAMP|CURRENT_DATE|CURRENT_TIME|LOCALTIMESTAMP|LOCALTIME)$'),
                '')
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
LEFT JOIN pg_attrdef d ON d.adrelid = c.oid AND d.adnum = a.attnum
WHERE n.nspname = 'lab' AND c.relkind IN ('r', 'p')
GROUP BY c.relname
ORDER BY c.relname
"""
NOT_COMPARED = ("schema_version", "row_history")


def table_rows(pg, db):
    """{table: sorted rows as JSON text, without the clock-default columns} of
    every lab table but schema_version and row_history."""
    parts = []
    for table, clock_columns in pg.query(db, TABLES_SQL):
        if table in NOT_COMPARED:
            continue
        parts.append("SELECT %s, (to_jsonb(t) - ARRAY[%s]::text[])::text FROM lab.%s t"
                     % (drift.quote_literal(table), clock_columns, drift.quote_ident(table)))
    rows = {}
    if parts:
        for table, row in pg.query(db, " UNION ALL ".join(parts) + " ORDER BY 1, 2"):
            rows.setdefault(table, []).append(row)
    return rows


def versions_of(pg, db):
    return [int(v) for v in pg.query(db, VERSIONS_SQL)[0][0].split(",") if v]


def shown(lines, limit=DIFF_LINES_SHOWN):
    if len(lines) <= limit:
        return "\n".join(lines)
    return "\n".join(lines[:limit] + ["... %d more lines (--diff-file FILE writes them all)"
                                      % (len(lines) - limit)])


def check_databases(pg, layout, launch, migrations, seeded, result, options):
    token = "%s_%s" % (time.strftime("%Y%m%d%H%M%S", time.gmtime()), secrets.token_hex(3))
    upgraded = options.db_prefix + "upgraded_" + token
    fresh = options.db_prefix + "fresh_" + token
    maintenance = options.maintenance_db
    created = []
    try:
        for name in (upgraded, fresh):
            pg.create_database(maintenance, name)
            created.append(name)

        def apply(db, label, data, single_transaction=False):
            code, err = pg.script(db, data, single_transaction=single_transaction)
            if code != 0:
                result.problems.append("applying %s to %s failed:\n%s"
                                       % (label, "the upgraded database" if db == upgraded
                                          else "the fresh install", indent(drift.tail(err))))
                return False
            return True

        launch_rel = layout.rel(layout.launch)
        up = apply(upgraded, launch_rel + "/schema.sql", launch.schema)
        if up and versions_of(pg, upgraded) != [launch.version]:
            result.problems.append("%s/schema.sql installs versions %s, not %d alone"
                                   % (launch_rel, versions_of(pg, upgraded), launch.version))
        up = up and apply(upgraded, launch_rel + "/grants.sql", launch.grants)
        for number, path in migrations:
            if not up:
                break
            up = apply(upgraded, layout.rel(path), read_bytes(path), single_transaction=True)
            if up:
                held = versions_of(pg, upgraded)
                want = list(range(launch.version, number + 1))
                if held != want:
                    result.problems.append(
                        "after %s, lab.schema_version holds %s; it must hold %s: each "
                        "migration inserts the row of its own number, and only that"
                        % (layout.rel(path), ",".join(map(str, held)) or "nothing",
                           ",".join(map(str, want))))
        up = up and apply(upgraded, layout.rel(layout.grants), read_bytes(layout.grants))

        fr = apply(fresh, layout.rel(layout.schema), read_bytes(layout.schema))
        if fr and seeded is not None and versions_of(pg, fresh) != [seeded]:
            result.problems.append("a fresh install from %s holds schema versions %s, not %d "
                                   "alone" % (layout.rel(layout.schema),
                                              versions_of(pg, fresh), seeded))
        fr = fr and apply(fresh, layout.rel(layout.grants), read_bytes(layout.grants))
        if not (up and fr):
            return

        fresh_label = "fresh install (schema.sql + grants.sql)"
        upgraded_label = "upgraded (launch/ + migrations + grants.sql)"
        raw_fresh, raw_upgraded = pg.dump_schema(fresh), pg.dump_schema(upgraded)
        dumps = []
        for db, raw in ((fresh, raw_fresh), (upgraded, raw_upgraded)):
            dump = drift.normalise_dump(raw)
            dump.entries.append(drift.database_privileges(pg, db, "lab"))
            dumps.append(dump)
        result.raw_dumps_equal = dumps[0].raw_lines() == dumps[1].raw_lines()
        comparison = drift.compare_dumps(dumps[0], dumps[1], fresh_label, upgraded_label)
        result.compared = True
        if not comparison.same:
            result.problems.append(
                "pg_dump --schema-only of the upgraded database differs from a fresh "
                "install:\n%s\n\n%s" % (indent("\n".join(comparison.differences)),
                                        indent(shown(comparison.diff))))
            if options.diff_file:
                with open(options.diff_file, "w", encoding="utf-8", newline="\n") as out:
                    out.write("\n".join(comparison.diff) + "\n")

        rows_fresh, rows_upgraded = table_rows(pg, fresh), table_rows(pg, upgraded)
        for table in sorted(set(rows_fresh) | set(rows_upgraded)):
            a, b = rows_fresh.get(table, []), rows_upgraded.get(table, [])
            if a == b:
                continue
            only_fresh, only_upgraded = sorted(set(a) - set(b)), sorted(set(b) - set(a))
            lines = []
            if only_fresh:
                lines += ["rows only in the fresh install:"] + only_fresh[:10]
            if only_upgraded:
                lines += ["rows only in the upgraded database:"] + only_upgraded[:10]
            if not lines:
                lines = ["the same rows, in other numbers"]
            result.problems.append("lab.%s holds other rows after the upgrade than after a "
                                   "fresh install:\n%s" % (table, indent("\n".join(lines))))
        for db, label in ((upgraded, "the upgraded database"), (fresh, "the fresh install")):
            if pg.query(db, "SELECT to_regclass('lab.row_history') IS NULL") == [("t",)]:
                continue
            count = int(pg.query(db, "SELECT count(*) FROM lab.row_history")[0][0])
            if count:
                result.notes.append("%s has %d lab.row_history row(s), not compared"
                                    % (label, count))
    finally:
        for name in created:
            try:
                pg.drop_database(maintenance, name)
            except drift.Fail as exc:
                print("%s: WARNING: could not drop database %s: %s" % (PROG, name, exc),
                      file=sys.stderr)


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------
def check(layout, pg, options):
    result = Result()
    migrations = list_migrations(layout, result)
    if not os.path.isdir(layout.launch):
        if migrations:
            result.mode = "broken"
            result.problems.append(
                "%d migration(s) in %s but no launched schema in %s: the comparison needs the "
                "schema as launched (--freeze-launch writes it at launch)"
                % (len(migrations), layout.rel(layout.migrations), layout.rel(layout.launch)))
            return result
        result.mode = "pre-launch"
        now = today()
        if now >= FREEZE_DUE:
            result.problems.append(
                "today is %s, on or after FREEZE_DUE (%s), and %s does not exist.\n"
                "If the database has been launched: run\n"
                "    python tests/check_migrations.py --freeze-launch\n"
                "and commit %s. It freezes schema.sql and grants.sql as committed at HEAD, so "
                "if either changed since the server was installed, run it on the commit that "
                "was installed and make the later change migration 002.\n"
                "If the launch has slipped: move FREEZE_DUE in tests/check_migrations.py, in "
                "a commit of its own."
                % (now.isoformat(), FREEZE_DUE.isoformat(), layout.rel(layout.launch),
                   layout.rel(layout.launch)))
        seeded = check_versions(layout, PRE_LAUNCH_VERSION, "before launch (no migration)",
                                result)
        check_siblings(layout, seeded, result)
        return result

    result.mode = "launched"
    launch = load_launch(layout, options.history, result)
    if launch is None:
        return result
    check_numbering(layout, migrations, launch.version + 1, result)
    last = max([launch.version] + [number for number, _path in migrations])
    seeded = check_versions(layout, last, "with the migrations up to %03d" % last
                            if migrations else "with no migration since launch", result)
    check_siblings(layout, seeded, result)
    check_definitions(layout, migrations, result)
    check_databases(pg, layout, launch, migrations, seeded, result, options)
    return result


def report(result, layout, migrations_count=None):
    for note in result.notes:
        print("%s: note: %s" % (PROG, note))
    if result.problems:
        print("%s: FAILED (%d problem(s)):" % (PROG, len(result.problems)))
        for problem in result.problems:
            print("- " + problem.replace("\n", "\n  "))
        return 1
    if result.mode == "pre-launch":
        print("%s: OK (before launch: no migration and no launched schema in %s; schema.sql "
              "seeds version %d and the %d client constants are %d)"
              % (PROG, layout.rel(layout.migrations), PRE_LAUNCH_VERSION, len(layout.constants),
                 PRE_LAUNCH_VERSION))
    else:
        print("%s: OK (the launched schema and %d migration(s) give what a fresh install "
              "gives)" % (PROG, migrations_count or 0))
    return 0


# ---------------------------------------------------------------------------
# --freeze-launch
# ---------------------------------------------------------------------------
def freeze_launch(layout):
    """Write design_docs/migrations/launch/ from HEAD; return the problems."""
    result = Result()
    if os.path.exists(layout.launch):
        return ["%s exists: the launched schema is frozen once" % layout.rel(layout.launch)]
    if list_migrations(layout, result):
        result.problems.append("there are migrations already; the launched schema is frozen "
                               "before the first one")
    version = check_versions(layout, PRE_LAUNCH_VERSION, "at launch", result)
    head, err = git(layout, "rev-parse", "--verify", "HEAD^{commit}")
    top, err2 = git(layout, "rev-parse", "--show-toplevel")
    if head is None or top is None:
        result.problems.append("cannot read the repository's HEAD: %s" % (err or err2))
    if result.problems:
        return result.problems
    head, top = head.decode().strip(), top.decode().strip()
    files = {}
    for name, path in (("schema.sql", layout.schema), ("grants.sql", layout.grants)):
        data = read_bytes(path)
        rel_top = os.path.relpath(path, top).replace(os.sep, "/")
        blob, err = git(layout, "show", "HEAD:" + rel_top)
        if blob != data:
            result.problems.append("%s is not as committed at HEAD (%s): commit it first"
                                   % (layout.rel(path), err or "it has changes"))
        files[name] = (layout.rel(path), data)
    if result.problems:
        return result.problems
    os.mkdir(layout.launch)
    record = {"format": LAUNCH_FORMAT, "version": version, "commit": head, "files": {}}
    for name, (source, data) in files.items():
        with open(os.path.join(layout.launch, name), "wb") as out:
            out.write(data)
        record["files"][name] = {"source": source, "sha256": hashlib.sha256(data).hexdigest()}
    with open(os.path.join(layout.launch, "launch.json"), "w", encoding="utf-8",
              newline="\n") as out:
        out.write(json.dumps(record, indent=2, sort_keys=True) + "\n")
    return []


# ---------------------------------------------------------------------------
# --self-test
# ---------------------------------------------------------------------------
FIX_HEAD = """-- Fixture schema of check_migrations.py --self-test.
CREATE SCHEMA IF NOT EXISTS lab;

CREATE TABLE lab.schema_version (
    version     integer PRIMARY KEY,
    applied_at  timestamptz NOT NULL DEFAULT now(),
    description text NOT NULL
);

CREATE TABLE lab.kind (
    code  text PRIMARY KEY,
    label text NOT NULL
);
"""
FIX_ITEM_V1 = """
CREATE TABLE lab.item (
    item_id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind    text NOT NULL REFERENCES lab.kind (code),
    note    text
);
"""
FIX_ITEM_V2 = """
CREATE TABLE lab.item (
    item_id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind    text NOT NULL REFERENCES lab.kind (code),
    note    text,
    weight  numeric
);
"""
FIX_LABEL_V1 = """
CREATE OR REPLACE FUNCTION lab.fn_label(p_code text) RETURNS text
    LANGUAGE sql STABLE
    SET search_path = pg_catalog, pg_temp
AS $$
    -- The label of a kind.
    SELECT k.label FROM lab.kind k WHERE k.code = p_code;
$$;
"""
FIX_LABEL_V2 = """
CREATE OR REPLACE FUNCTION lab.fn_label(p_code text) RETURNS text
    LANGUAGE sql STABLE
    SET search_path = pg_catalog, pg_temp
AS $$
    -- The label of a kind, or its code when it has none.
    SELECT coalesce(k.label, p_code) FROM lab.kind k WHERE k.code = p_code;
$$;
"""
FIX_LABELLED = """
CREATE OR REPLACE VIEW lab.item_labelled AS
    SELECT i.item_id, i.kind, lab.fn_label(i.kind) AS label
    FROM lab.item i;
"""
FIX_COUNT = """
CREATE OR REPLACE VIEW lab.kind_count AS
    SELECT k.code, count(i.item_id) AS items
    FROM lab.kind k LEFT JOIN lab.item i ON i.kind = k.code
    GROUP BY k.code;
"""
FIX_SEED = """
INSERT INTO lab.kind (code, label) VALUES ('a', 'Alpha'), ('b', 'Beta')%s
ON CONFLICT (code) DO NOTHING;

INSERT INTO lab.schema_version (version, description) VALUES
    (%d, 'Fresh install from schema.sql')
ON CONFLICT (version) DO NOTHING;
"""
FIX_SCHEMA_V1 = FIX_HEAD + FIX_ITEM_V1 + FIX_LABEL_V1 + FIX_LABELLED + FIX_SEED % ("", 1)
FIX_SCHEMA_V2 = (FIX_HEAD + FIX_ITEM_V2 + FIX_LABEL_V2 + FIX_LABELLED + FIX_COUNT
                 + FIX_SEED % (", ('c', 'Gamma')", 2))
# The grants name predefined roles, so the self-test creates no role. The
# current script lists them in the other order: after the upgrade the tables
# that existed at launch have their grants in the launched order, so the two
# dumps differ until the grants are compared in any order.
FIX_GRANTS_V1 = """\\set ON_ERROR_STOP 1
GRANT USAGE ON SCHEMA lab TO pg_read_all_stats, pg_monitor;
GRANT SELECT ON ALL TABLES IN SCHEMA lab TO pg_read_all_stats, pg_monitor;
"""
FIX_GRANTS_V2 = """\\set ON_ERROR_STOP 1
GRANT USAGE ON SCHEMA lab TO pg_monitor, pg_read_all_stats;
GRANT SELECT ON ALL TABLES IN SCHEMA lab TO pg_monitor, pg_read_all_stats;
"""
FIX_GUARD = """-- 002: item weights (check_migrations.py --self-test).
DO $$
BEGIN
    IF (SELECT max(version) FROM lab.schema_version) <> 1 THEN
        RAISE EXCEPTION 'this script upgrades schema version 1';
    END IF;
END;
$$;

ALTER TABLE lab.item ADD COLUMN weight numeric;
"""
FIX_MIGRATION_VERSION = """
INSERT INTO lab.schema_version (version, description) VALUES
    (%d, 'Item weights');
"""
FIX_MIGRATION = (FIX_GUARD + FIX_LABEL_V2 + FIX_COUNT
                 + "\nINSERT INTO lab.kind (code, label) VALUES ('c', 'Gamma');\n"
                 + FIX_MIGRATION_VERSION % 2)
FIX_CONSTANTS = (("fixture constant A", "clients/a.txt", r"^SCHEMA_VERSION = ([0-9]+)$"),
                 ("fixture constant B", "clients/b.txt", r"^\s*version_expected: ([0-9]+)$"))
MIGRATION_002 = "design_docs/migrations/002_item_weights.sql"


def fixture_launched(**changes):
    """The files of a fixture repository after launch: version 2, one migration."""
    files = {
        "design_docs/schema.sql": FIX_SCHEMA_V2,
        "design_docs/grants.sql": FIX_GRANTS_V2,
        MIGRATION_002: FIX_MIGRATION,
        "clients/a.txt": "SCHEMA_VERSION = 2\n",
        "clients/b.txt": "  version_expected: 2\n",
    }
    files.update(changes)
    return {path: text for path, text in files.items() if text is not None}


def write_files(root, files):
    for rel, text in files.items():
        path = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as out:
            out.write(text.encode("utf-8") if isinstance(text, str) else text)


def make_fixture(root, launched_files, launch_edit=None, launch_grants=FIX_GRANTS_V1,
                 launch_schema=FIX_SCHEMA_V1):
    """A git repository at `root` whose HEAD is the launch (version 1), frozen
    with freeze_launch, then the working tree changed to `launched_files`."""
    write_files(root, {
        "design_docs/schema.sql": launch_schema,
        "design_docs/grants.sql": launch_grants,
        "design_docs/migrations/README.md": "fixture\n",
        "design_docs/migrations/pre-launch/001_old.sql": "-- archived\n",
        "clients/a.txt": "SCHEMA_VERSION = 1\n",
        "clients/b.txt": "  version_expected: 1\n",
    })
    layout = Layout(root, FIX_CONSTANTS)
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=check", "-c", "user.email=check@invalid",
                  "-c", "commit.gpgsign=false", "commit", "-q", "-m", "launch"]):
        out, err = git(layout, *args)
        if out is None:
            raise drift.Fail("git %s in the fixture failed: %s" % (" ".join(args), err))
    problems = freeze_launch(layout)
    if problems:
        raise drift.Fail("--freeze-launch refused the fixture: %s" % "; ".join(problems))
    if launch_edit:
        launch_edit(layout)
    write_files(root, launched_files)
    return layout


def _edit_launch_schema(update_hash):
    def edit(layout):
        path = os.path.join(layout.launch, "schema.sql")
        data = read_bytes(path) + b"-- edited after launch\n"
        with open(path, "wb") as out:
            out.write(data)
        if update_hash:
            record_path = os.path.join(layout.launch, "launch.json")
            record = json.loads(read_bytes(record_path))
            record["files"]["schema.sql"]["sha256"] = hashlib.sha256(data).hexdigest()
            with open(record_path, "w", encoding="utf-8", newline="\n") as out:
                out.write(json.dumps(record, indent=2, sort_keys=True) + "\n")
    return edit


def _edit_launch_commit(layout):
    record_path = os.path.join(layout.launch, "launch.json")
    record = json.loads(read_bytes(record_path))
    record["commit"] = "0" * 40
    with open(record_path, "w", encoding="utf-8", newline="\n") as out:
        out.write(json.dumps(record, indent=2, sort_keys=True) + "\n")


def _prelaunch(root, files):
    write_files(root, files)
    return Layout(root, FIX_CONSTANTS)


FIX_SIBLING = (("fixture client", "client.txt", r"^version = ([0-9]+)$"),)


def _with_client(root, version):
    """The pre-launch fixture with a client checkout whose constant is VERSION
    (None: no checkout there)."""
    write_files(root, PRELAUNCH_FILES)
    client = os.path.join(root, "client-checkout")
    if version is not None:
        write_files(client, {"client.txt": "version = %d\n" % version})
    return Layout(root, FIX_CONSTANTS, client_dir=client, sibling_constants=FIX_SIBLING)


PRELAUNCH_FILES = {
    "design_docs/schema.sql": FIX_SCHEMA_V1,
    "design_docs/grants.sql": FIX_GRANTS_V1,
    "design_docs/migrations/README.md": "fixture\n",
    "design_docs/migrations/pre-launch/005_old.sql": "-- archived\n",
    "clients/a.txt": "SCHEMA_VERSION = 1\n",
    "clients/b.txt": "  version_expected: 1\n",
}

# (name, how to build it, what must be said: [] for a pass, else phrases
# that must each appear in the problems, and phrases that must not)
SELF_TEST_CASES = [
    ("pre-launch, versions 1", lambda r: _prelaunch(r, PRELAUNCH_FILES), [], []),
    ("pre-launch, schema.sql seeds 2",
     lambda r: _prelaunch(r, dict(PRELAUNCH_FILES, **{
         "design_docs/schema.sql": FIX_SCHEMA_V1.replace("(1, 'Fresh", "(2, 'Fresh")})),
     ["seeds schema version 2; before launch (no migration) it must be 1"], []),
    ("pre-launch, a constant not found",
     lambda r: _prelaunch(r, dict(PRELAUNCH_FILES, **{"clients/b.txt": "version: 1\n"})),
     ["fixture constant B found 0 times"], []),
    ("pre-launch, a migration with no launched schema",
     lambda r: _prelaunch(r, dict(PRELAUNCH_FILES, **{MIGRATION_002: FIX_MIGRATION})),
     ["no launched schema"], []),
    ("pre-launch, the day before the freeze is due",
     lambda r: _prelaunch(r, PRELAUNCH_FILES), [], []),
    ("pre-launch, on the day the freeze is due",
     lambda r: _prelaunch(r, PRELAUNCH_FILES),
     ["on or after FREEZE_DUE", "--freeze-launch", "launch has slipped"], []),
    ("pre-launch, long after the freeze was due",
     lambda r: _prelaunch(r, PRELAUNCH_FILES), ["on or after FREEZE_DUE"], []),
    ("launched, long after the freeze was due",
     lambda r: make_fixture(r, fixture_launched()), [], []),
    ("a client checkout that agrees", lambda r: _with_client(r, 1), [], []),
    ("a client checkout that differs", lambda r: _with_client(r, 2),
     ["fixture client in client.txt", "is 2; the server's schema version is 1"], []),
    ("no client checkout", lambda r: _with_client(r, None), [], []),
    ("a migration reproduces the fresh install",
     lambda r: make_fixture(r, fixture_launched()), [], []),
    ("after launch, no migration yet, schema.sql unchanged",
     lambda r: make_fixture(r, {"design_docs/schema.sql": FIX_SCHEMA_V1,
                                "design_docs/grants.sql": FIX_GRANTS_V1}), [], []),
    ("after launch, schema.sql changed with no migration",
     lambda r: make_fixture(r, {"design_docs/schema.sql": FIX_SCHEMA_V1.replace(
         "    note    text\n", "    note    text,\n    extra   text\n")}),
     ["differs: TABLE lab.item"], []),
    ("a column in another position",
     lambda r: make_fixture(r, fixture_launched(**{
         "design_docs/schema.sql": FIX_SCHEMA_V2.replace(
             "    note    text,\n    weight  numeric\n",
             "    weight  numeric,\n    note    text\n")})),
     ["differs: TABLE lab.item", "+    note text,"], []),
    ("a function body that differs",
     lambda r: make_fixture(r, fixture_launched(**{
         MIGRATION_002: FIX_MIGRATION.replace("or its code when it has none",
                                              "or else its code")})),
     ["the definition of function lab.fn_label(p_code text) is not byte for byte",
      "differs: FUNCTION lab.fn_label(text)"], []),
    ("a view whose text differs where pg_dump does not show it",
     lambda r: make_fixture(r, fixture_launched(**{
         MIGRATION_002: FIX_MIGRATION.replace("    GROUP BY k.code;",
                                              "    GROUP BY k.code -- per kind\n;")})),
     ["the definition of view lab.kind_count is not byte for byte"], ["pg_dump"]),
    ("a missing version row",
     lambda r: make_fixture(r, fixture_launched(**{
         MIGRATION_002: FIX_MIGRATION.replace(FIX_MIGRATION_VERSION % 2, "\n")})),
     ["after design_docs/migrations/002_item_weights.sql, lab.schema_version holds 1; "
      "it must hold 1,2"], []),
    ("a wrong version row",
     lambda r: make_fixture(r, fixture_launched(**{
         MIGRATION_002: FIX_MIGRATION.replace(FIX_MIGRATION_VERSION % 2,
                                              FIX_MIGRATION_VERSION % 3)})),
     ["lab.schema_version holds 1,3; it must hold 1,2"], []),
    ("a gap in the numbering",
     lambda r: make_fixture(r, fixture_launched(**{
         MIGRATION_002: None,
         "design_docs/migrations/003_item_weights.sql": FIX_MIGRATION})),
     ["numbered from 002 without a gap; found 003 (missing: 002)"], []),
    ("a file that is not a migration",
     lambda r: make_fixture(r, fixture_launched(**{
         "design_docs/migrations/3_more.sql": "SELECT 1;\n"})),
     ["unexpected file 3_more.sql"], []),
    # The launched grants gave UPDATE on lab.kind, the current ones do not, and
    # no migration takes it back.
    ("a stale privilege",
     lambda r: make_fixture(r, fixture_launched(), launch_grants=FIX_GRANTS_V1
                            + "GRANT UPDATE ON lab.kind TO pg_monitor;\n"),
     ["privileges on TABLE lab.kind: only in upgraded", "UPDATE"], []),
    ("a seeded row the migration does not add",
     lambda r: make_fixture(r, fixture_launched(**{
         MIGRATION_002: FIX_MIGRATION.replace(
             "\nINSERT INTO lab.kind (code, label) VALUES ('c', 'Gamma');\n", "\n")})),
     ["lab.kind holds other rows", "Gamma"], []),
    ("a migration that fails",
     lambda r: make_fixture(r, fixture_launched(**{
         MIGRATION_002: FIX_MIGRATION.replace("ADD COLUMN weight numeric",
                                              "ADD COLUMN weight numerik")})),
     ["applying design_docs/migrations/002_item_weights.sql to the upgraded database failed",
      "numerik"], []),
    ("a client constant not raised",
     lambda r: make_fixture(r, fixture_launched(**{"clients/b.txt": "  version_expected: 1\n"})),
     ["fixture constant B in clients/b.txt is 1; with the migrations up to 002 it must be 2"],
     []),
    ("schema.sql's version not raised",
     lambda r: make_fixture(r, fixture_launched(**{
         "design_docs/schema.sql": FIX_SCHEMA_V2.replace("(2, 'Fresh", "(1, 'Fresh")})),
     ["seeds schema version 1; with the migrations up to 002 it must be 2"], []),
    ("the launched schema edited",
     lambda r: make_fixture(r, fixture_launched(), launch_edit=_edit_launch_schema(False)),
     ["schema.sql does not have the SHA-256 launch.json records"], []),
    ("the launched schema edited, its hash too",
     lambda r: make_fixture(r, fixture_launched(), launch_edit=_edit_launch_schema(True)),
     ["launch/schema.sql differs from design_docs/schema.sql at commit"], []),
    ("a launch commit not in the clone",
     lambda r: make_fixture(r, fixture_launched(), launch_edit=_edit_launch_commit),
     ["cannot be read from this clone"], []),
]


# The date each case is run on; every other case the day before FREEZE_DUE, so
# that the self-test means the same whenever it is run.
CASE_DATES = {
    "pre-launch, on the day the freeze is due": FREEZE_DUE,
    "pre-launch, long after the freeze was due": FREEZE_DUE + datetime.timedelta(days=400),
    "launched, long after the freeze was due": FREEZE_DUE + datetime.timedelta(days=400),
}


def self_test(pg, options):
    failures = []

    # The parser finds every function and view of the real schema.sql.
    schema_text = read_bytes(os.path.join(REPO, "design_docs", "schema.sql")).decode("utf-8")
    events = definitions(schema_text)
    for family, pattern in (("function", r"^CREATE (?:OR REPLACE )?FUNCTION "),
                            ("view", r"^CREATE (?:OR REPLACE )?VIEW ")):
        lines = len(re.findall(pattern, schema_text, re.M))
        parsed = len([e for e in events if e[0] == "define" and e[1] == family])
        state = "ok" if lines == parsed and lines > 0 else "FAIL"
        print("  %-4s schema.sql: %d %s definitions parsed, %d lines begin one"
              % (state, parsed, family, lines))
        if state != "ok":
            failures.append("the parser found %d %s definitions in schema.sql, %d lines begin "
                            "one" % (parsed, family, lines))

    # The real schema.sql and grants.sql, launched as they are now, give what a
    # fresh install gives: the comparison finds no difference where there is
    # none in the real files. After launch the check itself compares them.
    real = Layout(REPO)
    count = len(SELF_TEST_CASES) + 2
    if os.path.isdir(real.launch):
        print("  --   the real schema launched as it is now: after launch the check itself "
              "compares the real files")
    else:
        count += 1
        root = tempfile.mkdtemp(prefix="check_migrations_fixture.")
        try:
            layout = make_fixture(root, {}, launch_schema=read_bytes(real.schema),
                                  launch_grants=read_bytes(real.grants))
            result = check(layout, pg, options)
        finally:
            shutil.rmtree(root, ignore_errors=True)
        wrong = result.problems + ([] if result.compared else ["the databases were not compared"])
        print("  %-4s the real schema.sql and grants.sql, launched as they are now"
              % ("ok" if not wrong else "FAIL"))
        for line in wrong:
            print(indent(line, "       "))
        failures.extend("the real schema launched now: %s" % line for line in wrong)

    global today
    real_today = today
    for name, build, must, must_not in SELF_TEST_CASES:
        root = tempfile.mkdtemp(prefix="check_migrations_fixture.")
        day = CASE_DATES.get(name, FREEZE_DUE - datetime.timedelta(days=1))
        today = lambda day=day: day  # noqa: E731
        try:
            layout = build(root)
            result = check(layout, pg, options)
        finally:
            today = real_today
            shutil.rmtree(root, ignore_errors=True)
        said = "\n".join(result.problems)
        wrong = []
        if not must and result.problems:
            wrong.append("it should pass, and failed:\n" + indent(said))
        if must and not result.problems:
            wrong.append("it should fail, and passed")
        for phrase in must:
            if result.problems and phrase not in said:
                wrong.append("the problems do not say %r:\n%s" % (phrase, indent(said)))
        for phrase in must_not:
            if phrase in said:
                wrong.append("the problems say %r:\n%s" % (phrase, indent(said)))
        if name == "no client checkout" and not any("not compared" in n for n in result.notes):
            wrong.append("it does not say that the clients are not compared")
        if name == "a client checkout that agrees" \
                and not any("fixture client is 1" in n for n in result.notes):
            wrong.append("it does not print the client's constant")
        if name == "a migration reproduces the fresh install":
            if not result.compared:
                wrong.append("the two databases were not compared")
            elif result.raw_dumps_equal:
                wrong.append("the dumps were equal before the grants were sorted, so the "
                             "fixture does not test that the order of grants is ignored")
        print("  %-4s %s" % ("ok" if not wrong else "FAIL", name))
        if options.verbose and said and not wrong:
            print(indent(said, "       "))
        for line in wrong:
            print(indent(line, "       "))
        failures.extend("%s: %s" % (name, line) for line in wrong)
    if failures:
        print("%s --self-test: FAILED (%d)" % (PROG, len(failures)))
        return 1
    print("%s --self-test: OK (%d cases)" % (PROG, count))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog=PROG, allow_abbrev=False,
                                     description="Check that the migrations reproduce a "
                                                 "fresh install of design_docs/schema.sql.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--self-test", action="store_true",
                      help="prove the checker on fixtures (needs the database server)")
    mode.add_argument("--freeze-launch", action="store_true",
                      help="the launch step: copy schema.sql and grants.sql as committed at "
                           "HEAD to design_docs/migrations/launch/")
    parser.add_argument("--no-history-check", dest="history", action="store_false",
                        help="do not compare launch/ with the commit launch.json names")
    parser.add_argument("--client-dir", metavar="DIR",
                        help="a CarasLabDB-client checkout whose schema-version constants are "
                             "compared (default: CarasLabDB-client beside the repository, when "
                             "there is one)")
    parser.add_argument("--pg-exec", metavar="CMD",
                        help="command put in front of psql and pg_dump, e.g. "
                             "'docker exec -i -e PGUSER=postgres <container>'")
    parser.add_argument("--pg-bin", metavar="DIR", help="directory holding psql and pg_dump")
    parser.add_argument("--maintenance-db", default="postgres", metavar="DB",
                        help="database to connect to for CREATE and DROP DATABASE "
                             "(default postgres)")
    parser.add_argument("--db-prefix", default="check_migrations_", metavar="PREFIX",
                        help="start of the names of the databases created "
                             "(default check_migrations_)")
    parser.add_argument("--verbose", action="store_true",
                        help="with --self-test, print what each failing case reports")
    parser.add_argument("--diff-file", metavar="FILE",
                        help="also write the whole diff of the two dumps to FILE")
    options = parser.parse_args(argv)
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,30}", options.db_prefix):
        parser.error("--db-prefix must be at most 31 lower-case letters, digits and _")

    if options.client_dir and not os.path.isdir(options.client_dir):
        parser.error("--client-dir %s is not a folder" % options.client_dir)
    layout = Layout(REPO, client_dir=options.client_dir
                    or os.path.join(os.path.dirname(REPO), "CarasLabDB-client"))
    if options.freeze_launch:
        problems = freeze_launch(layout)
        if problems:
            for problem in problems:
                print("%s: ERROR: %s" % (PROG, problem), file=sys.stderr)
            return 1
        print("%s: wrote %s/ from HEAD; commit it" % (PROG, layout.rel(layout.launch)))
        return 0

    pg = drift.Pg(options.pg_exec, options.pg_bin)
    try:
        if options.self_test:
            return self_test(pg, options)
        result = check(layout, pg, options)
    except drift.Fail as exc:
        print("%s: ERROR: %s" % (PROG, exc), file=sys.stderr)
        return 2
    return report(result, layout, len(list_migrations(layout, Result())))


if __name__ == "__main__":
    sys.exit(main())

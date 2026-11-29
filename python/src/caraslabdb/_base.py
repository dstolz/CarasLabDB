"""Connection, session and the SQL plumbing every method of the client uses."""

from __future__ import annotations

import contextlib
import decimal
import json
import os
import re
from typing import Any, Iterator, Mapping, Sequence

import psycopg
from psycopg.rows import dict_row
from psycopg.types.string import TextLoader

from . import _values as V
from ._errors import CarasLabDBError, warn
from ._rows import Rows

_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]*$")

# A connection between statements in a transaction (or a failed one), or
# with a statement still running. (UNKNOWN is a broken connection, which
# psycopg reports itself.)
_NOT_IDLE = (psycopg.pq.TransactionStatus.INTRANS, psycopg.pq.TransactionStatus.INERROR,
             psycopg.pq.TransactionStatus.ACTIVE)


class _JsonLoader(psycopg.adapt.Loader):
    """A json / jsonb value with its numbers' digits: a fraction is a Decimal."""

    def load(self, data: Any) -> Any:
        if isinstance(data, memoryview):
            data = bytes(data)
        return json.loads(data.decode("utf-8"), parse_float=decimal.Decimal)


class Base:
    """Connection lifecycle and private helpers. See client.CarasLabDB."""

    #: The lab.schema_version this client is written for.
    SCHEMA_VERSION_EXPECTED = 1

    # Whether this object has a transaction of its own open (_transaction).
    _in_transaction = False

    def __init__(self, *, user: str | None = None, password: str | None = None,
                 host: str | None = None, port: int | None = None,
                 dbname: str | None = None, schema: str = "lab",
                 person_id: str | None = None, person_email: str | None = None,
                 person_name: str | None = None, use_active_views: bool = True,
                 allow_schema_mismatch: bool = False, time_zone: str | None = None,
                 connect_timeout: int | None = None,
                 statement_timeout: float | None = None,
                 lock_timeout: float | None = None, connection: Any = None):
        # The schema name is the one identifier that comes from a caller and
        # is put into every statement, so it is held to a plain lower-case
        # identifier before it is ever used.
        if not isinstance(schema, str) or not _SCHEMA_RE.fullmatch(schema):
            raise CarasLabDBError(
                "invalidSchema",
                "schema must be a plain lower-case identifier (a-z, 0-9 and _, "
                "not starting with a digit).")
        self.schema = schema
        self.use_active_views = V.flag_or(use_active_views, True)
        self.schema_version: int | None = None
        self.current_person_id: str | None = None

        if connection is not None:
            if not getattr(connection, "autocommit", False):
                # Without autocommit psycopg opens a transaction at the first
                # statement and leaves the commit to whoever owns the
                # connection: every write of this client would then wait for
                # a commit nobody knows is owed, and be lost at disconnect.
                raise CarasLabDBError(
                    "connectionNotAutocommit",
                    "The connection given must be in autocommit mode "
                    "(connection.autocommit = True). This client opens and commits "
                    "its own transactions.")
            self.connection = connection
            self._owns_connection = False
        else:
            args: dict[str, Any] = {}
            for key, value in (("user", user), ("password", password), ("host", host),
                               ("port", port), ("connect_timeout", connect_timeout)):
                if value is not None:
                    args[key] = value
            # libpq would fall back to a database named after the login.
            args["dbname"] = dbname or os.environ.get("PGDATABASE") or "lab"
            self.connection = psycopg.connect(autocommit=True, **args)
            self._owns_connection = True

        try:
            self._init_session(time_zone, allow_schema_mismatch)
            self._set_timeouts(statement_timeout, lock_timeout)
            self.current_person_id = self._resolve_person(person_id, person_email, person_name)
        except BaseException:
            # A refused construction (schema version, unknown person) must
            # not leave behind a connection this object opened.
            if self._owns_connection:
                with contextlib.suppress(Exception):
                    self.connection.close()
            raise
        self._warn_no_person()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def is_open(self) -> bool:
        """True if the underlying connection is open."""
        return self.connection is not None and not self.connection.closed

    def disconnect(self) -> None:
        """Close the database connection (one given at construction is closed too)."""
        if self.is_open():
            self.connection.close()

    close = disconnect

    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> None:
        if self._owns_connection:
            self.disconnect()

    def __del__(self) -> None:
        # Closes the connection only if this object opened it.
        if getattr(self, "_owns_connection", False):
            with contextlib.suppress(Exception):
                self.disconnect()

    def set_person(self, *, person_id: str | None = None, person_email: str | None = None,
                   person_name: str | None = None) -> None:
        """Change the current person after construction.

        set_person() with no argument goes back to the person the database
        login is mapped to (lab.fn_current_person()), and warns
        "noCurrentPerson" when it is mapped to no one.
        """
        self.current_person_id = self._resolve_person(person_id, person_email, person_name)
        self._warn_no_person()

    # ------------------------------------------------------------------
    # Raw passthrough
    # ------------------------------------------------------------------
    def run_query(self, sql: str, params: Sequence | Mapping | None = None) -> Rows:
        """Execute one row-returning statement and return its rows.

        params are bound by the driver (%s placeholders for a sequence,
        %(name)s for a mapping); never format a value into the text.
        """
        return self._fetch(sql, params)

    def run_command(self, sql: str, params: Sequence | Mapping | None = None) -> None:
        """Execute one statement that returns no rows."""
        self._exec(sql, params)

    def run_read_only_query(self, sql: str, params: Sequence | Mapping | None = None) -> Rows:
        """Execute one row-returning statement inside a READ ONLY transaction.

        Any write in the statement is refused by the database, the statement
        may run for at most 60 seconds, and the transaction is always rolled
        back. This is the path for SQL typed by a person. It stops writes on
        this connection's transaction; it does not stop a statement that
        opens a connection of its own (dblink), so the durable boundary is a
        login that holds SELECT only.
        """
        if self.connection.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            # The rollback below would discard the caller's uncommitted work.
            raise CarasLabDBError(
                "transactionInProgress",
                "Another transaction is in progress on this connection. "
                "Commit or roll it back first.")
        with self.connection.transaction(force_rollback=True), self._cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '60s'")
            # prepare=True sends the text as one prepared statement, which
            # the server refuses when it holds several commands: a payload
            # cannot end this transaction with a COMMIT and write after it.
            cursor.execute(sql, params, prepare=True)
            rows = self._rows(cursor)
            # Both settings last only as long as the transaction they were
            # made in; if the statement ended it, this says so.
            cursor.execute("SELECT current_setting('transaction_read_only') AS read_only")
            read_only = cursor.fetchone()["read_only"] == "on"
        if not read_only:
            raise CarasLabDBError(
                "notReadOnly",
                "The statement did not run inside the read-only transaction, so its "
                "result is withheld. Anything it changed has been rolled back.")
        return rows

    # ------------------------------------------------------------------
    # Private: statements
    # ------------------------------------------------------------------
    def _t(self, name: str) -> str:
        """Schema-qualified identifier: _t("event") -> "lab.event"."""
        return self.schema + "." + name

    def _cursor(self):
        cursor = self.connection.cursor(row_factory=dict_row)
        # On this cursor only, so a connection given by the caller keeps its
        # own adaptation: a uuid is read as its text (the ids this client
        # returns and takes are strings), and a jsonb number with a fraction
        # as a Decimal with its digits.
        cursor.adapters.register_loader("uuid", TextLoader)
        cursor.adapters.register_loader("json", _JsonLoader)
        cursor.adapters.register_loader("jsonb", _JsonLoader)
        return cursor

    @staticmethod
    def _rows(cursor) -> Rows:
        columns = [d.name for d in (cursor.description or ())]
        repeated = sorted({name for name in columns if columns.count(name) > 1})
        if repeated:
            # A row is a dict: the second column of a name would replace the
            # first, and the result would be short a column without a word.
            raise CarasLabDBError(
                "duplicateColumns",
                "The statement returns more than one column named "
                + ", ".join(repeated) + "; give each a name of its own (AS ...).")
        return Rows(cursor.fetchall() if cursor.description else (), columns)

    def _fetch(self, sql: str, params: Any = None) -> Rows:
        """One statement that returns rows (a read, or a write with RETURNING)."""
        with self._cursor() as cursor:
            cursor.execute(sql, params)
            return self._rows(cursor)

    def _exec(self, sql: str, params: Any = None) -> int:
        """One statement that returns nothing; the number of rows it affected."""
        with self._cursor() as cursor:
            cursor.execute(sql, params)
            return cursor.rowcount

    @contextlib.contextmanager
    def _transaction(self) -> Iterator[None]:
        """Everything inside is one transaction: committed on success, rolled back on error.

        Every write of more than one statement goes through here, so none of
        them can commit half its rows. Nested use is a savepoint of this
        object's outer transaction. A transaction this object did not open
        (the owner of a connection handed over has one open) is refused:
        psycopg would make this a savepoint of it, and the rows this client
        reports written would then be committed with the owner's work, or
        rolled back with it, at the owner's word.
        """
        if self._in_transaction:
            with self.connection.transaction():
                yield
            return
        if self.connection.info.transaction_status in _NOT_IDLE:
            raise CarasLabDBError(
                "transactionInProgress",
                "Another transaction is in progress on this connection. "
                "Commit or roll it back first.")
        self._in_transaction = True
        try:
            with self.connection.transaction():
                yield
        finally:
            self._in_transaction = False

    @staticmethod
    def _columns(values: Mapping[str, Any]) -> tuple[list[str], list[str], list]:
        """Column names, placeholders and bound parameters of a column -> value mapping."""
        names, placeholders, params = [], [], []
        for name, value in values.items():
            V.check_identifier(name, "A column")
            placeholder, bound = V.bind(value, name)
            names.append(name)
            placeholders.append(placeholder)
            params.extend(bound)
        return names, placeholders, params

    def _insert(self, table: str, values: Mapping[str, Any], *, returning: str | None = None,
                suffix: str = "") -> Any:
        """INSERT one row from a column -> value mapping.

        With returning=, the value of that column in the new row (None when
        the statement inserted nothing, e.g. ON CONFLICT DO NOTHING).
        """
        names, placeholders, params = self._columns(values)
        if names:
            sql = (f"INSERT INTO {self._t(table)} ({', '.join(names)}) "
                   f"VALUES ({', '.join(placeholders)}){suffix}")
        else:
            sql = f"INSERT INTO {self._t(table)} DEFAULT VALUES{suffix}"
        if returning is None:
            self._exec(sql, params)
            return None
        rows = self._fetch(sql + f" RETURNING {returning}", params)
        return rows[0][returning] if rows else None

    def _insert_returning(self, table: str, values: Mapping[str, Any], returning: str) -> Any:
        out = self._insert(table, values, returning=returning)
        if out is None:
            raise CarasLabDBError("insertFailed", f"Insert into {self._t(table)} returned no rows.")
        return out

    def _update(self, table: str, values: Mapping[str, Any], key_column: str,
                key_value: Any) -> int | None:
        """UPDATE the row whose KEY_COLUMN is KEY_VALUE; the number of rows changed.

        None, with a warning, when VALUES is empty and nothing was sent:
        reporting success for a call that changed nothing is how a caller
        ends up believing an edit was saved when it was not.
        """
        if not values:
            warn("nothingToUpdate",
                 f"No columns were supplied; {self._t(table)} was not changed.")
            return None
        names, placeholders, params = self._columns(values)
        assignments = ", ".join(f"{n} = {p}" for n, p in zip(names, placeholders))
        key_placeholder, key_params = V.bind(key_value, key_column)
        rows = self._fetch(
            f"UPDATE {self._t(table)} SET {assignments} WHERE {key_column} = {key_placeholder} "
            f"RETURNING {key_column}", params + key_params)
        return len(rows)

    def _where(self, filters: Mapping[str, Any],
               extra: Sequence[tuple[str, list]] = ()) -> tuple[str, list]:
        """A WHERE clause of ANDed equality tests, plus internally built clauses."""
        clauses, params = [], []
        for clause, bound in extra:
            clauses.append(clause)
            params.extend(bound)
        for name, value in filters.items():
            if not V.is_provided(value):
                continue
            placeholder, bound = V.bind(value, name)
            clauses.append(f"{name} = {placeholder}")
            params.extend(bound)
        if not clauses:
            return "", params
        return " WHERE " + " AND ".join(clauses), params

    def _select_from(self, table: str, filters: Mapping[str, Any] | None = None, *,
                     order_by: str, limit: int | None = None,
                     where: Sequence[tuple[str, list]] = ()) -> Rows:
        """SELECT * FROM table with equality filters, ORDER BY and LIMIT.

        order_by and where are built by this package, never from a caller's
        text. Every getter passes an order_by whose columns together are
        unique, so the order is total and a limit returns the same rows on
        every call.
        """
        clause, params = self._where(filters or {}, where)
        sql = f"SELECT * FROM {self._t(table)}{clause} ORDER BY {order_by}"
        limit = V.as_integer(limit, "limit", minimum=0)
        if limit:
            sql += f" LIMIT {limit}"
        return self._fetch(sql, params)

    def _rows_as_text(self, table: str, where: str, params: Sequence,
                      id_column: str) -> list[dict[str, V.Text | None]]:
        """Rows as dicts of exact text values (None = NULL), ordered by ID_COLUMN.

        Each column comes back as the text PostgreSQL itself prints for it
        (jsonb_each_text(to_jsonb(row))): numeric with its stored digits and
        scale, timestamptz as ISO 8601 with an explicit offset, jsonb as its
        JSON text, '' distinct from NULL. Bound again as parameters those
        strings are cast into the same column types, so a value carried
        forward by a correction is stored exactly as it was. WHERE refers to
        the row as alias r.
        """
        found = self._fetch(
            f"SELECT r.{id_column}::text AS row_id, j.key, j.value "
            f"FROM {self._t(table)} r CROSS JOIN LATERAL jsonb_each_text(to_jsonb(r)) j "
            f"WHERE {where} ORDER BY r.{id_column}, j.key", params)
        rows: dict[str, dict] = {}
        for item in found:
            value = item["value"]
            rows.setdefault(item["row_id"], {})[item["key"]] = (
                None if value is None else V.Text(value))
        return list(rows.values())

    # ------------------------------------------------------------------
    # Private: session and person
    # ------------------------------------------------------------------
    def _init_session(self, time_zone: str | None, allow_mismatch: bool) -> None:
        """Set the session time zone when asked, and read the schema version."""
        if time_zone is not None:
            self._exec("SELECT set_config('TimeZone', %s, false)", [time_zone])

        # The first pre-launch schema had no schema_version table. Probe for
        # it rather than letting the SELECT fail.
        present = self._fetch("SELECT to_regclass(%s) IS NOT NULL AS present",
                              [self._t("schema_version")])[0]["present"]
        self.schema_version = None
        if present:
            self.schema_version = self._fetch(
                f"SELECT max(version) AS v FROM {self._t('schema_version')}")[0]["v"]
        if self.schema_version != self.SCHEMA_VERSION_EXPECTED:
            found = ("unknown (no schema_version table: a pre-launch prototype)"
                     if self.schema_version is None else str(self.schema_version))
            message = (f"Database schema version is {found}; this client is written for "
                       f"version {self.SCHEMA_VERSION_EXPECTED}. Upgrade the database with "
                       "the scripts in design_docs/migrations/, or use a matching client.")
            if allow_mismatch:
                warn("schemaVersionMismatch", message)
            else:
                # The table and column names of the expected version are
                # hard-coded throughout this client, so against any other
                # version a write can fail half-way or land in the wrong
                # column. Refusing is the safe default.
                raise CarasLabDBError(
                    "schemaVersionMismatch",
                    message + " (Pass allow_schema_mismatch=True to connect anyway.)")

    def _set_timeouts(self, statement_seconds: float | None, lock_seconds: float | None) -> None:
        """statement_timeout / lock_timeout of the session, given in seconds (0 = no limit)."""
        for setting, seconds in (("statement_timeout", statement_seconds),
                                 ("lock_timeout", lock_seconds)):
            if seconds is None:
                continue
            if not isinstance(seconds, (int, float)) or seconds < 0:
                raise V.invalid(f"{setting} must be a number of seconds, zero or more.")
            self._exec("SELECT set_config(%s, %s, false)",
                       [setting, str(int(round(1000 * seconds)))])

    def _resolve_person(self, person_id: Any, email: Any, name: Any) -> str | None:
        """A person_id from an id, an email or a full name; else the login's person."""
        person_id = V.as_text(person_id, "person_id")
        email = V.as_text(email, "person_email")
        name = V.as_text(name, "person_name")
        person = self._t("person")
        if person_id is not None:
            # Checked now: an id that names no one would otherwise surface
            # only as a foreign-key error on the first insert.
            found = self._fetch(f"SELECT person_id FROM {person} WHERE person_id = %s",
                                [V.check_uuid(person_id, "person_id")])
            if not found:
                raise CarasLabDBError("personNotFound", f"No person with id {person_id}.")
            return found[0]["person_id"]
        if email is not None:
            # Case-insensitive, like the unique index on lower(email).
            found = self._fetch(
                f"SELECT person_id FROM {person} WHERE lower(email) = lower(%s) "
                "ORDER BY person_id LIMIT 2", [email])
        elif name is not None:
            found = self._fetch(
                f"SELECT person_id FROM {person} WHERE full_name = %s "
                "ORDER BY person_id LIMIT 2", [name])
        else:
            return self._login_person()
        if not found:
            raise CarasLabDBError("personNotFound", "No person matches the supplied identity.")
        if len(found) > 1:
            raise CarasLabDBError(
                "personAmbiguous",
                "More than one person matches the supplied identity. "
                "Use person_email= or person_id=, which are unique.")
        return found[0]["person_id"]

    def _login_person(self) -> str | None:
        """The person the connected database login is mapped to (lab.person.db_login)."""
        if self.schema_version is None or self.schema_version < 1:
            return None
        found = self._fetch(f"SELECT {self._t('fn_current_person')}()::text AS person_id")
        return found[0]["person_id"] if found and found[0]["person_id"] else None

    def _warn_no_person(self) -> None:
        if self.current_person_id is None:
            warn("noCurrentPerson",
                 "No current person: no person_email=, person_id= or person_name= was given "
                 "and this database login is not mapped to a lab person "
                 "(lab.person.db_login). Rows will be written with a NULL recorded_by / "
                 "created_by; the database still records the login. Name a person, call "
                 "set_person, or ask the database administrator to map the login.")

    def _by(self, provided: Any, what: str = "person") -> str | None:
        """A created_by / recorded_by value: the one given, else the current person."""
        provided = V.check_uuid(provided, what)
        return provided if provided is not None else self.current_person_id

    # ------------------------------------------------------------------
    # Private: tag filters (shared by the getters)
    # ------------------------------------------------------------------
    @staticmethod
    def _text_array(tokens: Sequence[str]) -> tuple[str, list]:
        """A text[] parameter; no token is NULL, which the tag functions read as "no constraint"."""
        if not tokens:
            return "NULL::text[]", []
        return "%s::text[]", [list(tokens)]

    def _check_tag_filter(self, kind: str, tokens: Sequence[str]) -> None:
        """Refuse a tag filter that cannot mean what it says.

        lab.fn_tag_match treats an unknown token as "nothing carries it", so
        a typo is silent: not_tags="qc:fial" excludes nothing and returns the
        failed recordings. lab.fn_tag_filter_problems reports a namespace
        that does not exist, one whose tags cannot be put on KIND, and a tag
        that is not registered.
        """
        tokens = V.unique_in_order(tokens)
        if not tokens:
            return
        found = self._fetch(
            f"SELECT token, problem FROM {self._t('fn_tag_filter_problems')}(%s, %s::text[])",
            [kind, tokens])
        if found:
            listed = "\n  ".join(f"{r['token']}: {r['problem']}" for r in found)
            raise CarasLabDBError(
                "tagFilterProblem",
                f"The tag filter cannot match {kind} rows as written:\n  {listed}\n"
                "Correct the tag, or see get_tags / get_tag_namespaces for the vocabulary.")

    def _tag_where(self, kind: str, tags: Any, any_tags: Any,
                   not_tags: Any) -> list[tuple[str, list]]:
        """The lab.fn_tag_match clause for tags= / any_tags= / not_tags= (none: no clause)."""
        pk = V.ENTITY_PK[V.check_kind(kind)]
        groups = [V.tag_tokens(tags), V.tag_tokens(any_tags), V.tag_tokens(not_tags)]
        if not any(groups):
            return []
        self._check_tag_filter(kind, [t for group in groups for t in group])
        placeholders, params = [], [kind]
        for group in groups:
            placeholder, bound = self._text_array(group)
            placeholders.append(placeholder)
            params.extend(bound)
        clause = f"{self._t('fn_tag_match')}(%s, {pk}::text, {', '.join(placeholders)})"
        return [(clause, params)]

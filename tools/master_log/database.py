"""Database access of the master log sync: every statement it sends is here.

Needs psycopg (v3); the connection comes from the ``PG*`` environment. The
connection is in autocommit mode: a write method is one transaction, whole or
not at all, and :meth:`Database.read_state` one read-only snapshot.

Values are bound, never formatted into a statement, and travel as text with
the cast they need, so no number or date passes through a float. Identifiers
are this file's own (:data:`EDITED`).

**Never sent**: a ``*_login`` column, a DELETE, a retraction, a withdrawal, a
removal of a value. An UPDATE names one column and the text it is expected to
hold, and changes nothing when the row no longer holds it.

**Whose a value is.** The database stamps the login on a subject, breeder
pair, litter, protocol and project (``created_login``), an event
(``recorded_login``), a variable's value (``set_login``) and a protocol
assignment (``assigned_login``), and ``lab.row_history`` has the login of every
edit in place. ``created_by``, the person a row names, decides nothing: a
client may name anyone. The sync writes it with ``lab.fn_current_person()``.

**Locks.** One sync at a time: a session-level advisory lock on the
two-integer key :data:`LOCK`, which cannot collide with the schema's
single-bigint keys. A sync also holds the lock of ``lab.colony_entry``, the
switch that says where the colony is entered, shared and from before it reads it
to its end (:meth:`Database.hold_switch`), so the owner's change of the switch
waits for it. A write that replaces a value first takes the lock the
schema's own policy takes for it, then looks at the value again.
"""

from __future__ import annotations

import datetime
import json
from contextlib import contextmanager
from dataclasses import dataclass

ROLE = "lab_log_sync"                # the group role a sync's login is in (grants.sql)
LOCK = (0x4D4C4F47, 1)               # "MLOG"
SPECIES = "meriones_unguiculatus"    # the log is the gerbil colony's

# What an animal's day-only events are filed at: lab.fn_add_litter_pups' rule.
_NOON = "((%s::text)::date + time '12:00') AT TIME ZONE 'America/New_York'"

# Columns edited in place, with the cast of each: table -> (key, {column: cast}).
EDITED = {
    "subject": ("subject_id", {"project_id": "uuid", "sex": "text", "date_of_birth": "date",
                               "notes": "text"}),
    "breeder_pair": ("pair_code", {"dam_subject_id": "text", "sire_subject_id": "text",
                                   "arrived_on": "date", "retired_on": "date", "notes": "text"}),
    "litter": ("litter_id", {"pair_code": "text", "litter_number": "integer", "born_on": "date",
                             "n_pups": "integer", "scheduled_wean_on": "date",
                             "claimed_by": "uuid", "notes": "text"}),
    "protocol": ("code", {"title": "text", "description": "text", "approved_on": "date",
                          "expires_on": "date"}),
}
# What a sync inserts into, and what it edits: checked before anything is written.
INSERTS = ("person", "probe", "virus", "rig", "protocol", "project", "subject",
           "breeder_pair", "litter", "event", "birth_event", "endpoint_event", "variable",
           "variable_value", "protocol_assignment")
# The lists that are one column of names, each a table of its own.
VOCABULARIES = ("virus", "rig")


# Columns whose values are judged by a read before they are sent: by the CHECK
# constraints the database has on that column alone, evaluated by the database.
JUDGED = (("variable_value", "value_text"), ("project", "name"), ("person", "full_name"),
          ("virus", "name"), ("rig", "name"))


class ConnectionLost(Exception):
    """The connection is gone; nothing more may be written on it."""


class Refused(Exception):
    """The database refused a write, in its own words. Nothing of it was stored."""

    def __init__(self, message, sqlstate):
        super().__init__(message)
        self.sqlstate = sqlstate


class Moved(Exception):
    """The value was changed by someone else since it was read. Nothing was written."""


@dataclass(frozen=True)
class By:
    """Who wrote a value as it stands, and when."""
    mine: bool
    who: str
    at: datetime.datetime


@dataclass
class Row:
    """A row edited in place: its values as text, and who inserted it."""
    values: dict
    by: By
    id: str | None = None            # a project's uuid
    is_active: bool = True


@dataclass(frozen=True)
class Event:
    id: str
    day: str                         # the calendar date in America/New_York
    time: str                        # the time of day there
    precision: str | None            # attributes.occurred_precision
    source: str | None               # attributes.import.source_value
    method: str | None
    litter: str | None
    dam: str | None
    sire: str | None
    by: By


@dataclass(frozen=True)
class Value:
    """The latest row of a variable on an entity; ``text`` None when it was unset."""
    id: int
    text: str | None
    by: By


@dataclass(frozen=True)
class Assignment:
    """The latest assignment not withdrawn (code None: all are), and who made it current."""
    id: int | None
    code: str | None
    assigned_on: str | None
    source: str | None
    by: By


@dataclass
class State:
    people: list                     # (person_id, full_name, role)
    probes: dict                     # description -> n_channels as text
    protocols: dict                  # code -> Row
    projects: dict                   # name -> Row
    subjects: dict                   # subject_id -> Row (values: project = its name)
    pairs: dict
    litters: dict
    edits: dict                      # (table, key, column) -> By, the latest edit
    renames: dict                    # (table, former key or name) -> (key or name now, By)
    events: dict                     # (subject_id, type) -> [Event], those in force
    past_events: dict                # event_id -> (subject_id, retracting By or None)
    variables: dict                  # (kind, entity_id, variable) -> Value
    definitions: set
    protocol_of: dict                # subject_id -> Assignment
    refusals: dict                   # (table, column, text) -> the CHECK it would violate
    vocabularies: dict               # "virus" / "rig" -> {name: Row}


# The CHECK constraints on one column alone, as PostgreSQL writes them.
_CHECKS_SQL = """
SELECT c.conname, pg_get_expr(c.conbin, c.conrelid)
FROM pg_catalog.pg_constraint c
JOIN pg_catalog.pg_attribute a ON a.attrelid = c.conrelid AND c.conkey = ARRAY[a.attnum]
WHERE c.contype = 'c' AND c.conrelid = ('lab.' || %s::text)::regclass AND a.attname = %s
ORDER BY c.conname
"""

_MEMBER_SQL = """
WITH RECURSIVE held(oid) AS (
    SELECT r.oid FROM pg_catalog.pg_roles r WHERE r.rolname = session_user
    UNION
    SELECT m.roleid FROM pg_catalog.pg_auth_members m JOIN held ON m.member = held.oid)
SELECT EXISTS (SELECT 1 FROM held JOIN pg_catalog.pg_roles r USING (oid) WHERE r.rolname = %s)
"""

_LOGINS_SQL = """
WITH RECURSIVE inside(oid) AS (
    SELECT r.oid FROM pg_catalog.pg_roles r WHERE r.rolname = %s
    UNION
    SELECT m.member FROM pg_catalog.pg_auth_members m JOIN inside ON m.roleid = inside.oid)
SELECT r.rolname FROM inside JOIN pg_catalog.pg_roles r USING (oid)
WHERE r.rolcanlogin ORDER BY r.rolname
"""

# Every column a kept UPDATE changed, latest first per row and column. The key
# is the row's after the change, so that an edit is found under its key now.
_EDITS_SQL = """
SELECT DISTINCT ON (h.table_name, k.key, c.name)
       h.table_name, k.key, c.name, h.changed_by, h.changed_at
FROM lab.row_history h
JOIN (VALUES ('subject', 'subject_id'), ('breeder_pair', 'pair_code'), ('litter', 'litter_id'),
             ('protocol', 'code'), ('project', 'project_id')) AS t(name, pk)
     ON t.name = h.table_name
CROSS JOIN LATERAL (SELECT h.new_row ->> t.pk AS key) k
CROSS JOIN LATERAL jsonb_object_keys(h.new_row) AS c(name)
WHERE h.operation = 'UPDATE' AND h.old_row -> c.name IS DISTINCT FROM h.new_row -> c.name
ORDER BY h.table_name, k.key, c.name, h.history_id DESC
"""

_RENAMES_SQL = """
SELECT DISTINCT ON (h.table_name, o.name)
       h.table_name, o.name, h.new_row ->> t.column_name, h.changed_by, h.changed_at
FROM lab.row_history h
JOIN (VALUES ('subject', 'subject_id'), ('breeder_pair', 'pair_code'), ('litter', 'litter_id'),
             ('protocol', 'code'), ('project', 'name'), ('virus', 'name'),
             ('rig', 'name')) AS t(name, column_name)
     ON t.name = h.table_name
CROSS JOIN LATERAL (SELECT h.old_row ->> t.column_name AS name) o
WHERE h.operation = 'UPDATE' AND o.name IS DISTINCT FROM h.new_row ->> t.column_name
ORDER BY h.table_name, o.name, h.history_id DESC
"""

# Who inserted a row edited in place: the login the database stamped on it.
_CREATED = """coalesce(x.created_login = %(me)s, false),
       coalesce(x.created_login, 'an unknown login'), x.created_at"""

_EVENTS_SQL = """
SELECT e.subject_id, e.event_type, e.event_id::text,
       to_char(e.occurred_at AT TIME ZONE 'America/New_York', 'YYYY-MM-DD'),
       to_char(e.occurred_at AT TIME ZONE 'America/New_York', 'HH24:MI:SS.US'),
       e.attributes ->> 'occurred_precision', e.attributes #>> '{import,source_value}',
       n.method, b.litter_id, b.dam_subject_id, b.sire_subject_id,
       e.recorded_login = %(me)s, coalesce(e.recorded_login, 'an unknown login'), e.recorded_at
FROM lab.event_active e
LEFT JOIN lab.birth_event b ON b.event_id = e.event_id
LEFT JOIN lab.endpoint_event n ON n.event_id = e.event_id
WHERE e.event_type IN ('birth', 'endpoint')
ORDER BY e.subject_id, e.event_type, e.recorded_at, e.event_id
"""

_PAST_EVENTS_SQL = """
SELECT e.event_id::text, e.subject_id, r.retracted_login, r.retracted_at
FROM lab.event e
LEFT JOIN LATERAL (
    SELECT x.retracted_login, x.retracted_at FROM lab.retraction x
    WHERE x.event_id = lab.fn_event_current(e.event_id)) r ON true
WHERE e.event_type IN ('birth', 'endpoint') AND e.supersedes IS NULL
"""

_VALUES_SQL = """
SELECT DISTINCT ON (v.entity_kind, x.id, v.variable)
       v.entity_kind, x.id, v.variable, v.value_id, v.value_text,
       v.set_login = %(me)s, coalesce(v.set_login, 'an unknown login'), v.set_at
FROM lab.variable_value v
CROSS JOIN LATERAL (SELECT coalesce(v.subject_id, v.project_id::text) AS id) x
WHERE v.entity_kind IN ('subject', 'project') AND v.variable = ANY (%(names)s)
ORDER BY v.entity_kind, x.id, v.variable, v.value_id DESC
"""

# What made a subject's protocol what it is now: its current assignment, or a
# later one's withdrawal, which made this one current again (or left none).
_PROTOCOL_OF_SQL = """
SELECT s.subject_id, c.assignment_id, c.protocol_code, c.assigned_on::text,
       c.attributes #>> '{import,source_value}',
       CASE WHEN w.withdrawn_at IS NULL THEN c.assigned_login = %(me)s
            ELSE w.withdrawn_login = %(me)s END,
       CASE WHEN w.withdrawn_at IS NULL THEN coalesce(c.assigned_login, 'an unknown login')
            ELSE coalesce(w.withdrawn_login, 'an unknown login') END,
       coalesce(w.withdrawn_at, c.assigned_at)
FROM (SELECT DISTINCT subject_id FROM lab.protocol_assignment) s
LEFT JOIN lab.protocol_assignment_current c ON c.subject_id = s.subject_id
LEFT JOIN LATERAL (
    SELECT x.withdrawn_login, x.withdrawn_at
    FROM lab.protocol_assignment_withdrawal x
    JOIN lab.protocol_assignment a ON a.assignment_id = x.assignment_id
    WHERE a.subject_id = s.subject_id AND a.assignment_id > coalesce(c.assignment_id, 0)
    ORDER BY x.withdrawal_id DESC LIMIT 1) w ON true
"""


class Database:
    def __init__(self, application_name):
        self.application_name = application_name
        self.conn = None

    # -- the connection -----------------------------------------------------
    def connect(self):
        import psycopg
        self.conn = psycopg.connect(autocommit=True, application_name=self.application_name)
        self.conn.execute("SET timezone = 'UTC'")
        self.conn.execute("SET lock_timeout = '60s'")

    def close(self):
        if self.conn is not None:
            self.conn.close()

    def _rows(self, sql, params=None):
        return self.conn.execute(sql, params).fetchall()

    def login(self):
        return self._rows("SELECT session_user::text")[0][0]

    def is_member(self):
        """Whether the login is in ROLE (a superuser is not, unless it was put in it)."""
        return self._rows(_MEMBER_SQL, (ROLE,))[0][0]

    def sync_logins(self):
        return [r[0] for r in self._rows(_LOGINS_SQL, (ROLE,))]

    def me(self):
        """The person mapped to the login, or None."""
        return self._rows("SELECT lab.fn_current_person()::text")[0][0]

    def missing_privileges(self):
        """The privileges a sync needs and the login lacks, as text."""
        lacking = [r[0] for r in self._rows("""
            SELECT 'INSERT on lab.' || t.name FROM unnest(%s::text[]) AS t(name)
            WHERE NOT has_any_column_privilege('lab.' || t.name, 'INSERT') ORDER BY 1""",
                                            (list(INSERTS),))]
        for table, (_key, columns) in EDITED.items():
            lacking += [r[0] for r in self._rows("""
                SELECT 'UPDATE (' || c.name || ') on lab.' || %s::text
                FROM unnest(%s::text[]) AS c(name)
                WHERE NOT has_column_privilege('lab.' || %s::text, c.name, 'UPDATE')
                ORDER BY 1""", (table, list(columns), table))]
        return lacking

    def lock(self):
        """Take the one lock of a sync; False when another process holds it."""
        return self._rows("SELECT pg_try_advisory_lock(%s, %s)", LOCK)[0][0]

    # -- where the colony is entered -----------------------------------------
    def entered_in(self):
        """'master_log' or 'database', as lab.colony_entry says."""
        return self._rows("SELECT entered_in FROM lab.colony_entry")[0][0]

    def hold_switch(self):
        """entered_in(), and it stays so while this connection is open: the lock of
        lab.fn_require_colony_entry, which a change of the switch takes exclusively."""
        self._rows("SELECT pg_advisory_lock_shared(hashtextextended('lab.colony_entry', 0))")
        return self.entered_in()

    # -- reading ------------------------------------------------------------
    def read_state(self, me, variables, texts):
        """The State, in one read-only snapshot. ME is the sync's login; TEXTS the values
        that may be sent, {(table, column) of JUDGED: [text]}."""
        import psycopg
        p = {"me": me, "names": list(variables)}
        conn = self.conn
        conn.read_only, conn.isolation_level = True, psycopg.IsolationLevel.REPEATABLE_READ
        try:
            with conn.transaction():
                return self._state(p, self._refusals(texts))
        finally:
            if not conn.closed:
                conn.read_only, conn.isolation_level = None, None

    def _refusals(self, texts):
        """{(table, column, text): constraint} of the TEXTS a CHECK of the database refuses.
        The constraint's own expression, as the catalog has it, is evaluated by PostgreSQL."""
        out = {}
        for table, column in JUDGED:
            # A NUL cannot be sent at all: left to the write, whose refusal is reported.
            given = [t for t in dict.fromkeys(texts.get((table, column), ())) if "\0" not in t]
            for name, expression in self._rows(_CHECKS_SQL, (table, column)):
                for (text,) in self._rows(
                        "SELECT %s FROM unnest(%%s::text[]) AS v(%s) WHERE (%s) IS FALSE"
                        % (column, column, expression.replace("%", "%%")), (given,)):
                    out.setdefault((table, column, text), name)
        return out

    def _state(self, p, refusals):
        me = p["me"]
        edits = {(t, k, c): By(who == me, who, at)
                 for t, k, c, who, at in self._rows(_EDITS_SQL)}
        renames = {(t, old): (new, By(who == me, who, at))
                   for t, old, new, who, at in self._rows(_RENAMES_SQL)}

        def created(table, key, columns):
            sql = ("SELECT x.%s::text, %s, %s FROM lab.%s x ORDER BY 1"
                   % (key, ", ".join("x.%s::text" % c for c in columns), _CREATED, table))
            return {r[0]: Row(dict(zip(columns, r[1:-3])), By(*r[-3:]))
                    for r in self._rows(sql, p)}

        rows = {table: created(table, key, list(columns))
                for table, (key, columns) in EDITED.items() if table != "subject"}
        projects = {}
        for name, uid, active, mine, who, at in self._rows(
                "SELECT x.name, x.project_id::text, x.is_active, " + _CREATED
                + " FROM lab.project x", p):
            projects[name] = Row({}, By(mine, who, at), uid, active)
        vocabularies = {}
        for table in VOCABULARIES:
            vocabularies[table] = {
                name: Row({}, By(mine, who, at), None, active)
                for name, active, mine, who, at in self._rows(
                    "SELECT x.name, x.is_active, " + _CREATED + " FROM lab.%s x" % table, p)}
        subjects = {}
        for sid, project, sex, born, notes, mine, who, at in self._rows("""
                SELECT s.subject_id, j.name, s.sex::text, s.date_of_birth::text, s.notes,
                       s.created_login = %(me)s, coalesce(s.created_login, 'an unknown login'),
                       s.created_at
                FROM lab.subject s JOIN lab.project j ON j.project_id = s.project_id""", p):
            subjects[sid] = Row({"project_id": project, "sex": sex, "date_of_birth": born,
                                 "notes": notes}, By(bool(mine), who, at))
        events = {}
        for (sid, kind, uid, day, time, precision, source, method, litter, dam, sire, mine, who,
             at) in self._rows(_EVENTS_SQL, p):
            events.setdefault((sid, kind), []).append(Event(
                uid, day, time, precision, source, method, litter, dam, sire,
                By(bool(mine), who, at)))
        return State(
            people=self._rows("SELECT person_id::text, full_name, role FROM lab.person "
                              "WHERE db_login IS DISTINCT FROM %(me)s ORDER BY 2, 1", p),
            probes=dict(self._rows("SELECT description, n_channels::text FROM lab.probe "
                                   "WHERE description IS NOT NULL")),
            protocols=rows["protocol"], projects=projects, subjects=subjects,
            pairs=rows["breeder_pair"], litters=rows["litter"], edits=edits, renames=renames,
            events=events,
            past_events={uid: (sid, By(who == me, who or "an unknown login", at) if at else None)
                         for uid, sid, who, at in self._rows(_PAST_EVENTS_SQL)},
            variables={(k, i, v): Value(vid, text, By(bool(mine), who, at))
                       for k, i, v, vid, text, mine, who, at in self._rows(_VALUES_SQL, p)},
            refusals=refusals, vocabularies=vocabularies,
            definitions={r[0] for r in self._rows("SELECT name FROM lab.variable")},
            protocol_of={sid: Assignment(aid, code, on, source, By(bool(mine), who, at))
                         for sid, aid, code, on, source, mine, who, at
                         in self._rows(_PROTOCOL_OF_SQL, p)})

    # -- writing: one transaction each ----------------------------------------
    @contextmanager
    def _write(self):
        """One transaction. Refused / Moved: nothing of it was stored."""
        import psycopg
        try:
            with self.conn.transaction():
                yield
        except psycopg.Error as exc:
            state = getattr(exc, "sqlstate", None)
            if self.conn.closed or self.conn.broken \
                    or (state is None and isinstance(exc, psycopg.OperationalError)) \
                    or (state or "").startswith("08") or state in ("57P01", "57P02", "57P03"):
                raise ConnectionLost(" ".join(str(exc).split())) from exc
            message = exc.diag.message_primary or str(exc)
            # Not the whole refused row, which a CHECK's DETAIL repeats: the
            # report has the record and the cell.
            if exc.diag.message_detail and not exc.diag.message_detail.startswith("Failing row"):
                message += " (%s)" % exc.diag.message_detail
            raise Refused(" ".join(message.split()), state) from exc

    def _insert(self, sql, params):
        return self.conn.execute(sql, params).fetchone()

    def add_person(self, name, role):
        with self._write():
            return self._insert("INSERT INTO lab.person (full_name, role) VALUES (%s, %s) "
                                "RETURNING person_id::text", (name, role))[0]

    def add_probe(self, description, n_channels):
        with self._write():
            self._insert("INSERT INTO lab.probe (description, n_channels) "
                         "VALUES (%s, (%s::text)::integer) RETURNING probe_id",
                         (description, n_channels))

    def add_name(self, table, name):
        """A name of a vocabulary (VOCABULARIES); created_by is the login's person."""
        assert table in VOCABULARIES
        with self._write():
            self._insert("INSERT INTO lab.%s (name) VALUES (%%s) RETURNING name" % table, (name,))

    def add_protocol(self, code, v):
        with self._write():
            self._insert("""
                INSERT INTO lab.protocol (code, title, description, approved_on, expires_on,
                                          created_by)
                VALUES (%s, %s, %s, (%s::text)::date, (%s::text)::date, lab.fn_current_person())
                RETURNING code""", (code, v["title"], v["description"], v["approved_on"],
                                    v["expires_on"]))

    def add_project(self, name):
        with self._write():
            return self._insert("INSERT INTO lab.project (name, created_by) VALUES (%s, "
                                "lab.fn_current_person()) RETURNING project_id::text", (name,))[0]

    def define_variable(self, name, kind, label, description):
        with self._write():
            self._insert("SELECT lab.fn_define_variable(%s, 'text', NULL, %s, %s, "
                         "ARRAY[%s::text])", (name, label, description, kind))

    def add_breeder(self, subject_id, project_id, sex):
        with self._write():
            self._insert("INSERT INTO lab.subject (subject_id, project_id, species_code, sex) "
                         "VALUES (%s, %s::uuid, %s, %s::text) RETURNING subject_id",
                         (subject_id, project_id, SPECIES, sex))

    def add_pair(self, code, v):
        with self._write():
            self._insert("""
                INSERT INTO lab.breeder_pair (pair_code, dam_subject_id, sire_subject_id,
                                              arrived_on, retired_on, notes, created_by)
                VALUES (%s, %s, %s, (%s::text)::date, (%s::text)::date, %s,
                        lab.fn_current_person())
                RETURNING pair_code""", (code, v["dam_subject_id"], v["sire_subject_id"],
                                         v["arrived_on"], v["retired_on"], v["notes"]))

    def add_litter(self, litter_id, v):
        with self._write():
            self._insert("""
                INSERT INTO lab.litter (litter_id, pair_code, litter_number, born_on, n_pups,
                                        scheduled_wean_on, claimed_by, notes, created_by)
                VALUES (%s, %s, (%s::text)::integer, (%s::text)::date, (%s::text)::integer,
                        (%s::text)::date, %s::uuid, %s, lab.fn_current_person())
                RETURNING litter_id""", (litter_id, v["pair_code"], v["litter_number"],
                                         v["born_on"], v["n_pups"], v["scheduled_wean_on"],
                                         v["claimed_by"], v["notes"]))

    def _event(self, event_id, kind, subject_id, day, attributes):
        self._insert("INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at, "
                     "attributes) VALUES (%s::uuid, %s, %s, " + _NOON + ", %s::jsonb) "
                     "RETURNING event_id",
                     (event_id, kind, subject_id, day, json.dumps(attributes)))

    def _birth(self, event_id, subject_id, day, attributes, dam, sire, litter):
        self._event(event_id, "birth", subject_id, day, attributes)
        self._insert("INSERT INTO lab.birth_event (event_id, dam_subject_id, sire_subject_id, "
                     "litter_id) VALUES (%s::uuid, %s, %s, %s) RETURNING event_id",
                     (event_id, dam, sire, litter))

    def add_animal(self, subject_id, project_id, sex, born_on, notes, birth):
        """The subject and its birth event, as lab.fn_add_litter_pups files a pup."""
        with self._write():
            self._insert("""
                INSERT INTO lab.subject (subject_id, project_id, species_code, sex, source,
                                         date_of_birth, notes)
                VALUES (%s, %s::uuid, %s, %s::text, 'bred_in_house', (%s::text)::date, %s)
                RETURNING subject_id""",
                         (subject_id, project_id, SPECIES, sex, born_on, notes))
            self._birth(subject_id=subject_id, day=born_on, **birth)

    def add_birth(self, subject_id, born_on, birth):
        with self._write():
            self._birth(subject_id=subject_id, day=born_on, **birth)

    def add_endpoint(self, event_id, subject_id, died_on, method, attributes):
        with self._write():
            self._event(event_id, "endpoint", subject_id, died_on, attributes)
            self._insert("INSERT INTO lab.endpoint_event (event_id, method) "
                         "VALUES (%s::uuid, %s) RETURNING event_id", (event_id, method))

    def correct_endpoint(self, event_id, day, detail, attributes):
        """A new version of the event (lab.fn_supersede_event): DAY, or None to keep its time,
        and DETAIL's columns. Never of one corrected or withdrawn since it was read."""
        with self._write():
            self._lock("lab.supersedes", "event", event_id)
            if not self._rows("SELECT 1 FROM lab.event_active WHERE event_id = %s::uuid",
                              (event_id,)):
                raise Moved()
            changes = "jsonb_build_object('attributes', e.attributes || %s::jsonb)"
            params = [json.dumps(attributes)]
            if day is not None:
                changes += " || jsonb_build_object('occurred_at', " + _NOON + ")"
                params.append(day)
            self._insert("SELECT lab.fn_supersede_event(e.event_id, " + changes
                         + ", %s::jsonb) FROM lab.event e WHERE e.event_id = %s::uuid",
                         (*params, json.dumps(detail), event_id))

    def _lock(self, *key):
        """The transaction-level lock the schema takes under KEY (concat_ws(':', ...))."""
        self._rows("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (":".join(key),))

    def set_variable(self, kind, entity_id, name, text, expect_id):
        """Set it, unless its latest row is no longer EXPECT_ID (None: it had none)."""
        with self._write():
            self._lock("lab.variable", kind, entity_id, name)
            latest = self._rows("""
                SELECT max(v.value_id) FROM lab.variable_value v
                WHERE v.entity_kind = %s AND v.variable = %s
                  AND coalesce(v.subject_id, v.project_id::text) = %s""",
                                (kind, name, entity_id))[0][0]
            if latest != expect_id:
                raise Moved()
            self._insert("SELECT lab.fn_set_variable(%s, %s, %s, p_text => %s)",
                         (kind, entity_id, name, text))

    def assign_protocol(self, subject_id, code, attributes, expect_id):
        """Put it on CODE, no date recorded, unless its current assignment is no longer
        EXPECT_ID (None: it had none)."""
        with self._write():
            self._lock("lab.protocol_assignment", subject_id)
            current = self._rows("SELECT assignment_id FROM lab.protocol_assignment_current "
                                 "WHERE subject_id = %s", (subject_id,))
            if (current[0][0] if current else None) != expect_id:
                raise Moved()
            self._insert("SELECT lab.fn_assign_protocol(%s, %s, NULL, NULL, %s::jsonb)",
                         (subject_id, code, json.dumps(attributes)))

    def edit(self, table, key, column, old, new):
        """Set COLUMN of one row from OLD to NEW (texts); lab.row_history keeps the old row."""
        pk, columns = EDITED[table]
        cast = columns[column]
        with self._write():
            done = self.conn.execute(
                "UPDATE lab.%s SET %s = (%%s::text)::%s WHERE %s = %%s "
                "AND %s::text IS NOT DISTINCT FROM %%s::text" % (table, column, cast, pk, column),
                (new, key, old))
            if done.rowcount != 1:
                raise Moved()

    # -- reading back, as text, for the reconciliation (verify) --------------------
    def read_back(self):
        """[(kind, key, field, texts, day)] of every value of the log's columns the database
        holds: TEXTS are the ways it may be written in the Sheet (a day in each date form),
        DAY the day itself. Every comparison is with text PostgreSQL made."""
        out = []
        with self.conn.transaction():
            self.conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            for sql in _READ_BACK:
                for kind, key, fields in self._rows(sql, {"names": list(_VERIFIED_VARIABLES)}):
                    for name, value in fields.items():
                        if value is not None:
                            texts = value if isinstance(value, list) else [value]
                            out.append((kind, key, name, texts[1:] if len(texts) > 1 else texts,
                                        texts[0] if len(texts) > 1 else None))
        return out

    def created_by_others(self, table, column, me):
        """The rows another login added, and those set inactive (nobody's to explain)."""
        return {r[0] for r in self._rows(
            "SELECT x.%s FROM lab.%s x WHERE x.created_login IS DISTINCT FROM %%s "
            "OR NOT x.is_active" % (column, table), (me,))}


def _day(expr):
    """A JSON array of a day: itself, then as each of log.DATE_FORMATS writes it."""
    return ("CASE WHEN {0} IS NOT NULL THEN jsonb_build_array({0}::text, "
            "to_char({0}, 'YYYY-Mon-DD'), to_char({0}, 'FMMM/FMDD/YYYY'), "
            "to_char({0}, 'MM/DD/YYYY'), to_char({0}, 'FMMM/FMDD/YY'), "
            "to_char({0}, 'MM/DD/YY'), to_char({0}, 'FMMonth FMDD, YYYY')) END").format(expr)


_VERIFIED_VARIABLES = ("marking", "lab member", "slide box", "housed with which non-littermates",
                       "data log number")
_LOCAL_DAY = "(e.occurred_at AT TIME ZONE 'America/New_York')::date"
# An event the sync filed is at noon and says so; one that is not is given as a
# text no cell has, so it is seen as different.
_EVENT_DAY = ("CASE WHEN (e.occurred_at AT TIME ZONE 'America/New_York')::time = '12:00' "
              "AND e.attributes ->> 'occurred_precision' = 'day' THEN " + _day(_LOCAL_DAY)
              + " ELSE to_jsonb((e.occurred_at AT TIME ZONE 'America/New_York')::text "
                "|| ' (not a day-only event)') END")

_READ_BACK = (
    """SELECT CASE WHEN EXISTS (SELECT 1 FROM lab.breeder_pair b
                               WHERE s.subject_id IN (b.dam_subject_id, b.sire_subject_id))
                    AND s.date_of_birth IS NULL
                    AND NOT EXISTS (SELECT 1 FROM lab.event e WHERE e.subject_id = s.subject_id
                                    AND e.event_type = 'birth')
               THEN 'breeder' ELSE 'animal' END,
          s.subject_id, jsonb_build_object('id', s.subject_id, 'sex', s.sex::text,
              'subject_born_on', """ + _day("s.date_of_birth") + """, 'notes', s.notes,
              'project', nullif(j.name, 'Unassigned'))
       FROM lab.subject s JOIN lab.project j USING (project_id)""",
    """SELECT 'animal', e.subject_id, jsonb_build_object('litter', b.litter_id,
              'pair', l.pair_code, 'litter_number', l.litter_number::text,
              'born_on', """ + _EVENT_DAY + """,
              'parents', concat_ws(' x ', coalesce(b.dam_subject_id, '?'),
                                   coalesce(b.sire_subject_id, '?')))
       FROM lab.event_active e JOIN lab.birth_event b USING (event_id)
       LEFT JOIN lab.litter l USING (litter_id)""",
    """SELECT 'animal', e.subject_id, jsonb_build_object('died_on', """ + _EVENT_DAY + """,
              'method', n.method)
       FROM lab.event_active e JOIN lab.endpoint_event n USING (event_id)""",
    """SELECT CASE v.entity_kind WHEN 'subject' THEN 'animal' ELSE 'project' END,
              coalesce(j.name, v.entity_id), jsonb_build_object(v.variable, v.value_text)
       FROM lab.variable_current v LEFT JOIN lab.project j ON j.project_id = v.project_id
       WHERE v.entity_kind IN ('subject', 'project') AND v.variable = ANY (%(names)s)""",
    """SELECT 'animal', a.subject_id, jsonb_build_object('protocol', a.protocol_code)
       FROM lab.protocol_assignment_current a""",
    """SELECT 'litter', l.litter_id, jsonb_build_object('id', l.litter_id,
              'pair_code', l.pair_code, 'dam', b.dam_subject_id, 'sire', b.sire_subject_id,
              'litter_number', l.litter_number::text, 'born_on', """ + _day("l.born_on") + """,
              'n_pups', l.n_pups::text, 'scheduled_wean_on', """
    + _day("l.scheduled_wean_on") + """,
              'claimed_by', p.full_name, 'notes', l.notes)
       FROM lab.litter l LEFT JOIN lab.breeder_pair b USING (pair_code)
       LEFT JOIN lab.person p ON p.person_id = l.claimed_by""",
    """SELECT 'pair', b.pair_code, jsonb_build_object('id', b.pair_code,
              'dam_subject_id', b.dam_subject_id, 'sire_subject_id', b.sire_subject_id,
              'arrived_on', """ + _day("b.arrived_on") + """,
              'retired_on', """ + _day("b.retired_on") + """, 'notes', b.notes)
       FROM lab.breeder_pair b""",
    """SELECT 'protocol', c.code, jsonb_build_object('id', c.code, 'title', c.title,
              'description', c.description, 'approved_on', """ + _day("c.approved_on") + """,
              'expires_on', """ + _day("c.expires_on") + """)
       FROM lab.protocol c""",
    """SELECT 'project', j.name, jsonb_build_object('id', j.name) FROM lab.project j""",
    """SELECT 'person', p.full_name, jsonb_build_object('id', p.full_name, 'role', p.role)
       FROM lab.person p""",
    """SELECT 'probe', b.description, jsonb_build_object('id', b.description,
              'n_channels', b.n_channels::text)
       FROM lab.probe b WHERE b.description IS NOT NULL""",
    """SELECT 'virus', x.name, jsonb_build_object('id', x.name) FROM lab.virus x""",
    """SELECT 'rig', x.name, jsonb_build_object('id', x.name) FROM lab.rig x""",
)

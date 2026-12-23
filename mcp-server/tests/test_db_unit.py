"""Unit tests for db.py's guards and SQL construction. No database needed."""

import base64
import datetime
import json
import uuid

import pytest
from pydantic import TypeAdapter, ValidationError

from caraslabdb_mcp import db
from caraslabdb_mcp.tools import OptNumber, summary


class Captured(list):
    """(sql, params, limit) per call, plus the tag check each call asked for."""

    def __init__(self):
        super().__init__()
        self.tag_checks = []
        self.page_orders = []


@pytest.fixture
def captured(monkeypatch):
    """Capture the SQL select_from would run instead of running it."""
    calls = Captured()

    def fake_fetch_limited(sql, params=(), limit=db.DEFAULT_LIMIT, tag_check=None,
                           page_order=None, extra=None):
        calls.append((sql, list(params), limit))
        calls.tag_checks.append(tag_check)
        calls.page_orders.append(page_order)
        return db._envelope([], db._effective_limit(limit), page_order=page_order)

    monkeypatch.setattr(db, "fetch_limited", fake_fetch_limited)
    return calls


@pytest.mark.parametrize("given, expected", [
    (None, db.DEFAULT_LIMIT), (0, db.DEFAULT_LIMIT), (5, 5),
    (db.MAX_LIMIT, db.MAX_LIMIT), (db.MAX_LIMIT + 1, db.MAX_LIMIT), (10**9, db.MAX_LIMIT),
])
def test_effective_limit_is_always_bounded(given, expected):
    assert db._effective_limit(given) == expected


def test_effective_limit_rejects_negative():
    with pytest.raises(ValueError):
        db._effective_limit(-1)


def test_envelope_reports_truncation():
    env = db._envelope([{"a": i} for i in range(4)], 3)
    assert env["rows"] == [{"a": 0}, {"a": 1}, {"a": 2}]
    assert env["row_count"] == 3 and env["limit"] == 3 and env["truncated"] is True
    env = db._envelope([{"a": 1}], 3)
    assert env["truncated"] is False and env["row_count"] == 1


def test_envelope_carries_schema_warning(monkeypatch):
    monkeypatch.setattr(db, "schema_warning", None)
    assert "schema_warning" not in db._envelope([], 1)
    monkeypatch.setattr(db, "schema_warning", "version mismatch")
    assert db._envelope([], 1)["schema_warning"] == "version mismatch"


def test_envelope_puts_the_flags_before_the_rows(monkeypatch):
    # A client that clips a long result clips its end; the end must be rows.
    monkeypatch.setattr(db, "schema_warning", None)
    assert list(db._envelope([{"a": 1}], 3)) == ["row_count", "limit", "truncated", "rows"]
    monkeypatch.setattr(db, "schema_warning", "version mismatch")
    assert list(db._envelope([{"a": 1}], 3)) == [
        "row_count", "limit", "truncated", "schema_warning", "rows"]


def test_select_from_rejects_unlisted_table(captured):
    with pytest.raises(ValueError, match="Unknown table"):
        db.select_from("lab.event; DROP TABLE x", {})
    with pytest.raises(ValueError, match="Unknown table"):
        db.select_from("pg_catalog.pg_authid", {})
    assert captured == []


def test_select_from_rejects_unlisted_order_by(captured):
    with pytest.raises(ValueError, match="order_by"):
        db.select_from("lab.event", {}, order_by="occurred_at; DROP TABLE x")
    assert captured == []


@pytest.mark.parametrize("kwargs", [
    {"filters": {"subject_id = subject_id OR 1": 1}},
    {"filters": {}, "ci_filters": {"Email": "x"}},
    {"filters": {}, "time_ranges": {"occurred_at)--": ("2026-01-01", None)}},
])
def test_select_from_rejects_bad_column_names(captured, kwargs):
    with pytest.raises(ValueError, match="column name"):
        db.select_from("lab.event", **kwargs)
    assert captured == []


def test_select_from_binds_every_value(captured):
    db.select_from(
        "lab.event_active",
        {"subject_id": "G1", "session_id": None},
        limit=10,
        order_by=db.ORDER_BY_EVENT,
        time_ranges={"occurred_at": ("2026-09-01", "2026-10-01")},
    )
    sql, params, limit = captured[0]
    assert sql == (
        "SELECT * FROM lab.event_active WHERE subject_id = %s "
        "AND occurred_at >= %s::timestamptz AND occurred_at < %s::timestamptz "
        "ORDER BY occurred_at DESC, event_id"
    )
    assert params == ["G1", "2026-09-01", "2026-10-01"]
    assert limit == 10
    assert captured.tag_checks == [None]


def test_select_from_open_ended_range_and_ci_filter(captured):
    db.select_from("lab.person", {"person_id": None},
                   ci_filters={"email": "Dan@UMD.edu"})
    db.select_from("lab.artifact", {}, time_ranges={"created_at": (None, "2026-01-01")})
    db.select_from("lab.artifact", {}, time_ranges={"created_at": (None, None)})
    assert captured[0][0] == (
        "SELECT * FROM lab.person WHERE lower(email) = lower(%s) "
        "ORDER BY full_name, person_id")
    assert captured[0][1] == ["Dan@UMD.edu"]
    assert captured[1][0] == (
        "SELECT * FROM lab.artifact WHERE created_at < %s::timestamptz "
        "ORDER BY created_at DESC, artifact_id")
    assert captured[2][0] == "SELECT * FROM lab.artifact ORDER BY created_at DESC, artifact_id"


def test_every_readable_table_has_a_default_order():
    # The allowlist is the ordering map, so a table cannot be made readable
    # without a deterministic order; each ordering names lower-case columns only.
    assert db.ALLOWED_TABLES == frozenset(db.DEFAULT_ORDER_BY)
    assert db.ALLOWED_ORDER_BY == frozenset(db.DEFAULT_ORDER_BY.values())
    for table, order in db.DEFAULT_ORDER_BY.items():
        assert table.startswith("lab.")
        for term in order.split(", "):
            column = term.removesuffix(" DESC")
            assert db._FILTER_KEY_RE.match(column), (table, order)


@pytest.mark.parametrize("table", sorted(db.DEFAULT_ORDER_BY))
def test_select_from_always_orders(captured, table):
    db.select_from(table, {})
    assert captured[0][0] == f"SELECT * FROM {table} ORDER BY {db.DEFAULT_ORDER_BY[table]}"


def test_version_views_are_readable_and_ordered_like_their_tables():
    assert db.DEFAULT_ORDER_BY["lab.event_version"] == db.ORDER_BY_EVENT
    assert db.DEFAULT_ORDER_BY["lab.artifact_version"] == db.ORDER_BY_ARTIFACT
    assert "lab.artifact_verification_latest" in db.ALLOWED_TABLES
    # The audit logs are not part of the read surface.
    for table in ("lab.row_history", "lab.maintenance_log", "lab.schema_version"):
        assert table not in db.ALLOWED_TABLES


def test_tag_filters_emit_the_fixed_template(captured):
    db.select_from(
        "lab.event_active",
        {"subject_id": "G1"},
        limit=10,
        order_by=db.ORDER_BY_EVENT,
        tag_filters=("event", ["stage:raw", "cohort:a"], ["qc:*"], ["qc:fail"]),
    )
    sql, params, _ = captured[0]
    assert sql == (
        "SELECT * FROM lab.event_active WHERE subject_id = %s "
        "AND event_id IN (SELECT f.entity_id::uuid FROM lab.fn_find_by_tags("
        "%s, %s::text[], %s::text[], %s::text[], false) f) "
        "ORDER BY occurred_at DESC, event_id"
    )
    assert params == ["G1", "event", ["stage:raw", "cohort:a"], ["qc:*"], ["qc:fail"]]
    # Every token, from all three lists, goes to the vocabulary check.
    assert captured.tag_checks == [("event", ["stage:raw", "cohort:a", "qc:*", "qc:fail"])]


@pytest.mark.parametrize("kind, table, pk, found", [
    ("event", "lab.event", "event_id", "f.entity_id::uuid"),
    ("artifact", "lab.artifact_active", "artifact_id", "f.entity_id::uuid"),
    ("subject", "lab.subject", "subject_id", "f.entity_id"),     # text already
    ("session", "lab.session", "session_id", "f.entity_id::uuid"),
    ("project", "lab.project", "project_id", "f.entity_id::uuid"),
])
def test_tag_filters_pk_comes_from_the_fixed_map(captured, kind, table, pk, found):
    db.select_from(table, {}, tag_filters=(kind, None, ["x"], None))
    sql, params, _ = captured[0]
    assert sql == (
        f"SELECT * FROM {table} WHERE "
        f"{pk} IN (SELECT {found} FROM lab.fn_find_by_tags("
        "%s, %s::text[], %s::text[], %s::text[], false) f) "
        f"ORDER BY {db.DEFAULT_ORDER_BY[table]}"
    )
    # Unused lists are sent as NULL; the kind and tokens are bound, not inlined.
    assert params == [kind, None, ["x"], None]


def test_tag_filters_without_tokens_add_no_clause(captured):
    db.select_from("lab.event", {}, tag_filters=("event", None, [], None))
    assert captured[0][0] == "SELECT * FROM lab.event ORDER BY occurred_at DESC, event_id"
    assert captured[0][1] == []
    assert captured.tag_checks == [None]


@pytest.mark.parametrize("kind", [
    "tag", "events", "Event", "", None, "event_id", "event; DROP TABLE x",
    "lab.event",
])
def test_tag_filters_reject_unknown_kinds(captured, kind):
    with pytest.raises(ValueError, match="entity kind"):
        db.select_from("lab.event", {}, tag_filters=(kind, ["a:b"], None, None))
    assert captured == []


def test_tag_filters_never_inline_token_text(captured):
    evil = "x'); DROP TABLE lab.event; --"
    db.select_from("lab.event", {}, tag_filters=("event", [evil], [evil], [evil]))
    sql, params, _ = captured[0]
    assert "DROP" not in sql and evil not in sql
    assert params == ["event", [evil], [evil], [evil]]


def test_tag_filters_reject_a_bare_string_for_a_list(captured):
    # A string would otherwise be adapted as a list of characters' worth of tags.
    with pytest.raises(ValueError, match="list"):
        db.select_from("lab.event", {}, tag_filters=("event", "stage:raw", None, None))


@pytest.mark.parametrize("tokens", [[""], ["  "], ["stage:raw", ""]])
def test_tag_filters_reject_blank_tokens(captured, tokens):
    # lab.fn_tag_match ignores a blank token, which would make this "no filter".
    with pytest.raises(ValueError, match="empty"):
        db.select_from("lab.event", {}, tag_filters=("event", None, None, tokens))
    assert captured == []


class FakeCursor:
    def __init__(self, problems):
        self.problems, self.executed = problems, []

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchall(self):
        return self.problems


def test_check_tag_filter_passes_a_sound_filter():
    cur = FakeCursor([])
    db.check_tag_filter(cur, "artifact", ["stage:raw", "qc:*"])
    assert cur.executed == [(
        "SELECT token, problem FROM lab.fn_tag_filter_problems(%s, %s::text[])",
        ("artifact", ["stage:raw", "qc:*"]))]


def test_check_tag_filter_raises_naming_each_token_and_problem():
    cur = FakeCursor([("qc:fial", "tag qc:fial is not registered (values of qc: fail, pass)"),
                      ("cohort:a", "tags of namespace cohort apply to subject, session only"),
                      ("qc:fial", "tag qc:fial is not registered (values of qc: fail, pass)")])
    with pytest.raises(ValueError) as err:
        db.check_tag_filter(cur, "artifact", ["qc:fial", "cohort:a", "qc:fial"])
    message = str(err.value)
    assert "'qc:fial': tag qc:fial is not registered" in message
    assert "'cohort:a': tags of namespace cohort apply to" in message
    assert message.count("'qc:fial'") == 1          # a repeated token is reported once


def test_check_tag_filter_skips_the_query_without_tokens_and_checks_the_kind():
    cur = FakeCursor([])
    db.check_tag_filter(cur, "event", [])
    assert cur.executed == []
    with pytest.raises(ValueError, match="entity kind"):
        db.check_tag_filter(cur, "person", ["a:b"])


def test_tag_tables_are_allowed_and_tag_orderings_listed():
    for table in ("lab.tag_namespace", "lab.tag", "lab.tag_assignment",
                  "lab.tag_current", "lab.entity_tags"):
        assert table in db.ALLOWED_TABLES
    # assignment_id is the order lab.tag_current uses to pick the latest row.
    assert db.ORDER_BY_TAG_ASSIGNMENT == "assignment_id DESC"
    assert db.ORDER_BY_TAG_ASSIGNMENT in db.ALLOWED_ORDER_BY
    assert db.ORDER_BY_TAG_CURRENT in db.ALLOWED_ORDER_BY
    assert db.SCHEMA_VERSION == 1


def test_tag_pk_rejects_unknown_kind():
    assert db.tag_pk("subject") == "subject_id"
    with pytest.raises(ValueError, match="entity kind"):
        db.tag_pk("person")


# ---------------------------------------------------------------------------
# Paging, file lookup, active-entity clause, numbers, counts
# ---------------------------------------------------------------------------

def test_page_keys_spell_their_orderings():
    # The keyset must be exactly the ORDER BY, column for column and direction
    # for direction, or a page boundary skips or repeats rows.
    for order, keys in db.PAGE_KEYS.items():
        assert order in db.ALLOWED_ORDER_BY
        assert order == ", ".join(c + (" DESC" if d else "") for c, d, _ in keys)
        for column, _, cast in keys:
            assert db._FILTER_KEY_RE.match(column)
            assert cast in ("timestamptz", "uuid", "text", "bigint")


def test_keyset_clause_mixes_directions_and_binds_values():
    clause, params = db.keyset_clause(db.ORDER_BY_EVENT, ["2026-01-01T00:00:00+00:00", "u"])
    assert clause == (
        "((occurred_at < %s::timestamptz) OR "
        "(occurred_at = %s::timestamptz AND event_id > %s::uuid))")
    assert params == ["2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00", "u"]


def test_cursor_round_trips_exactly():
    when = datetime.datetime(2026, 9, 1, 4, 30, 0, 123456, tzinfo=datetime.timezone.utc)
    ident = uuid.uuid4()
    cursor = db.encode_cursor(db.ORDER_BY_EVENT, {"occurred_at": when, "event_id": ident, "x": 1})
    assert db.decode_cursor(db.ORDER_BY_EVENT, cursor) == [when.isoformat(), str(ident)]
    assert db.decode_cursor(db.ORDER_BY_TAG_ASSIGNMENT, db.encode_cursor(
        db.ORDER_BY_TAG_ASSIGNMENT, {"assignment_id": 42})) == [42]


def _forge(payload):
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


@pytest.mark.parametrize("cursor", [
    "", "abc", "null", "!!!", _forge([1, 2]), _forge({"o": db.ORDER_BY_ARTIFACT, "k": ["a", "b"]}),
    _forge({"o": db.ORDER_BY_EVENT, "k": ["a"]}), _forge({"o": db.ORDER_BY_EVENT, "k": ["a", ["b"]]}),
    _forge({"o": db.ORDER_BY_EVENT, "k": ["a", True]}), _forge({"o": db.ORDER_BY_EVENT}),
])
def test_decode_cursor_rejects_anything_but_its_own(cursor):
    with pytest.raises(ValueError, match="Invalid cursor"):
        db.decode_cursor(db.ORDER_BY_EVENT, cursor)


def test_cursor_on_an_unpageable_ordering_is_refused():
    with pytest.raises(ValueError, match="cannot be paged"):
        db.decode_cursor("code", "x")


def test_select_from_pages_with_a_bound_keyset(captured):
    cursor = _forge({"o": db.ORDER_BY_SUBJECT, "k": ["x'); DROP TABLE lab.subject; --"]})
    db.select_from("lab.subject", {"project_id": "p"}, limit=5, paged=True, cursor=cursor)
    sql, params, _ = captured[0]
    assert sql == ("SELECT * FROM lab.subject WHERE project_id = %s AND "
                   "((subject_id > %s::text)) ORDER BY subject_id")
    assert params == ["p", "x'); DROP TABLE lab.subject; --"]
    assert captured.page_orders == [db.ORDER_BY_SUBJECT]


def test_select_from_paging_guards(captured):
    with pytest.raises(ValueError, match="does not take a cursor"):
        db.select_from("lab.subject", {}, cursor="x")
    with pytest.raises(ValueError, match="cannot be paged"):
        db.select_from("lab.species", {}, paged=True)
    assert captured == []


def test_envelope_next_cursor():
    rows = [{"subject_id": s} for s in ("a", "b", "c")]
    env = db._envelope(rows, 2, page_order=db.ORDER_BY_SUBJECT)
    assert list(env)[:4] == ["row_count", "limit", "truncated", "next_cursor"]
    assert db.decode_cursor(db.ORDER_BY_SUBJECT, env["next_cursor"]) == ["b"]
    assert db._envelope(rows, 3, page_order=db.ORDER_BY_SUBJECT)["next_cursor"] is None
    assert "next_cursor" not in db._envelope(rows, 2)
    env = db._envelope(rows, 2, extra={"question": "q"})
    assert list(env) == ["row_count", "limit", "truncated", "question", "rows"]


@pytest.mark.parametrize("prefix, pattern", [
    ("G-0421/s1/", "G-0421/s1/%"),
    ("a_b%c", "a\\_b\\%c%"),
    ("back\\slash", "back\\\\slash%"),
])
def test_like_prefix_escapes_wildcards(prefix, pattern):
    assert db.like_prefix(prefix) == pattern


def test_prefix_num_and_active_clauses(captured):
    db.select_from("lab.variable_current", {"entity_kind": "event"},
                   prefix_filters={"variable": "probe_%"},
                   num_ranges={"value_num": ("1.5", None)}, active_entities="event")
    sql, params, _ = captured[0]
    assert sql == (
        "SELECT * FROM lab.variable_current WHERE entity_kind = %s "
        "AND value_num >= %s::numeric AND variable LIKE %s ESCAPE '\\' "
        "AND event_id IN (SELECT x.event_id FROM lab.event_active x) "
        "ORDER BY entity_kind, entity_id, variable")
    assert params == ["event", "1.5", "probe\\_\\%%"]
    with pytest.raises(ValueError, match="active_entities"):
        db.select_from("lab.event", {}, active_entities="subject")
    with pytest.raises(ValueError, match="column name"):
        db.select_from("lab.event", {}, prefix_filters={"x LIKE '%' OR 1": "a"})


def test_entity_id_value():
    ident = uuid.uuid4()
    assert db.entity_id_value("session", f" {str(ident).upper()} ") == str(ident)
    assert db.entity_id_value("subject", " G-0421") == " G-0421"
    assert db.entity_id_value("event", None) is None
    with pytest.raises(ValueError, match="not one"):
        db.entity_id_value("artifact", "G-0421")
    with pytest.raises(ValueError, match="entity kind"):
        db.entity_id_value("person", "x")


@pytest.mark.parametrize("given, expected", [
    (None, None), (1200, "1200"), (1200.5, "1200.5"), (0.1, "0.1"),
    ("1200.50", "1200.50"), (" -3e2 ", "-3e2"),
])
def test_opt_number_keeps_the_digits(given, expected):
    assert TypeAdapter(OptNumber).validate_python(given) == expected


@pytest.mark.parametrize("given", ["null", "", "abc", "NaN", "inf", True, float("nan"), [1]])
def test_opt_number_refuses_non_numbers(given):
    with pytest.raises(ValidationError):
        TypeAdapter(OptNumber).validate_python(given)


@pytest.mark.parametrize("question", sorted(summary.QUESTIONS))
@pytest.mark.parametrize("active_only", [True, False])
def test_count_questions_are_fixed_sql(question, active_only):
    evil = "x'); DROP TABLE lab.event; --"
    build, _ = summary.QUESTIONS[question]
    sql, params = build(active_only, evil, evil, evil)
    assert evil not in sql and "DROP" not in sql
    assert sql.count("%s") == len(params)
    assert " ORDER BY " in sql and "LIMIT" not in sql
    assert all(p in (evil, active_only) for p in params)


def test_scan_views_are_readable_and_their_orderings_pageable():
    for table in ("lab.scan_directory_status", "lab.scan_run", "lab.scan_file",
                  "lab.scan_file_latest"):
        assert table in db.ALLOWED_TABLES
    # newest first, and the runs listing (a join) pages on the same key as lab.scan_run
    assert db.ORDER_BY_SCAN_FILE == "scan_file_id DESC"
    assert db.DEFAULT_ORDER_BY["lab.scan_run"] == db.ORDER_BY_SCAN_RUN
    assert db.ORDER_BY_SCAN_RUN in db.PAGE_KEYS and db.ORDER_BY_SCAN_FILE in db.PAGE_KEYS


def test_scan_enumerations_are_checked_before_any_query():
    from caraslabdb_mcp.tools import scans
    assert scans._one_of(None, scans.SCAN_MODES, "mode") is None
    assert scans._one_of("register", scans.SCAN_MODES, "mode") == "register"
    with pytest.raises(ValueError, match="status must be one of 'pending'"):
        scans._one_of("done", scans.SCAN_STATUSES, "status")


def test_every_tool_says_it_only_reads():
    # A client may refuse to start unless every tool carries readOnlyHint
    # (design_docs/mcp-server.md §5), so a tool registered without
    # annotations=READ_ONLY must fail here, not there.
    import asyncio

    from caraslabdb_mcp.server import app
    tools = asyncio.run(app.list_tools())
    assert len(tools) == 42
    for tool in tools:
        hints = tool.annotations
        assert hints is not None, tool.name
        assert (hints.readOnlyHint, hints.destructiveHint, hints.idempotentHint,
                hints.openWorldHint) == (True, False, True, False), tool.name


@pytest.fixture
def unconfigured(monkeypatch):
    monkeypatch.setattr(db, "CONNINFO", "")
    monkeypatch.setattr(db, "REQUIRE_READ_ONLY_ROLE", False)


@pytest.mark.parametrize("conninfo", [
    "password=secret", "host=labserver dbname=lab password=secret",
    "postgresql://lab_chat:secret@labserver/lab", "postgresql://labserver/lab?password=secret",
])
def test_configure_refuses_a_password(unconfigured, conninfo):
    with pytest.raises(ValueError, match="must not hold a password"):
        db.configure(conninfo=conninfo, require_read_only_role=True)
    assert (db.CONNINFO, db.REQUIRE_READ_ONLY_ROLE) == ("", False)


def test_configure_refuses_an_unreadable_string(unconfigured):
    with pytest.raises(ValueError, match="not a libpq connection string"):
        db.configure(conninfo="host='unterminated")


def test_configure_takes_a_string_and_the_role_rule(unconfigured):
    db.configure(conninfo="service=lab_chat", require_read_only_role=True)
    assert (db.CONNINFO, db.REQUIRE_READ_ONLY_ROLE) == ("service=lab_chat", True)
    db.configure()
    assert (db.CONNINFO, db.REQUIRE_READ_ONLY_ROLE) == ("", False)


def test_main_passes_its_options_on_and_serves(monkeypatch):
    from caraslabdb_mcp import server
    seen = {}
    monkeypatch.setattr(server.db, "configure", lambda **kw: seen.update(kw))
    monkeypatch.setattr(server.app, "run", lambda: seen.setdefault("served", True))
    server.main(["--conninfo", "service=lab_chat", "--require-read-only-role"])
    assert seen == {"conninfo": "service=lab_chat", "require_read_only_role": True,
                    "served": True}
    seen.clear()
    server.main([])
    assert seen == {"conninfo": "", "require_read_only_role": False, "served": True}


def test_main_prints_the_code_version(monkeypatch, capsys):
    import re

    import caraslabdb_mcp
    from caraslabdb_mcp import server
    monkeypatch.setattr(server.app, "run", lambda: pytest.fail("served"))
    with pytest.raises(SystemExit) as exit_:
        server.main(["--version"])
    assert exit_.value.code == 0
    assert capsys.readouterr().out.strip() == "caraslabdb-mcp " + caraslabdb_mcp.__version__
    # Two digits of the year and a capital letter (tools/code_version.py).
    assert re.fullmatch(r"[0-9]{2}[A-Z]", caraslabdb_mcp.__version__)


def test_main_exits_before_serving_on_a_password(unconfigured, monkeypatch, capsys):
    from caraslabdb_mcp import server
    monkeypatch.setattr(server.app, "run", lambda: pytest.fail("served"))
    with pytest.raises(SystemExit) as exit_:
        server.main(["--conninfo", "user=lab_chat password=secret"])
    assert exit_.value.code == 2
    assert "must not hold a password" in capsys.readouterr().err


class _RoleConn:
    """A connection whose role query answers `row`."""

    def __init__(self, row):
        self.row, self.sql, self.rollbacks = row, None, 0

    def cursor(self):
        conn = self

        class Cursor:
            def execute(self, sql, params=None):
                conn.sql = sql

            def fetchone(self):
                return conn.row
        return Cursor()

    def rollback(self):
        self.rollbacks += 1


def test_role_that_cannot_write_passes_in_both_modes(monkeypatch):
    for required in (False, True):
        monkeypatch.setattr(db, "REQUIRE_READ_ONLY_ROLE", required)
        monkeypatch.setattr(db, "role_warning", "stale")
        conn = _RoleConn(("lab_chat", None, 0))
        db._check_role_cannot_write(conn)
        assert db.role_warning is None and conn.rollbacks == 1


def test_role_that_can_write_is_warned_about_or_refused(monkeypatch):
    row = ("lab_rw_member", "INSERT on lab.event", 3)
    monkeypatch.setattr(db, "REQUIRE_READ_ONLY_ROLE", False)
    db._check_role_cannot_write(_RoleConn(row))
    assert "INSERT on lab.event and 2 more" in db.role_warning and "lab_ro" in db.role_warning
    monkeypatch.setattr(db, "REQUIRE_READ_ONLY_ROLE", True)
    monkeypatch.setattr(db, "role_warning", None)
    conn = _RoleConn(row)
    with pytest.raises(db.RoleCanWriteError, match="--require-read-only-role") as err:
        db._check_role_cannot_write(conn)
    assert "'lab_rw_member'" in str(err.value) and "INSERT on lab.event and 2 more" in str(err.value)
    assert conn.rollbacks == 1 and db.role_warning is None


def test_role_query_looks_at_every_way_to_write():
    sql = db._ROLE_WRITE_SQL
    for needle in ("has_table_privilege", "has_any_column_privilege", "prosecdef",
                   "has_function_privilege", "'INSERT'", "'UPDATE'", "'DELETE'", "'TRUNCATE'",
                   "nspname = 'lab'"):
        assert needle in sql, needle

"""Integration tests: the MCP tools against a real `lab` database.

Skipped unless CARASLABDB_TEST_DB names a scratch database that already has
design_docs/schema.sql applied. The connection otherwise comes from the usual
libpq variables (PGHOST, PGUSER, ...); that login must be able to INSERT, since
the fixture writes the rows the tools then read. Rows are keyed by a random
suffix, so the tests can run repeatedly against the same database.

    CARASLABDB_TEST_DB=lab_test python -m pytest mcp-server/tests

The read-only-role test additionally needs design_docs/grants.sql applied (it
creates the lab_ro role), a login that may create roles, and password
authentication for the temporary login it creates; it skips itself otherwise.
"""

import asyncio
import base64
import json
import os
import uuid

import pytest

TEST_DB = os.environ.get("CARASLABDB_TEST_DB")
pytestmark = pytest.mark.skipif(not TEST_DB, reason="CARASLABDB_TEST_DB not set")

if TEST_DB:
    os.environ["PGDATABASE"] = TEST_DB

from caraslabdb_mcp import db, schema_map  # noqa: E402  (PGDATABASE must be set first)
from caraslabdb_mcp.server import app  # noqa: E402


def call(tool, /, **arguments):
    """Call a tool through FastMCP's public API and return its result dict."""
    result = asyncio.run(app.call_tool(tool, arguments))
    if isinstance(result, tuple):          # (content blocks, structured result)
        result = result[1]
    if isinstance(result, dict):
        return result.get("result", result) if set(result) == {"result"} else result
    return json.loads(result[0].text)


# A modification time in nanoseconds as a file has it (2027-01-01 plus a
# fraction): above 2**53, so not exact as a double.
SCAN_MTIME_NS = 1798761600123456789


@pytest.fixture(scope="module")
def seed():
    import psycopg

    tag = uuid.uuid4().hex[:8]
    ids = {"tag": tag, "subject": f"MCP-{tag}", "subject2": f"MCPC-{tag}",
           "email": f"Mcp.{tag}@Example.edu",
           "checksum": uuid.uuid4().hex + uuid.uuid4().hex,
           "checksum2": uuid.uuid4().hex + uuid.uuid4().hex}
    with psycopg.connect(dbname=TEST_DB, autocommit=True) as conn:
        q = conn.execute
        ids["person"] = q("INSERT INTO lab.person (full_name, email) VALUES (%s, %s) "
                          "RETURNING person_id", [f"MCP {tag}", ids["email"]]).fetchone()[0]
        proj = ids["project"] = q("INSERT INTO lab.project (name) VALUES (%s) RETURNING project_id",
                                  [f"mcp-{tag}"]).fetchone()[0]
        root = q("INSERT INTO lab.storage_root (name) VALUES (%s) RETURNING root_id",
                 [f"nas-{tag}"]).fetchone()[0]

        def session(subject):
            q("INSERT INTO lab.subject (subject_id, project_id) VALUES (%s, %s)", [subject, proj])
            return q("INSERT INTO lab.session (subject_id, label, storage_root_id, relative_path) "
                     "VALUES (%s, 's1', %s, %s) RETURNING session_id",
                     [subject, root, f"{subject}/s1"]).fetchone()[0]

        def recording(sess, when, rate, supersedes=None):
            with conn.transaction():
                event = q("INSERT INTO lab.event (event_type, session_id, occurred_at, supersedes) "
                          "VALUES ('recording', %s, %s, %s) RETURNING event_id",
                          [sess, when, supersedes]).fetchone()[0]
                q("INSERT INTO lab.recording_event (event_id, sample_rate_hz) VALUES (%s, %s)",
                  [event, rate])
            return event

        def artifact(event, path, checksum, sess=None, subject=None, supersedes=None):
            return q(
                "INSERT INTO lab.artifact (produced_by_event_id, session_id, subject_id, "
                "storage_root_id, relative_path, checksum, supersedes) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING artifact_id",
                [event, sess, subject, root, path, checksum, supersedes]).fetchone()[0]

        sess = session(ids["subject"])
        # Two recordings either side of local midnight on 1 September (UTC-4).
        ids["aug"] = recording(sess, "2026-08-31 23:30-04", 20000)
        ids["sep"] = recording(sess, "2026-09-01 00:30-04", 30000)
        ids["artifact"] = artifact(ids["sep"], f"{ids['subject']}/s1/raw.dat", ids["checksum"], sess)
        # The one tag write the fixtures make: a fresh topic value on the
        # September recording (topic is open, so fn_tag registers it).
        ids["topic"] = f"topic:t{tag}"
        q("SELECT lab.fn_tag('event', %s::text, %s)", [ids["sep"], ids["topic"]])

        # A second animal carries the corrections: a raw file that an analysis
        # consumed and that was *then* corrected (same file, new row), and a
        # recording entered with the wrong sample rate and corrected.
        sub2 = ids["subject2"]
        sess2 = session(sub2)
        ids["rec2"] = recording(sess2, "2026-09-04 10:00-04", 30000)
        ids["raw_old"] = artifact(ids["rec2"], f"{sub2}/s1/raw.dat", ids["checksum2"], sess2)
        with conn.transaction():
            ids["an2"] = q("INSERT INTO lab.event (event_type, subject_id, occurred_at) "
                           "VALUES ('analysis', %s, '2026-09-06 10:00-04') RETURNING event_id",
                           [sub2]).fetchone()[0]
            q("INSERT INTO lab.analysis_event (event_id, pipeline_name) VALUES (%s, 'sorter')",
              [ids["an2"]])
        q("INSERT INTO lab.event_input (event_id, artifact_id) VALUES (%s, %s)",
          [ids["an2"], ids["raw_old"]])
        ids["derived"] = artifact(ids["an2"], f"{sub2}/s1/spikes.npy",
                                  uuid.uuid4().hex + uuid.uuid4().hex, subject=sub2)
        q("INSERT INTO lab.artifact_verification (artifact_id, status) VALUES (%s, 'ok')",
          [ids["raw_old"]])
        ids["raw_new"] = artifact(ids["rec2"], f"{sub2}/s1/raw.dat", ids["checksum2"], sess2,
                                  supersedes=ids["raw_old"])
        ids["ev_old"] = recording(sess2, "2026-09-05 10:00-04", 20000)
        ids["ev_new"] = recording(sess2, "2026-09-05 10:00-04", 30000, supersedes=ids["ev_old"])
    return {k: str(v) for k, v in ids.items()}


def test_schema_version_matches(seed):
    call("get_species")
    assert db.schema_warning is None


def test_schema_map_matches_the_catalog(seed):
    import psycopg

    with psycopg.connect(dbname=TEST_DB) as conn:
        for event_type, table in schema_map.EVENT_DETAIL_TABLE.items():
            columns = [r[0] for r in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'lab' AND table_name = %s ORDER BY ordinal_position",
                [table.split(".")[1]])]
            assert tuple(c for c in columns if c not in ("event_id", "event_type")) == \
                schema_map.EVENT_DETAIL_COLUMNS[event_type], table
        relations = {r[0] for r in conn.execute(
            "SELECT 'lab.' || table_name FROM information_schema.tables WHERE table_schema = 'lab'")}
        types = {r[0] for r in conn.execute("SELECT code FROM lab.event_type")}
    assert db.ALLOWED_TABLES <= relations
    assert types == set(schema_map.EVENT_TYPES)


def test_tool_surface_is_read_only_and_takes_no_identifiers(seed):
    tools = asyncio.run(app.list_tools())
    assert len(tools) == 43
    for tool in tools:
        assert tool.name.startswith("get_") or tool.name in ("find_by_tags", "find_by_variable"), \
            tool.name
        assert not {"sql", "query", "table", "column", "columns", "where", "order_by"} \
            & set(tool.inputSchema["properties"]), tool.name


def test_every_list_tool_is_bounded_and_puts_the_flags_first(seed, seed5):
    required = {
        "find_by_tags": {"entity_kind": "event"},
        "get_entity_tags": {"entity_kind": "event", "entity_id": seed["sep"]},
        "get_artifact_lineage": {"artifact_id": seed["derived"]},
        "get_variables": {"entity_kind": "session"},
        "find_by_variable": {"entity_kind": "session", "name": seed5["depth"]},
        "get_counts": {"question": "events_by_type"},
    }
    tools = [t.name for t in asyncio.run(app.list_tools()) if t.name != "get_event_detail"]
    assert len(tools) == 42
    for name in tools:
        args = required.get(name, {})
        res = call(name, limit=10**9, **args)
        assert list(res)[:3] == ["row_count", "limit", "truncated"] and list(res)[-1] == "rows", name
        assert res["limit"] == db.MAX_LIMIT and res["row_count"] == len(res["rows"]) <= db.MAX_LIMIT
        assert call(name, limit=0, **args)["limit"] == db.DEFAULT_LIMIT
        with pytest.raises(Exception, match="limit"):
            call(name, limit=-1, **args)


def test_get_viruses_and_rigs(seed):
    import psycopg

    tag = seed["tag"]
    with psycopg.connect(dbname=TEST_DB, autocommit=True) as conn:
        for table in ("virus", "rig"):
            conn.execute("INSERT INTO lab." + table + " (name, notes) VALUES (%s, 'x'), (%s, NULL)",
                         [f"B [{tag}] #2", f"a [{tag}] #1"])
            conn.execute("UPDATE lab." + table + " SET is_active = false WHERE name = %s",
                         [f"a [{tag}] #1"])
    for tool in ("get_viruses", "get_rigs"):
        rows = call(tool, name=f"B [{tag}] #2")["rows"]
        assert [(r["name"], r["notes"], r["is_active"]) for r in rows] == [(f"B [{tag}] #2", "x", True)]
        assert call(tool, name=f"b [{tag}] #2")["row_count"] == 0          # as written
        retired = [r["name"] for r in call(tool, is_active=False, limit=1000)["rows"]]
        assert f"a [{tag}] #1" in retired and f"B [{tag}] #2" not in retired
        names = [r["name"] for r in call(tool, limit=1000)["rows"]]
        assert {f"a [{tag}] #1", f"B [{tag}] #2"} <= set(names)
        short = call(tool, limit=1)
        assert short["row_count"] == 1 and short["truncated"] is True


def test_get_persons_email_is_case_insensitive(seed):
    res = call("get_persons", email=seed["email"].lower())
    assert [r["person_id"] for r in res["rows"]] == [seed["person"]]


def test_get_events_time_range(seed):
    res = call("get_events", subject_id=seed["subject"],
               occurred_from="2026-09-01T00:00:00-04:00",
               occurred_before="2026-10-01T00:00:00-04:00")
    assert [r["event_id"] for r in res["rows"]] == [seed["sep"]]
    res = call("get_events", subject_id=seed["subject"],
               occurred_before="2026-09-01T00:00:00-04:00")
    assert [r["event_id"] for r in res["rows"]] == [seed["aug"]]


def test_get_artifacts_time_range(seed):
    assert call("get_artifacts", subject_id=seed["subject"],
                created_from="2000-01-01")["row_count"] == 1
    assert call("get_artifacts", subject_id=seed["subject"],
                created_before="2000-01-01")["row_count"] == 0


def test_get_artifacts_checksum_ignores_case_and_whitespace(seed):
    # The database stores checksums lower-case; hashing tools do not all print them so.
    for given in (seed["checksum"], seed["checksum"].upper(), f"  {seed['checksum'].upper()}\n"):
        res = call("get_artifacts", checksum=given)
        assert [r["artifact_id"] for r in res["rows"]] == [seed["artifact"]], given
    # Ids are not folded: a subject id is matched exactly.
    assert call("get_subjects", subject_id=seed["subject"].lower())["row_count"] == 0


def test_get_event_detail(seed):
    row = call("get_event_detail", event_id=seed["sep"])
    assert row["event_id"] == seed["sep"] and float(row["sample_rate_hz"]) == 30000
    assert row["is_current"] is True and row["superseded_by"] is None
    assert "schema_warning" not in row


def test_get_event_detail_carries_the_schema_warning(seed, monkeypatch):
    call("get_species")                      # connect first: connecting resets the warning
    monkeypatch.setattr(db, "schema_warning", "version mismatch")
    row = call("get_event_detail", event_id=seed["sep"])
    assert list(row)[0] == "schema_warning" and row["schema_warning"] == "version mismatch"
    assert call("get_species")["schema_warning"] == "version mismatch"


def test_superseded_event_is_never_returned_as_current(seed):
    old, new = seed["ev_old"], seed["ev_new"]
    # Default: current rows only, and they carry no version columns.
    assert call("get_events", event_id=old)["row_count"] == 0
    assert "is_current" not in call("get_events", event_id=new)["rows"][0]
    # Full history: every row says whether it is current and what replaced it.
    row = call("get_events", event_id=old, active_only=False)["rows"][0]
    assert row["is_current"] is False and row["superseded_by"] == new
    row = call("get_events", event_id=new, active_only=False)["rows"][0]
    assert row["is_current"] is True and row["superseded_by"] is None and row["supersedes"] == old
    history = call("get_events", subject_id=seed["subject2"], event_type="recording",
                   occurred_from="2026-09-05T00:00:00-04:00",
                   occurred_before="2026-09-06T00:00:00-04:00", active_only=False)
    assert {r["event_id"]: r["is_current"] for r in history["rows"]} == {old: False, new: True}
    # The correction of an event can be looked up directly.
    for active_only in (True, False):
        res = call("get_events", supersedes=old, active_only=active_only)
        assert [r["event_id"] for r in res["rows"]] == [new]
    # The detail tool refuses the stale row by default and names its successor...
    with pytest.raises(Exception, match=f"superseded by event {new}"):
        call("get_event_detail", event_id=old)
    # ...and marks it when asked for it explicitly.
    row = call("get_event_detail", event_id=old, active_only=False)
    assert row["is_current"] is False and row["superseded_by"] == new
    assert float(row["sample_rate_hz"]) == 20000
    with pytest.raises(Exception, match="No event with id"):
        call("get_event_detail", event_id=str(uuid.uuid4()))


def test_superseded_artifact_is_never_returned_as_current(seed):
    old, new = seed["raw_old"], seed["raw_new"]
    assert call("get_artifacts", artifact_id=old)["row_count"] == 0
    assert [r["artifact_id"] for r in call("get_artifacts", checksum=seed["checksum2"])["rows"]] == [new]
    row = call("get_artifacts", artifact_id=old, active_only=False)["rows"][0]
    assert row["is_current"] is False and row["superseded_by"] == new
    both = call("get_artifacts", checksum=seed["checksum2"], active_only=False)["rows"]
    assert {r["artifact_id"]: r["is_current"] for r in both} == {old: False, new: True}
    assert [r["artifact_id"] for r in call("get_artifacts", supersedes=old)["rows"]] == [new]


def test_lineage_follows_corrections_by_default(seed):
    def lineage(artifact, direction, **kwargs):
        return call("get_artifact_lineage", artifact_id=seed[artifact], direction=direction,
                    **kwargs)["rows"]

    start = {"depth": 0, "event_id": None, "artifact_id": seed["raw_new"]}
    derived = {"depth": 1, "event_id": seed["an2"], "artifact_id": seed["derived"]}
    # Down from the *current* row of the corrected raw file reaches what was
    # derived from it, although the consumption edge names the superseded row.
    assert lineage("raw_new", "down") == [start, derived]
    # Whichever version is named, the answer is the current one.
    assert lineage("raw_old", "down") == [start, derived]
    up = lineage("derived", "up")
    assert [(r["depth"], r["event_id"], r["artifact_id"]) for r in up] == [
        (0, seed["an2"], seed["derived"]), (1, seed["rec2"], seed["raw_new"])]
    # Every id a default walk returns is a current row.
    for row in up + lineage("raw_old", "down"):
        assert call("get_artifacts", artifact_id=row["artifact_id"])["row_count"] == 1

    # follow_corrections=False: the rows exactly as recorded.
    assert lineage("raw_new", "down", follow_corrections=False) == [start]
    recorded = lineage("raw_old", "down", follow_corrections=False)
    assert [r["artifact_id"] for r in recorded] == [seed["raw_old"], seed["derived"]]
    recorded = lineage("derived", "up", follow_corrections=False)
    assert [r["artifact_id"] for r in recorded] == [seed["derived"], seed["raw_old"]]

    with pytest.raises(Exception, match="direction"):
        call("get_artifact_lineage", artifact_id=seed["derived"], direction="sideways")
    assert call("get_artifact_lineage", artifact_id=str(uuid.uuid4()))["row_count"] == 0


def test_recorded_edges_include_superseded_rows(seed):
    # get_event_inputs / get_provenance_edges read the rows as written: the
    # consumption edge still names the superseded raw artifact.
    assert call("get_event_inputs", artifact_id=seed["raw_new"])["row_count"] == 0
    rows = call("get_event_inputs", artifact_id=seed["raw_old"])["rows"]
    assert [r["event_id"] for r in rows] == [seed["an2"]]
    edges = call("get_provenance_edges", to_id=seed["an2"])["rows"]
    assert [(e["edge_type"], e["from_id"]) for e in edges] == [("consumes", seed["raw_old"])]


def test_latest_verification_follows_the_file(seed):
    # The check was recorded against the row that has since been corrected.
    assert call("get_artifact_verifications", artifact_id=seed["raw_new"])["row_count"] == 0
    [log_row] = call("get_artifact_verifications", artifact_id=seed["raw_old"])["rows"]
    # The log is read with its repeats: a result never repeated is its own latest check.
    assert (log_row["n_checks"], log_row["last_verified_at"], log_row["last_verified_by"]) == (
        1, log_row["verified_at"], log_row["verified_by"])
    for artifact in ("raw_new", "raw_old"):
        rows = call("get_artifact_verifications", artifact_id=seed[artifact],
                    latest_per_file=True)["rows"]
        assert [(r["artifact_id"], r["verified_artifact_id"], r["status"]) for r in rows] == [
            (seed[artifact], seed["raw_old"], "ok")]
    assert call("get_artifact_verifications", artifact_id=seed["derived"],
                latest_per_file=True)["row_count"] == 0


def test_get_integrity_report(seed):
    res = call("get_integrity_report", limit=1000)
    assert any(r["check_name"] == "artifact_never_verified" and r["subject"] == seed["artifact"]
               for r in res["rows"])
    # Verified by file: the corrected raw artifact is not "never verified".
    assert not any(r["subject"] == seed["raw_new"] for r in res["rows"])
    severities = [r["severity"] for r in res["rows"]]
    assert severities == sorted(severities, key=lambda s: s != "error")


def test_list_tools_return_a_stable_ordered_page(seed):
    import psycopg

    # Two subjects in the project, one row per page: without an ORDER BY the
    # UPDATE below moves the first row to the end of the heap and the page changes.
    first = call("get_subjects", project_id=seed["project"], limit=1)
    assert first["truncated"] is True
    top = first["rows"][0]["subject_id"]
    with psycopg.connect(dbname=TEST_DB, autocommit=True) as conn:
        conn.execute("UPDATE lab.subject SET notes = 'touched' WHERE subject_id = %s", [top])
    assert call("get_subjects", project_id=seed["project"], limit=1)["rows"][0]["subject_id"] == top

    def keys(name, *columns, **arguments):
        return [tuple(r[c] if r[c] is not None else "" for c in columns)
                for r in call(name, limit=1000, **arguments)["rows"]]

    for name, columns, arguments in (
        ("get_provenance_edges", ("edge_type", "from_id", "to_id"), {}),
        ("get_event_inputs", ("event_id", "artifact_id"), {}),
        ("get_project_members", ("project_id", "person_id"), {}),
        ("get_artifact_lineage", ("depth", "event_id", "artifact_id"),
         {"artifact_id": seed["raw_old"], "direction": "down"}),
        ("get_artifact_verifications", ("artifact_id",), {"latest_per_file": True}),
    ):
        got = keys(name, *columns, **arguments)
        assert got == sorted(got), name
    newest_first = [r["occurred_at"] for r in call("get_events", subject_id=seed["subject"])["rows"]]
    assert newest_first == sorted(newest_first, reverse=True) and len(newest_first) == 2


def test_text_filters_take_json_looking_strings_literally(seed):
    # FastMCP JSON-decodes a string argument unless the parameter is typed
    # `str`; "null" then became None and the filter was silently dropped.
    one = {"subject_id": seed["subject"]}
    assert call("get_sessions", **one)["row_count"] == 1
    for text in ("null", "true", "123", "[1]", '{"a": 1}'):
        assert call("get_sessions", label=text, **one)["row_count"] == 0, text
    assert call("get_events", event_type="null", **one)["row_count"] == 0
    assert call("get_tags", namespace="null")["row_count"] == 0
    assert all(r["subject_id"] == "null" for r in call("get_subjects", subject_id="null")["rows"])
    # A real JSON null, like leaving the argument out, still means "no filter"...
    assert call("get_sessions", label=None, **one)["row_count"] == 1
    assert call("get_events", event_type=None, **one)["row_count"] == 2
    # ...a list sent as a JSON string is still decoded...
    assert call("get_events", tags=json.dumps([seed["topic"]]), **one)["row_count"] == 1
    # ...and clients still see "string or null", not a required string.
    tools = {t.name: t.inputSchema for t in asyncio.run(app.list_tools())}
    for name, parameter in (("get_sessions", "label"), ("get_subjects", "subject_id"),
                            ("get_events", "supersedes"), ("get_artifacts", "checksum"),
                            ("get_tags", "namespace"), ("get_provenance_edges", "edge_type")):
        spec = tools[name]["properties"][parameter]
        assert spec["anyOf"] == [{"type": "string"}, {"type": "null"}] and spec["default"] is None
        assert parameter not in tools[name].get("required", [])


def test_connection_is_reused_and_replaced_when_it_dies(seed):
    import psycopg

    call("get_species")
    first = db._conn
    call("get_event_types")
    assert db._conn is first
    pid = first.info.backend_pid
    with psycopg.connect(dbname=TEST_DB, autocommit=True) as admin:
        admin.execute("SELECT pg_terminate_backend(%s)", [pid])
    assert call("get_species")["row_count"] >= 1
    assert db._conn is not first


def test_get_tag_namespaces_serialises_applies_to_as_a_list(seed):
    res = call("get_tag_namespaces")
    by_name = {r["namespace"]: r for r in res["rows"]}
    assert {"tag", "stage", "qc", "cohort", "condition", "topic"} <= set(by_name)
    assert isinstance(by_name["topic"]["applies_to"], list)
    assert sorted(by_name["topic"]["applies_to"]) == [
        "artifact", "event", "project", "session", "subject"]
    assert by_name["stage"]["applies_to"] == ["artifact"]
    # Round-trips through JSON (what the MCP client actually receives).
    json.dumps(res, default=str)


def test_get_tags(seed):
    topic = [r["tag"] for r in call("get_tags", namespace="topic", limit=1000)["rows"]]
    assert seed["topic"] in topic and all(t.startswith("topic:") for t in topic)
    stage = call("get_tags", namespace="stage")["rows"]
    assert [r["value"] for r in stage] == sorted(r["value"] for r in stage)
    assert "raw" in [r["value"] for r in stage]
    assert call("get_tags", namespace="no_such_ns")["row_count"] == 0


def test_find_by_tags(seed):
    assert call("find_by_tags", entity_kind="event",
                all_of=[seed["topic"]])["rows"] == [{"entity_id": seed["sep"]}]
    # Case and surrounding whitespace are normalised by the database.
    assert call("find_by_tags", entity_kind="event",
                all_of=[f"  {seed['topic'].upper()} "])["row_count"] == 1
    res = call("find_by_tags", entity_kind="event",
               any_of=["topic:*", "qc:pass"], limit=1000)
    assert seed["sep"] in [r["entity_id"] for r in res["rows"]]
    res = call("find_by_tags", entity_kind="event",
               none_of=[seed["topic"]], limit=1000)
    ids = [r["entity_id"] for r in res["rows"]]
    assert seed["aug"] in ids and seed["sep"] not in ids
    assert call("find_by_tags", entity_kind="event",
                all_of=[seed["topic"], "qc:fail"])["row_count"] == 0
    # Tags sit on the event row, not on the artifact it produced.
    assert call("find_by_tags", entity_kind="artifact",
                all_of=[seed["topic"]])["row_count"] == 0
    # Superseded rows are skipped unless asked for.
    ids = [r["entity_id"] for r in call("find_by_tags", entity_kind="event", limit=1000)["rows"]]
    assert seed["ev_new"] in ids and seed["ev_old"] not in ids


def test_find_by_tags_rejects_unknown_kind(seed):
    with pytest.raises(Exception, match="entity kind"):
        call("find_by_tags", entity_kind="person", all_of=["a:b"])


def test_find_by_tags_is_bounded(seed):
    res = call("find_by_tags", entity_kind="event", none_of=["qc:fail"], limit=1)
    assert res["row_count"] == 1 and res["limit"] == 1
    assert res["truncated"] is True    # the fixtures alone hold two events


def test_get_events_tag_filters(seed):
    def ids(**tag_args):
        res = call("get_events", subject_id=seed["subject"], **tag_args)
        return sorted(r["event_id"] for r in res["rows"])

    assert ids(tags=[seed["topic"]]) == [seed["sep"]]
    assert ids(any_tags=["topic:*"]) == [seed["sep"]]
    assert ids(none_tags=[seed["topic"]]) == [seed["aug"]]
    assert ids(tags=[seed["topic"]], none_tags=["topic:*"]) == []
    assert ids(tags=[]) == sorted([seed["aug"], seed["sep"]])   # empty = no filter
    assert ids() == sorted([seed["aug"], seed["sep"]])


def test_a_tag_filter_on_the_full_history_keeps_the_superseded_rows(seed):
    # The tool's table says which versions are read; the filter must not drop
    # one because it is not current.
    def ids(active_only):
        rows = call("get_events", subject_id=seed["subject2"], none_tags=[seed["topic"]],
                    active_only=active_only)["rows"]
        return {r["event_id"] for r in rows} & {seed["ev_old"], seed["ev_new"]}

    assert ids(True) == {seed["ev_new"]}
    assert ids(False) == {seed["ev_old"], seed["ev_new"]}


def test_tag_filters_on_the_other_entity_tools(seed):
    # Nothing but the September recording is tagged, so every other kind is empty.
    for name, key in (("get_artifacts", "subject_id"), ("get_sessions", "subject_id"),
                      ("get_subjects", "subject_id")):
        args = {key: seed["subject"]}
        assert call(name, tags=[seed["topic"]], **args)["row_count"] == 0
        assert call(name, none_tags=[seed["topic"]], **args)["row_count"] == 1
    assert call("get_projects", tags=[seed["topic"]])["row_count"] == 0


def test_tag_filter_that_cannot_match_is_an_error_not_a_result(seed):
    one = {"subject_id": seed["subject"]}
    # A typo in a closed namespace used to exclude nothing (none_tags) or
    # everything (tags); either way the answer looked like a real one.
    for arguments in ({"none_tags": ["qc:fial"]}, {"tags": ["qc:fial"]}, {"any_tags": ["qc:fial"]}):
        with pytest.raises(Exception, match="'qc:fial': tag qc:fial is not registered"):
            call("get_artifacts", **arguments, **one)
    # A namespace that does not exist, as a tag and as a wildcard.
    with pytest.raises(Exception, match="tag namespace qcc does not exist"):
        call("get_events", none_tags=["qcc:*"], **one)
    with pytest.raises(Exception, match="tag namespace nosuchns does not exist"):
        call("find_by_tags", entity_kind="event", none_of=["nosuchns:x"])
    # A namespace that cannot be on this kind of entity.
    with pytest.raises(Exception, match="stage apply to artifact only, not to event"):
        call("get_events", tags=["stage:raw"], **one)
    with pytest.raises(Exception, match="cohort apply to .* not to artifact"):
        call("find_by_tags", entity_kind="artifact", all_of=["cohort:a"])
    # An unregistered value of an open namespace: nothing can carry it.
    with pytest.raises(Exception, match="is not registered"):
        call("get_subjects", none_tags=[f"topic:never{seed['tag']}"], **one)
    # Every faulty token is named, whichever list it came from.
    with pytest.raises(Exception) as err:
        call("get_sessions", tags=["qc:fial"], any_tags=["qc:pass"], none_tags=["nosuchns:x"], **one)
    assert "'qc:fial'" in str(err.value) and "'nosuchns:x'" in str(err.value)
    assert "'qc:pass'" not in str(err.value)
    # A blank token is not "no filter".
    for name in ("get_events", "get_artifacts"):
        with pytest.raises(Exception, match="empty"):
            call(name, tags=[" "], **one)
    with pytest.raises(Exception, match="empty"):
        call("find_by_tags", entity_kind="event", any_of=[""])
    # Sound filters still work: registered tags, wildcards, bare tags, mixed case.
    assert call("get_events", any_tags=["qc:*"], none_tags=["QC:Fail"], **one)["row_count"] == 0
    assert call("get_artifacts", none_tags=["qc:fail", "stage:*"], **one)["row_count"] == 1


def test_get_entity_tags(seed):
    res = call("get_entity_tags", entity_kind="event", entity_id=seed["sep"])
    assert [r["tag"] for r in res["rows"]] == [seed["topic"]]
    assert res["rows"][0]["display_tag"] == seed["topic"]   # only `tag:` is stripped
    assert call("get_entity_tags", entity_kind="event",
                entity_id=seed["aug"])["row_count"] == 0
    hist = call("get_entity_tags", entity_kind="event", entity_id=seed["sep"],
                include_history=True)
    assert [(r["tag"], r["op"]) for r in hist["rows"]] == [(seed["topic"], "add")]
    # The subject kind keys on a text id, not a uuid.
    assert call("get_entity_tags", entity_kind="subject",
                entity_id=seed["subject"])["row_count"] == 0
    with pytest.raises(Exception, match="entity kind"):
        call("get_entity_tags", entity_kind="person", entity_id=seed["sep"])
    # A malformed uuid is refused first, as get_variables does, never sent
    # to the database as a cast error; a upper-case uuid is the same entity.
    for kind in ("event", "artifact", "session", "project"):
        with pytest.raises(Exception, match="not one"):
            call("get_entity_tags", entity_kind=kind, entity_id="G-0421")
    assert call("get_entity_tags", entity_kind="event",
                entity_id=seed["sep"].upper())["row_count"] == 1


def test_writes_are_refused(seed):
    with pytest.raises(Exception, match="read-only transaction"):
        db.fetch_all("INSERT INTO lab.species (code, common_name) VALUES ('x', 'x') RETURNING code")


def test_session_default_is_read_only(seed):
    with db.read_only_cursor() as cur:
        cur.execute("SHOW transaction_read_only")
        assert cur.fetchone()[0] == "on"
        cur.execute("SHOW default_transaction_read_only")
        assert cur.fetchone()[0] == "on"
    # So a statement that ended the wrapper's transaction and began its own
    # would still be in a read-only one.
    with pytest.raises(Exception, match="read-only transaction"):
        with db.read_only_cursor() as cur:
            cur.execute("COMMIT; BEGIN; INSERT INTO lab.species (code, common_name) "
                        "VALUES ('zz_escape', 'x'); COMMIT")
    assert not [r for r in call("get_species", limit=1000)["rows"] if r["code"] == "zz_escape"]


def test_a_login_that_can_write_is_warned_about(seed):
    # The test login seeds the fixtures, so it can write -- which is exactly
    # what the server should not be run as, and it says so.
    call("get_species")
    assert db.role_warning and "lab_ro" in db.role_warning


@pytest.fixture
def ro_login(seed, monkeypatch):
    """Point the db layer at a temporary login that inherits lab_ro; skip if impossible."""
    import psycopg
    from psycopg import sql

    role, password = f"mcp_ro_{seed['tag']}", uuid.uuid4().hex
    drop = sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role))
    with psycopg.connect(dbname=TEST_DB, autocommit=True) as admin:
        able = admin.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lab_ro') "
            "AND (SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user)"
        ).fetchone()[0]
        if not able:
            pytest.skip("needs the lab_ro role (design_docs/grants.sql) and a login that may create roles")
        try:
            admin.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE lab_ro").format(
                sql.Identifier(role), sql.Literal(password)))
        except psycopg.Error as exc:
            pytest.skip(f"cannot create a login that inherits lab_ro: {exc}")
        # Password logins need a TCP host where local connections use peer auth.
        hosts = [os.environ["PGHOST"]] if os.environ.get("PGHOST") else [None, "127.0.0.1"]
        for host in hosts:
            try:
                psycopg.connect(dbname=TEST_DB, user=role, password=password, connect_timeout=5,
                                **({"host": host} if host else {})).close()
                break
            except psycopg.OperationalError:
                continue
        else:
            admin.execute(drop)
            pytest.skip("the temporary login cannot authenticate here (no password authentication)")
    db._discard_conn()
    monkeypatch.setenv("PGUSER", role)
    monkeypatch.setenv("PGPASSWORD", password)
    if host:
        monkeypatch.setenv("PGHOST", host)
    try:
        yield role
    finally:
        db._discard_conn()
        monkeypatch.undo()               # the next call reconnects as the test login
        with psycopg.connect(dbname=TEST_DB, autocommit=True) as admin:
            admin.execute(drop)


def test_read_only_role_refuses_writes_without_the_transaction_layer(seed, seed5, ro_login):
    # The tools work as a login that holds SELECT and nothing else...
    assert call("get_species")["row_count"] >= 1
    assert call("get_events", subject_id=seed["subject"], tags=[seed["topic"]])["row_count"] == 1
    assert call("get_integrity_report", limit=1)["limit"] == 1
    # ...the schema-version-5 tools included.
    assert call("get_variable_definitions", limit=1)["limit"] == 1
    assert call("get_variables", entity_kind="session", name=seed5["depth"])["row_count"] == 2
    assert call("find_by_variable", entity_kind="session", name=seed5["depth"],
                at_least=1000)["row_count"] == 1
    assert call("get_retractions", event_id=seed5["rec_x"])["row_count"] == 1
    for question in ("events_by_type", "artifacts_by_role", "subjects_by_project_species",
                     "sessions_per_subject", "current_tags_by_tag",
                     "current_variables_by_variable"):
        assert call("get_counts", question=question, limit=1)["limit"] == 1
    first = call("get_events", subject_id=seed5["subject"], limit=1)
    assert call("get_events", subject_id=seed5["subject"], limit=1,
                cursor=first["next_cursor"])["row_count"] == 1
    assert call("get_artifacts", relative_path_prefix=f"{seed5['subject']}/")["row_count"] == 4
    assert db.role_warning is None
    with db.read_only_cursor() as cur:
        cur.execute("SELECT current_user")
        assert cur.fetchone()[0] == ro_login
    insert = "INSERT INTO lab.species (code, common_name) VALUES ('zz_ro', 'x') RETURNING code"
    # ...a write through the db layer is refused by the transaction...
    with pytest.raises(Exception, match="read-only transaction"):
        db.fetch_all(insert)
    # ...and, with the transaction switched back to read-write, by the role.
    for statement, params in ((insert, None),
                              ("SELECT lab.fn_tag('event', %s, %s)", [seed["aug"], seed["topic"]])):
        with pytest.raises(Exception, match="permission denied"):
            with db.read_only_cursor() as cur:
                cur.execute("SET TRANSACTION READ WRITE")
                cur.execute(statement, params)
    assert not [r for r in call("get_species", limit=1000)["rows"] if r["code"] == "zz_ro"]
    assert call("get_entity_tags", entity_kind="event", entity_id=seed["aug"])["row_count"] == 0


def test_fn_tag_is_refused_through_the_read_only_path(seed):
    # fn_tag is the lab's tag write path; a tool (or a bug) that reached it
    # through the server's connection must hit the read-only transaction.
    with pytest.raises(Exception, match="read-only transaction"):
        db.fetch_all("SELECT lab.fn_tag('event', %s, %s)",
                     [seed["aug"], f"topic:refused{seed['tag']}"])
    with pytest.raises(Exception, match="read-only transaction"):
        db.fetch_all("SELECT lab.fn_register_tag(%s)", [f"topic:refused{seed['tag']}"])
    # ...and nothing leaked in.
    assert call("get_entity_tags", entity_kind="event",
                entity_id=seed["aug"])["row_count"] == 0
    leaked = [r["tag"] for r in call("get_tags", namespace="topic", limit=1000)["rows"]
              if f"refused{seed['tag']}" in r["tag"]]
    assert leaked == []


# ---------------------------------------------------------------------------
# Pre-launch schema version 5: variables, retraction, counts, paging, file lookup
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def seed5():
    """A third animal with variables, retractions, tied timestamps and odd paths."""
    import psycopg

    tag = uuid.uuid4().hex[:8]
    sub = f"MCPV-{tag}"
    ids = {"tag": tag, "subject": sub, "depth": f"mcp depth {tag}",
           "housing": f"mcp housing {tag}", "gain": f"mcp gain {tag}",
           "coat": f"mcp coat {tag}", "old": f"mcp old {tag}"}
    with psycopg.connect(dbname=TEST_DB, autocommit=True) as conn:
        q = conn.execute
        proj = ids["project"] = q("INSERT INTO lab.project (name) VALUES (%s) RETURNING project_id",
                                  [f"mcpv-{tag}"]).fetchone()[0]
        root = ids["root"] = q("INSERT INTO lab.storage_root (name) VALUES (%s) RETURNING root_id",
                               [f"nasv-{tag}"]).fetchone()[0]
        q("INSERT INTO lab.subject (subject_id, project_id) VALUES (%s, %s)", [sub, proj])
        s1, s2 = (q("INSERT INTO lab.session (subject_id, label, storage_root_id, relative_path) "
                    "VALUES (%s, %s, %s, %s) RETURNING session_id",
                    [sub, label, root, f"{sub}/{label}"]).fetchone()[0] for label in ("s1", "s2"))
        ids["s1"], ids["s2"] = s1, s2

        def recording(name):
            # Every recording at the same instant: the pages must break the tie.
            with conn.transaction():
                ids[name] = q("INSERT INTO lab.event (event_type, session_id, occurred_at) "
                              "VALUES ('recording', %s, '2026-10-01 12:00-04') RETURNING event_id",
                              [s1]).fetchone()[0]
                q("INSERT INTO lab.recording_event (event_id) VALUES (%s)", [ids[name]])

        for name in ("rec_a", "rec_b", "rec_c", "rec_x"):
            recording(name)

        def artifact(name, path, role=None, size=None, event="rec_a"):
            ids[name] = q(
                "INSERT INTO lab.artifact (produced_by_event_id, session_id, storage_root_id, "
                "relative_path, checksum, role, size_bytes, format) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, 'dat') RETURNING artifact_id",
                [ids[event], s1, root, path, uuid.uuid4().hex * 2, role, size]).fetchone()[0]

        artifact("art1", f"{sub}/s1/raw_1.dat", "raw", 100)
        artifact("art2", f"{sub}/s1/x%_y.dat", "raw", 50)
        artifact("art3", f"{sub}/s1/xab.dat")
        artifact("art_bs", f" {sub}\\s1\\bs.dat ")          # stored as {sub}/s1/bs.dat
        artifact("art_r", f"{sub}/s1/mistake.dat", "raw", 1000)
        with conn.transaction():                            # two checks, one verified_at
            for _ in range(2):
                q("INSERT INTO lab.artifact_verification (artifact_id, status) VALUES (%s, 'ok')",
                  [ids["art1"]])

        def setv(kind, entity, name, number=None, text=None, units=None):
            q("SELECT lab.fn_set_variable(%s, %s, %s, p_number => %s::numeric, p_text => %s, "
              "p_units => %s)", [kind, str(entity), name, number, text, units])

        # Defined with odd spacing and case; stored canonical.
        setv("session", s1, f"  MCP  Depth {tag} ", "1200.50", units="um")
        setv("session", s1, ids["depth"], "1250.25")
        setv("session", s2, ids["depth"], "900")
        setv("session", s2, ids["gain"], "3")
        q("SELECT lab.fn_unset_variable('session', %s, %s)", [str(s2), ids["gain"]])
        setv("subject", sub, ids["housing"], text="pair")
        setv("event", ids["rec_a"], ids["depth"], "5")
        setv("event", ids["rec_x"], ids["depth"], "7")
        q("SELECT lab.fn_define_variable(%s, 'text', NULL, NULL, NULL, ARRAY['subject'])",
          [ids["coat"]])
        q("SELECT lab.fn_define_variable(%s)", [ids["old"]])
        q("UPDATE lab.variable SET retired_at = now() WHERE name = %s", [ids["old"]])

        q("SELECT lab.fn_retract('event', %s, 'entered twice')", [ids["rec_x"]])
        q("SELECT lab.fn_retract('artifact', %s, 'registered by mistake')", [ids["art_r"]])
    return {k: str(v) for k, v in ids.items()}


def page_through(tool, /, page_size=1, max_pages=50, **arguments):
    """Every row of a listing, fetched `page_size` rows at a time via next_cursor."""
    got, cursor = [], None
    for _ in range(max_pages):
        res = call(tool, limit=page_size, **arguments, **({"cursor": cursor} if cursor else {}))
        got.extend(res["rows"])
        assert res["row_count"] == len(res["rows"]) <= page_size
        if not res["truncated"]:
            assert res["next_cursor"] is None
            return got
        cursor = res["next_cursor"]
        assert isinstance(cursor, str) and cursor
    raise AssertionError(f"{tool}: more than {max_pages} pages")


@pytest.mark.parametrize("name, arguments, key", [
    ("get_events", {"subject_id": "{subject}"}, "event_id"),
    ("get_events", {"subject_id": "{subject}", "active_only": False}, "event_id"),
    ("get_artifacts", {"subject_id": None, "session_id": "{s1}"}, "artifact_id"),
    ("get_artifacts", {"session_id": "{s1}", "active_only": False}, "artifact_id"),
    ("get_sessions", {"subject_id": "{subject}"}, "session_id"),
    ("get_subjects", {"project_id": "{first_project}"}, "subject_id"),
    ("get_artifact_verifications", {"artifact_id": "{art1}"}, "verification_id"),
    ("get_variables", {"entity_kind": "session", "name": "{depth}"}, "value_id"),
    ("get_variables", {"entity_kind": "session", "name": "{depth}", "current_only": False},
     "value_id"),
    ("get_variables", {"entity_kind": "event", "name": "{depth}", "active_only": False},
     "value_id"),
    ("find_by_variable", {"entity_kind": "session", "name": "{depth}"}, "value_id"),
])
def test_paging_returns_every_row_once_in_order(seed, seed5, name, arguments, key):
    values = {**seed5, "first_project": seed["project"]}
    arguments = {k: v.format(**values) if isinstance(v, str) else v
                 for k, v in arguments.items() if v is not None}
    whole = call(name, limit=1000, **arguments)
    assert not whole["truncated"] and whole["row_count"] >= 2, (name, whole["row_count"])
    paged = page_through(name, **arguments)
    assert [r[key] for r in paged] == [r[key] for r in whole["rows"]]
    assert len({r[key] for r in paged}) == len(paged)
    # A page size that does not divide the total.
    assert page_through(name, page_size=3, **arguments) == paged


def test_paging_breaks_ties_and_tag_log_pages(seed, seed5):
    rows = page_through("get_events", subject_id=seed5["subject"])
    # All three active recordings share one occurred_at; event_id orders them.
    assert len({r["occurred_at"] for r in rows}) == 1 and len(rows) == 3
    assert [r["event_id"] for r in rows] == sorted(r["event_id"] for r in rows)
    for include_history in (False, True):
        assert page_through("get_entity_tags", entity_kind="event", entity_id=seed["sep"],
                            include_history=include_history)[0]["tag"] == seed["topic"]
    # The latest-per-file view pages over the whole database.
    first_two = call("get_artifact_verifications", latest_per_file=True, limit=2)["rows"]
    one = call("get_artifact_verifications", latest_per_file=True, limit=1)
    two = call("get_artifact_verifications", latest_per_file=True, limit=1,
               cursor=one["next_cursor"])
    assert one["rows"] + two["rows"] == first_two


def test_cursor_is_checked_and_only_ever_bound(seed5):
    one = {"subject_id": seed5["subject"]}
    events_cursor = call("get_events", limit=1, **one)["next_cursor"]
    for bad in ("abc", "null", "e30", events_cursor[:-4]):
        with pytest.raises(Exception, match="Invalid cursor"):
            call("get_events", cursor=bad, **one)
    # A cursor is tied to the ordering it came from.
    with pytest.raises(Exception, match="Invalid cursor"):
        call("get_artifacts", cursor=events_cursor)
    # Forged values are bound and cast, never spliced into the SQL.
    forged = base64.urlsafe_b64encode(json.dumps(
        {"o": db.ORDER_BY_EVENT, "k": ["2026-01-01'); DROP TABLE lab.species; --",
                                       str(uuid.uuid4())]}).encode()).decode()
    with pytest.raises(Exception, match="timestamp|time zone|invalid input"):
        call("get_events", cursor=forged, **one)
    assert call("get_species")["row_count"] >= 1


def test_paged_envelope_shape(seed5):
    res = call("get_events", subject_id=seed5["subject"], limit=1)
    assert list(res) == ["row_count", "limit", "truncated", "next_cursor", "rows"]
    res = call("get_events", subject_id=seed5["subject"], limit=1000)
    assert res["next_cursor"] is None
    # Listings that cannot be paged carry no next_cursor at all.
    assert "next_cursor" not in call("get_species")


def test_variable_definitions(seed5):
    rows = {r["name"]: r for r in call("get_variable_definitions", limit=1000)["rows"]}
    depth = rows[seed5["depth"]]                         # defined as "  MCP  Depth ..."
    assert depth["units"] == "um" and depth["value_type"] == "number"
    assert sorted(depth["applies_to"]) == ["artifact", "event", "project", "session", "subject"]
    assert seed5["old"] not in rows
    assert seed5["old"] in {r["name"] for r in call("get_variable_definitions",
                                                    include_retired=True, limit=1000)["rows"]}
    sessions = {r["name"] for r in call("get_variable_definitions", entity_kind="session",
                                        limit=1000)["rows"]}
    assert seed5["depth"] in sessions and seed5["coat"] not in sessions
    with pytest.raises(Exception, match="entity kind"):
        call("get_variable_definitions", entity_kind="person")


def test_get_variables_current_and_history(seed5):
    s1, s2 = seed5["s1"], seed5["s2"]
    current = call("get_variables", entity_kind="session", entity_id=s1)["rows"]
    assert [(r["variable"], r["value_num"], r["units"]) for r in current] == [
        (seed5["depth"], "1250.25", "um")]
    assert current[0]["entity_id"] == s1 and current[0]["value"] == "1250.25"
    # The id is normalised; the name is canonicalised by the database.
    assert call("get_variables", entity_kind="session", entity_id=s1.upper(),
                name=f"  MCP   DEPTH {seed5['tag']} ")["rows"] == current
    log = call("get_variables", entity_kind="session", entity_id=s1, current_only=False)["rows"]
    assert [(r["op"], r["value_num"]) for r in log] == [("set", "1200.50"), ("set", "1250.25")]
    # An unset variable has no current value but keeps its history.
    gain = {"entity_kind": "session", "entity_id": s2, "name": seed5["gain"]}
    assert call("get_variables", **gain)["row_count"] == 0
    assert [r["op"] for r in call("get_variables", current_only=False, **gain)["rows"]] == [
        "set", "unset"]
    across = call("get_variables", entity_kind="session", name=seed5["depth"])["rows"]
    assert sorted((r["entity_id"], r["value_num"]) for r in across) == sorted(
        [(s1, "1250.25"), (s2, "900")])
    text = call("get_variables", entity_kind="subject", entity_id=seed5["subject"])["rows"]
    assert [(r["variable"], r["value_text"], r["value_num"]) for r in text] == [
        (seed5["housing"], "pair", None)]


def test_get_variables_refuses_what_cannot_match(seed5):
    with pytest.raises(Exception, match=r"No variable named 'mcp nosuch'.*" + seed5["depth"]):
        call("get_variables", entity_kind="session", name="MCP  NoSuch")
    with pytest.raises(Exception, match="applies to subject only, not to session"):
        call("get_variables", entity_kind="session", name=seed5["coat"])
    with pytest.raises(Exception, match="not one"):
        call("get_variables", entity_kind="session", entity_id="G-0421")
    with pytest.raises(Exception, match="entity kind"):
        call("get_variables", entity_kind="dataset")
    # The text "null" is a name like any other, not "no filter".
    with pytest.raises(Exception, match="No variable named 'null'"):
        call("get_variables", entity_kind="session", name="null")


def test_variables_skip_retracted_entities_unless_named(seed5):
    depth = {"entity_kind": "event", "name": seed5["depth"]}
    assert [r["entity_id"] for r in call("get_variables", **depth)["rows"]] == [seed5["rec_a"]]
    assert sorted(r["entity_id"] for r in call("get_variables", active_only=False,
                                               **depth)["rows"]) == sorted(
        [seed5["rec_a"], seed5["rec_x"]])
    named = call("get_variables", entity_id=seed5["rec_x"], **depth)["rows"]
    assert [r["value_num"] for r in named] == ["7"]
    assert [r["entity_id"] for r in call("find_by_variable", **depth)["rows"]] == [seed5["rec_a"]]
    assert call("find_by_variable", active_only=False, **depth)["row_count"] == 2


def test_find_by_variable(seed5):
    s1, s2 = seed5["s1"], seed5["s2"]

    def found(**filters):
        return [r["entity_id"] for r in call("find_by_variable", entity_kind="session",
                                             name=seed5["depth"], **filters)["rows"]]

    assert found(at_least=1000) == [s1]
    assert found(at_most="900") == [s2]
    assert found(equals="1250.250") == [s1]              # compared as numbers, exactly
    assert found(equals=1250.25) == [s1]
    assert found(equals=900, at_least=1000) == []
    assert sorted(found()) == sorted([s1, s2])
    assert sorted(found(equals=None)) == sorted([s1, s2])   # JSON null: no filter
    for bad in ("null", "abc", "NaN", "Infinity", ""):
        with pytest.raises(Exception, match="number"):
            found(equals=bad)
    with pytest.raises(Exception, match="use equals"):
        found(text_equals="1200")
    housing = {"entity_kind": "subject", "name": seed5["housing"]}
    assert [r["entity_id"] for r in call("find_by_variable", text_equals="pair",
                                         **housing)["rows"]] == [seed5["subject"]]
    assert call("find_by_variable", text_equals="Pair", **housing)["row_count"] == 0
    with pytest.raises(Exception, match="use text_equals"):
        call("find_by_variable", at_least=1, **housing)
    spec = {t.name: t.inputSchema for t in asyncio.run(app.list_tools())}["find_by_variable"]
    assert spec["properties"]["equals"]["anyOf"] == [
        {"type": "number"}, {"type": "string"}, {"type": "null"}]


def test_retraction_is_visible_and_explained(seed5):
    rec_x, art_r = seed5["rec_x"], seed5["art_r"]
    rows = call("get_retractions", event_id=rec_x)["rows"]
    assert [(r["entity_kind"], r["reason"]) for r in rows] == [("event", "entered twice")]
    rows = call("get_retractions", entity_kind="artifact", artifact_id=art_r)["rows"]
    assert [r["reason"] for r in rows] == ["registered by mistake"]
    assert all(r["entity_kind"] == "event"
               for r in call("get_retractions", entity_kind="event", limit=1000)["rows"])
    for kind in ("subject", "null"):
        with pytest.raises(Exception, match="only events and artifacts"):
            call("get_retractions", entity_kind=kind)
    # Left out of current reads; marked in full history.
    assert call("get_events", event_id=rec_x)["row_count"] == 0
    row = call("get_events", event_id=rec_x, active_only=False)["rows"][0]
    assert row["is_retracted"] is True and row["is_current"] is False
    assert row["superseded_by"] is None
    assert call("get_artifacts", artifact_id=art_r)["row_count"] == 0
    row = call("get_artifacts", artifact_id=art_r, active_only=False)["rows"][0]
    assert row["is_retracted"] is True and row["is_current"] is False
    # The detail tool says it is retracted, and why.
    with pytest.raises(Exception, match="retracted .*'entered twice'"):
        call("get_event_detail", event_id=rec_x)
    row = call("get_event_detail", event_id=rec_x, active_only=False)
    assert row["is_retracted"] is True and row["retraction_reason"] == "entered twice"
    row = call("get_event_detail", event_id=seed5["rec_a"])
    assert row["is_retracted"] is False and row["retraction_reason"] is None


def test_integrity_docstring_lists_every_check(seed):
    import re

    import psycopg

    with psycopg.connect(dbname=TEST_DB) as conn:
        source = conn.execute(
            "SELECT pg_get_functiondef('lab.fn_check_integrity()'::regprocedure)").fetchone()[0]
    # (severity, name) pairs: protocol_limit_exceeded is reported with two
    # severities, so there is one pair more than there are checks.
    checks = set(re.findall(r"SELECT '(error|warning)', '([a-z_]+)'", source))
    assert len({name for _, name in checks}) == 20 and len(checks) == 21
    doc = {t.name: t.description for t in asyncio.run(app.list_tools())}["get_integrity_report"]
    assert "The 20 checks" in doc
    for severity, name in checks:
        assert f"- {name} ({severity})" in doc, name
    assert len(re.findall(r"^\s*- [a-z_]+ \((?:error|warning)\)", doc, re.M)) == 21


def test_artifact_file_lookup(seed5):
    sub = seed5["subject"]

    def ids(**filters):
        return sorted(r["artifact_id"] for r in call("get_artifacts", **filters)["rows"])

    assert ids(relative_path=f"{sub}/s1/raw_1.dat") == [seed5["art1"]]
    # Windows separators and stray whitespace are normalised, as on insert,
    # and so are doubled '/', '.' segments and a trailing '/'.
    assert ids(relative_path=f"  {sub}\\s1\\raw_1.dat\n") == [seed5["art1"]]
    assert ids(relative_path=f"./{sub}//s1/./raw_1.dat/\t") == [seed5["art1"]]
    assert ids(relative_path=f"{sub}/s1/bs.dat") == [seed5["art_bs"]]
    assert ids(relative_path=f"{sub}/s1/RAW_1.dat") == []
    assert ids(relative_path=f"{sub}/s1/raw_1.dat",
               storage_root_id=int(seed5["root"])) == [seed5["art1"]]
    assert ids(relative_path=f"{sub}/s1/raw_1.dat", storage_root_id=int(seed5["root"]) + 1) == []
    active = sorted([seed5["art1"], seed5["art2"], seed5["art3"], seed5["art_bs"]])
    assert ids(relative_path_prefix=f"{sub}/s1/") == active
    assert ids(relative_path_prefix=f"{sub}\\s1\\") == active
    assert ids(relative_path_prefix=f"{sub}/s1/x") == sorted([seed5["art2"], seed5["art3"]])
    # LIKE wildcards in the prefix are literal characters.
    assert ids(relative_path_prefix=f"{sub}/s1/x%") == [seed5["art2"]]
    assert ids(relative_path_prefix=f"{sub}/s1/raw%") == []
    assert ids(relative_path_prefix=f"{sub}/s_/") == []
    assert ids(relative_path_prefix=f"{sub}/s1/", format="dat") == active
    assert ids(relative_path_prefix=f"{sub}/s1/", format="DAT") == []
    assert ids(relative_path_prefix=f"{sub}/s1/", active_only=False) == sorted(
        active + [seed5["art_r"]])
    assert ids(relative_path="null") == []
    for name in ("relative_path", "relative_path_prefix"):
        with pytest.raises(Exception, match="must not be empty"):
            call("get_artifacts", **{name: "  "})


def test_get_counts(seed, seed5):
    sub, proj = seed5["subject"], seed5["project"]

    def counts(question, **filters):
        res = call("get_counts", question=question, **filters)
        assert res["question"] == question and list(res)[-1] == "rows"
        return res["rows"]

    assert counts("events_by_type", subject_id=sub) == [{"event_type": "recording", "n": 3}]
    assert counts("events_by_type", subject_id=sub, active_only=False) == [
        {"event_type": "recording", "n": 4}]
    assert counts("events_by_type", project_id=proj.upper()) == [{"event_type": "recording", "n": 3}]
    assert counts("artifacts_by_role", subject_id=sub) == [
        {"role": "raw", "n": 2, "total_size_bytes": "150", "n_with_size": 2},
        {"role": None, "n": 2, "total_size_bytes": None, "n_with_size": 0}]
    assert counts("artifacts_by_role", project_id=proj, active_only=False)[0] == {
        "role": "raw", "n": 3, "total_size_bytes": "1150", "n_with_size": 3}
    assert counts("subjects_by_project_species", project_id=proj) == [
        {"project_id": proj, "project_name": f"mcpv-{seed5['tag']}", "species_code": None, "n": 1}]
    assert counts("sessions_per_subject", subject_id=sub) == [{"subject_id": sub, "n": 2}]
    assert {r["subject_id"]: r["n"] for r in counts("sessions_per_subject",
                                                    project_id=seed["project"])} == {
        seed["subject"]: 1, seed["subject2"]: 1}
    tags = {r["tag"]: r["n"] for r in counts("current_tags_by_tag", entity_kind="event",
                                             limit=1000)}
    assert tags[seed["topic"]] == 1
    variables = {(r["entity_kind"], r["variable"]): r for r in counts(
        "current_variables_by_variable", limit=1000)}
    depth = variables[("session", seed5["depth"])]
    assert (depth["n"], depth["min_value_num"], depth["max_value_num"], depth["units"]) == (
        2, "900", "1250.25", "um")
    assert variables[("event", seed5["depth"])]["n"] == 1
    every = {(r["entity_kind"], r["variable"]): r["n"] for r in counts(
        "current_variables_by_variable", active_only=False, limit=1000)}
    assert every[("event", seed5["depth"])] == 2
    with pytest.raises(Exception, match="Unknown question"):
        call("get_counts", question="lab.event")
    with pytest.raises(Exception, match="does not take project_id"):
        call("get_counts", question="current_tags_by_tag", project_id=proj)
    with pytest.raises(Exception, match="not one"):
        call("get_counts", question="events_by_type", project_id="mcp")
    with pytest.raises(Exception, match="entity kind"):
        call("get_counts", question="current_tags_by_tag", entity_kind="person")


def test_pageable_key_columns_are_not_null(seed):
    import psycopg

    # A NULL in a keyset column would make the page predicate skip rows.
    tables = {"event": db.ORDER_BY_EVENT, "artifact": db.ORDER_BY_ARTIFACT,
              "artifact_verification": db.ORDER_BY_VERIFICATION, "subject": db.ORDER_BY_SUBJECT,
              "session": db.ORDER_BY_SESSION, "tag_assignment": db.ORDER_BY_TAG_ASSIGNMENT,
              "variable_value": db.ORDER_BY_VARIABLE_VALUE,
              "protocol_assignment": db.ORDER_BY_PROTOCOL_ASSIGNMENT}
    with psycopg.connect(dbname=TEST_DB) as conn:
        for table, order in tables.items():
            for column, _, _ in db.PAGE_KEYS[order]:
                nullable = conn.execute(
                    "SELECT is_nullable FROM information_schema.columns WHERE table_schema = "
                    "'lab' AND table_name = %s AND column_name = %s", [table, column]).fetchone()
                assert nullable == ("NO",), (table, column)


def test_persons_carry_db_login(seed):
    row = call("get_persons", person_id=seed["person"])["rows"][0]
    assert "db_login" in row and row["db_login"] is None


def test_dispositions_say_where_a_file_is(seed):
    """A file replaced at its path leaves present_only=True; its row stays active."""
    import psycopg

    tag = uuid.uuid4().hex[:8]
    with psycopg.connect(dbname=TEST_DB, autocommit=True) as conn:
        q = conn.execute
        root = q("SELECT storage_root_id FROM lab.artifact WHERE artifact_id = %s",
                 [seed["artifact"]]).fetchone()[0]
        path = f"{seed['subject']}/s1/out-{tag}.mat"

        def artifact(checksum):
            return str(q("INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, "
                         "relative_path, checksum) VALUES (%s, %s, %s, %s) RETURNING artifact_id",
                         [seed["sep"], root, path, checksum]).fetchone()[0])

        old = artifact(uuid.uuid4().hex + uuid.uuid4().hex)
        new = artifact(uuid.uuid4().hex + uuid.uuid4().hex)
        q("INSERT INTO lab.artifact_disposition (artifact_id, disposition, "
          "successor_artifact_id, occurred_at) VALUES (%s, 'replaced', %s, now())", [old, new])

    present = {r["artifact_id"] for r in call(
        "get_artifacts", relative_path=path, present_only=True)["rows"]}
    active = {r["artifact_id"] for r in call("get_artifacts", relative_path=path)["rows"]}
    assert present == {new} and active == {old, new}
    log = call("get_artifact_dispositions", artifact_id=old)["rows"]
    assert [(r["disposition"], r["successor_artifact_id"]) for r in log] == [("replaced", new)]
    assert log[0]["recorded_login"]
    latest = call("get_artifact_dispositions", artifact_id=old, latest_per_file=True)["rows"]
    assert latest[0]["disposed_artifact_id"] == old
    assert call("get_artifact_dispositions", artifact_id=new)["row_count"] == 0
    assert call("get_artifact_dispositions", disposition="replaced", limit=1000)["row_count"] >= 1
    with pytest.raises(Exception, match="disposition must be"):
        call("get_artifact_dispositions", disposition="lost")
    with pytest.raises(Exception, match="present_only"):
        call("get_artifacts", present_only=True, active_only=False)



@pytest.fixture(scope="module")
def seed_scan(seed):
    """Two listed directories, a finished and an unfinished run, memory rows of every status."""
    import psycopg

    tag = uuid.uuid4().hex[:8]
    ids = {"tag": tag}
    with psycopg.connect(dbname=TEST_DB, autocommit=True) as conn:
        q = conn.execute
        root = ids["root"] = q("INSERT INTO lab.storage_root (name) VALUES (%s) RETURNING root_id",
                               [f"nass-{tag}"]).fetchone()[0]
        # The seed's registered file: a 'registered' memory row must name a real artifact.
        art_root, art_path = q("SELECT storage_root_id, relative_path FROM lab.artifact "
                               "WHERE artifact_id = %s", [seed["artifact"]]).fetchone()
        ids["art_root"], ids["art_path"] = art_root, art_path

        def directory(path, layout, mode, interval=60):
            return q("INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, "
                     "time_zone, scan_interval_min, window_start, window_end, mode) "
                     "VALUES (%s, %s, %s, 'America/New_York', %s, '22:00', '06:00', %s) "
                     "RETURNING scan_directory_id", [root, path, layout, interval, mode]
                     ).fetchone()[0]

        ids["dir_a"] = directory(f"rigA_{tag}", "epsych", "report")
        ids["dir_b"] = directory(f"rigB_{tag}", "intan", "off", 120)

        def run(directory_id, command, mode, result=None):
            run_id = q("INSERT INTO lab.scan_run (scan_directory_id, command, mode, tool_version) "
                       "VALUES (%s, %s, %s, 'test') RETURNING scan_run_id",
                       [directory_id, command, mode]).fetchone()[0]
            if result:
                q("INSERT INTO lab.scan_run_result (scan_run_id, outcome, files_listed, "
                  "files_held, message) VALUES (%s, %s, %s, %s, %s)", [run_id, *result])
            return run_id

        ids["run1"] = run(ids["dir_a"], "apply", "report", ("ok", 5, 1, "first"))
        ids["run2"] = run(ids["dir_a"], "run", "report", ("failed", 0, 0, "second"))
        ids["run3"] = run(ids["dir_a"], "run", "report")        # no result: unfinished

        def memory(run_id, path, status, **extra):
            ids[f"f_{status}_{path[-6:]}"] = q(
                "INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, "
                "size_bytes, mtime_ns, group_key, status, reason_code, reason, artifact_id) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING scan_file_id",
                [run_id, extra.get("root", root), path,
                 None if status == "cleared" else 10,
                 None if status == "cleared" else extra.get("mtime_ns", 1),
                 extra.get("group"), status, extra.get("code"), extra.get("reason"),
                 extra.get("artifact")]).fetchone()[0]

        base = f"rigA_{tag}"
        memory(ids["run1"], f"{base}/g1/a.dat", "pending", group="g1")
        memory(ids["run2"], f"{base}/g1/a.dat", "held", group="g1", code="late",
               reason="changed")          # the log has two rows for a.dat
        memory(ids["run2"], f"{base}/g2/b_c.dat", "pending", group="g2",
               mtime_ns=SCAN_MTIME_NS)
        memory(ids["run2"], f"{base}/g2/bXc.dat", "held", group="g2", code="odd")
        memory(ids["run2"], f"{base}/g3/gone.dat", "cleared")
        memory(ids["run2"], art_path, "registered", root=art_root, group="g4",
               artifact=seed["artifact"])
    return {k: str(v) for k, v in ids.items()}


def test_scan_file_mtime_ns_is_text_with_every_digit(seed_scan):
    """A bigint above 2**53 is not exact in a double: mtime_ns goes out as its
    digits, in the structured result and in the text content alike."""
    assert SCAN_MTIME_NS > 2**53 and float(SCAN_MTIME_NS) != SCAN_MTIME_NS
    root = int(seed_scan["root"])
    rows = call("get_scan_files", storage_root_id=root)["rows"]
    by_path = {r["relative_path"].rsplit("/", 1)[-1]: r for r in rows}
    assert by_path["b_c.dat"]["mtime_ns"] == str(SCAN_MTIME_NS)
    assert by_path["a.dat"]["mtime_ns"] == "1"            # every value, not only large ones
    assert by_path["gone.dat"]["mtime_ns"] is None        # NULL stays null
    log = call("get_scan_files", storage_root_id=root, latest_per_file=False)["rows"]
    assert {type(r["mtime_ns"]) for r in log} <= {str, type(None)}
    # What a client reads: the JSON text. No number in it is the mtime.
    result = asyncio.run(app.call_tool("get_scan_files", {"storage_root_id": root}))
    blocks = result[0] if isinstance(result, tuple) else result
    text = "".join(b.text for b in blocks)
    assert '"mtime_ns": "%d"' % SCAN_MTIME_NS in text or '"mtime_ns":"%d"' % SCAN_MTIME_NS in text
    as_doubles = json.loads(text, parse_int=float)
    as_doubles = as_doubles.get("result", as_doubles)
    assert {r["mtime_ns"] for r in as_doubles["rows"]} >= {str(SCAN_MTIME_NS), "1", None}


def test_scan_directories_filters_and_schedule(seed_scan):
    s = seed_scan
    rows = call("get_scan_directories", storage_root_id=int(s["root"]))["rows"]
    assert [r["scan_directory_id"] for r in rows] == [int(s["dir_a"]), int(s["dir_b"])]
    a = next(r for r in rows if r["scan_directory_id"] == int(s["dir_a"]))
    assert a["mode"] == "report" and a["window_start_text"] == "22:00"
    assert a["window_end_text"] == "06:00" and a["time_zone"] == "America/New_York"
    assert a["last_run_id"] == int(s["run3"]) and a["last_run_outcome"] is None
    assert a["is_running"] is True and a["is_due"] in (True, False)
    assert a["n_pending"] == 1 and a["n_held"] == 2
    one = call("get_scan_directories", scan_directory_id=int(s["dir_b"]))["rows"]
    assert len(one) == 1 and one[0]["mode"] == "off" and one[0]["is_due"] is False
    off = call("get_scan_directories", storage_root_id=int(s["root"]), mode="off")["rows"]
    assert [r["scan_directory_id"] for r in off] == [int(s["dir_b"])]
    due = call("get_scan_directories", due_only=True)["rows"]
    assert all(r["is_due"] for r in due)
    assert all(r["is_overdue"] for r in call("get_scan_directories", overdue_only=True)["rows"])
    with pytest.raises(Exception, match="mode must be"):
        call("get_scan_directories", mode="on")


def test_scan_runs_join_their_result_newest_first(seed_scan):
    s = seed_scan
    res = call("get_scan_runs", scan_directory_id=int(s["dir_a"]))
    assert [r["scan_run_id"] for r in res["rows"]] == [int(s["run3"]), int(s["run2"]), int(s["run1"])]
    assert list(res)[:3] == ["row_count", "limit", "truncated"] and "next_cursor" in res
    unfinished, failed, ok = res["rows"]
    assert unfinished["outcome"] is None and unfinished["finished_at"] is None
    assert failed["outcome"] == "failed" and failed["message"] == "second"
    assert ok["files_listed"] == 5 and ok["files_held"] == 1 and ok["details"] == "{}"
    assert call("get_scan_runs", scan_directory_id=int(s["dir_a"]), outcome="ok")["rows"][0][
        "scan_run_id"] == int(s["run1"])
    by_command = call("get_scan_runs", scan_directory_id=int(s["dir_a"]), command="apply")["rows"]
    assert [r["scan_run_id"] for r in by_command] == [int(s["run1"])]
    assert call("get_scan_runs", scan_directory_id=int(s["dir_b"]))["row_count"] == 0
    future = call("get_scan_runs", scan_directory_id=int(s["dir_a"]),
                  started_from="2999-01-01")
    past = call("get_scan_runs", scan_directory_id=int(s["dir_a"]), started_before="2000-01-01")
    assert future["row_count"] == past["row_count"] == 0
    assert call("get_scan_runs", scan_directory_id=int(s["dir_a"]),
                started_from="2000-01-01", started_before="2999-01-01")["row_count"] == 3
    page = call("get_scan_runs", scan_directory_id=int(s["dir_a"]), limit=2)
    assert page["truncated"] and page["row_count"] == 2
    rest = call("get_scan_runs", scan_directory_id=int(s["dir_a"]), limit=2,
                cursor=page["next_cursor"])
    assert [r["scan_run_id"] for r in rest["rows"]] == [int(s["run1"])] and not rest["truncated"]
    with pytest.raises(Exception, match="outcome must be"):
        call("get_scan_runs", outcome="done")
    with pytest.raises(Exception, match="command must be"):
        call("get_scan_runs", command="scan")
    with pytest.raises(Exception, match="cursor"):
        call("get_scan_runs", cursor="abc")


def test_scan_files_latest_versus_log_and_filters(seed_scan):
    s = seed_scan
    root, base = int(s["root"]), f"rigA_{s['tag']}"
    latest = call("get_scan_files", storage_root_id=root)["rows"]
    states = {r["relative_path"]: r["status"] for r in latest}
    assert states == {f"{base}/g1/a.dat": "held", f"{base}/g2/b_c.dat": "pending",
                      f"{base}/g2/bXc.dat": "held", f"{base}/g3/gone.dat": "cleared"}
    log = call("get_scan_files", storage_root_id=root, latest_per_file=False)["rows"]
    assert len(log) == 5 and [r["scan_file_id"] for r in log] == sorted(
        (r["scan_file_id"] for r in log), reverse=True)
    assert [r["status"] for r in call("get_scan_files", storage_root_id=root,
                                      relative_path=f"{base}/g1/a.dat",
                                      latest_per_file=False)["rows"]] == ["held", "pending"]
    held = call("get_scan_files", storage_root_id=root, status="held")["rows"]
    assert {r["relative_path"] for r in held} == {f"{base}/g1/a.dat", f"{base}/g2/bXc.dat"}
    assert [r["reason_code"] for r in call("get_scan_files", storage_root_id=root,
                                           reason_code="late")["rows"]] == ["late"]
    assert call("get_scan_files", storage_root_id=root, group_key="g2")["row_count"] == 2
    assert call("get_scan_files", storage_root_id=root, scan_run_id=int(s["run1"]),
                latest_per_file=False)["row_count"] == 1
    # Windows spelling and whitespace are normalised as for artifacts.
    assert call("get_scan_files", storage_root_id=root,
                relative_path=f" {base}\\g1\\a.dat ")["row_count"] == 1
    # "_" and "%" in a prefix are literal: g2/b_c matches only that file.
    assert [r["relative_path"] for r in call(
        "get_scan_files", storage_root_id=root,
        relative_path_prefix=f"{base}/g2/b_")["rows"]] == [f"{base}/g2/b_c.dat"]
    assert call("get_scan_files", storage_root_id=root,
                relative_path_prefix=f"{base}/g%")["row_count"] == 0
    assert call("get_scan_files", storage_root_id=root,
                relative_path_prefix=f"{base}/g")["row_count"] == 4
    registered = call("get_scan_files", storage_root_id=int(s["art_root"]),
                      relative_path=s["art_path"], status="registered")["rows"]
    assert len(registered) == 1 and registered[0]["artifact_id"]
    with pytest.raises(Exception, match="status must be"):
        call("get_scan_files", status="done")
    with pytest.raises(Exception, match="must not be empty"):
        call("get_scan_files", relative_path_prefix="  ")


def test_scan_files_page_and_limit(seed_scan):
    s = seed_scan
    root = int(s["root"])
    page = call("get_scan_files", storage_root_id=root, limit=3)
    assert page["row_count"] == 3 and page["truncated"] and page["next_cursor"]
    rest = call("get_scan_files", storage_root_id=root, limit=3, cursor=page["next_cursor"])
    assert rest["row_count"] == 1 and not rest["truncated"]
    seen = {r["scan_file_id"] for r in page["rows"] + rest["rows"]}
    assert len(seen) == 4
    assert call("get_scan_files", limit=10**9)["limit"] == db.MAX_LIMIT


def test_the_path_filter_spells_a_path_as_the_database_does():
    import psycopg
    from caraslabdb_mcp.tools.artifacts import normalized_path
    cases = ["a/b", "a\\b", " a/b ", "\ta/b\r\n", "a//b", "a///b//c", "./a", "././a/b",
             "a/./b", "a/././b", "a/.", "a/b/", "a//", ".", "./", "/a", "a/../b",
             "C:\\x", "a/.b/c", "a/b./c", "a/..", "\x0ba\x0c", "a/ b /c", "a\u00a0"]
    with psycopg.connect(dbname=TEST_DB, autocommit=True) as conn:
        for given in cases:
            stored = conn.execute("SELECT lab.fn_normalized_path(%s)", [given]).fetchone()[0]
            assert normalized_path(given) == stored, given


# ---------------------------------------------------------------------------
# The breeding colony and IACUC protocols
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def seed_colony(seed):
    """A pair with a litter, two protocols (one expired) and an assignment log.

    PUP1 was on the old protocol and moved to the new one; PUP2 is on the old
    one, its assignment to the new one withdrawn; neither is endpointed.
    """
    import psycopg

    tag = uuid.uuid4().hex[:8]
    ids = {"dam": f"BF-{tag}", "sire": f"BM-{tag}", "pup1": f"PUP1-{tag}",
           "pup2": f"PUP2-{tag}", "pair": f"P-{tag}", "litter": f"L-{tag}",
           "old": f"R-OLD-{tag}", "new": f"R-NEW-{tag}"}
    with psycopg.connect(dbname=TEST_DB, autocommit=True) as conn:
        q = conn.execute
        for key in ("dam", "sire", "pup1", "pup2"):
            q("INSERT INTO lab.subject (subject_id, project_id, species_code) "
              "VALUES (%s, %s, 'meriones_unguiculatus')", [ids[key], seed["project"]])
        q("INSERT INTO lab.breeder_pair (pair_code, dam_subject_id, sire_subject_id) "
          "VALUES (%s, %s, %s)", [ids["pair"], ids["dam"], ids["sire"]])
        q("INSERT INTO lab.litter (litter_id, pair_code, litter_number, born_on, n_pups) "
          "VALUES (%s, %s, 1, '2025-05-01', 1)", [ids["litter"], ids["pair"]])
        q("INSERT INTO lab.protocol (code, title, approved_on, expires_on) VALUES "
          "(%s, 'Old', '2019-06-26', '2022-06-25'), (%s, 'New', '2025-06-26', '2099-06-25')",
          [ids["old"], ids["new"]])
        q("INSERT INTO lab.protocol_species_limit (protocol_code, species_code, approved_n) "
          "VALUES (%s, 'meriones_unguiculatus', 5)", [ids["new"]])

        def assign(subject, code, on=None):
            return q("SELECT lab.fn_assign_protocol(%s, %s, %s::date)",
                     [ids[subject], ids[code], on]).fetchone()[0]

        ids["a1"] = assign("pup1", "old")
        ids["a2"] = assign("pup1", "new", "2025-07-01")
        ids["a3"] = assign("pup2", "old")
        ids["a4"] = assign("pup2", "new")
        q("SELECT lab.fn_withdraw_protocol_assignment(%s, 'entered for the wrong animal')",
          [ids["a4"]])
    return {k: str(v) for k, v in ids.items()}


def test_breeder_pairs_and_litters(seed_colony):
    c = seed_colony
    for subject in (c["dam"], c["sire"]):
        rows = call("get_breeder_pairs", subject_id=subject)["rows"]
        assert [r["pair_code"] for r in rows] == [c["pair"]], subject
    assert call("get_breeder_pairs", subject_id=c["pup1"])["row_count"] == 0
    assert call("get_breeder_pairs", pair_code=c["pair"], subject_id=c["dam"])["row_count"] == 1
    assert call("get_breeder_pairs", pair_code=c["pair"].lower())["row_count"] == 0
    rows = call("get_litters", pair_code=c["pair"])["rows"]
    assert [(r["litter_id"], r["litter_number"], r["n_pups"]) for r in rows] == [
        (c["litter"], 1, 1)]
    assert call("get_litters", litter_id=c["litter"])["rows"][0]["pair_code"] == c["pair"]


def test_protocols_say_whether_they_have_expired(seed_colony):
    c = seed_colony
    rows = {r["code"]: r for r in call("get_protocols", limit=1000)["rows"]}
    assert rows[c["old"]]["is_expired"] is True and rows[c["new"]]["is_expired"] is False
    one = call("get_protocols", code=c["old"])
    assert one["row_count"] == 1 and list(one["rows"][0])[-1] == "is_expired"


def test_project_locks(seed):
    import psycopg

    with psycopg.connect(dbname=TEST_DB, autocommit=True) as conn:
        def q(sql, *params):
            return conn.execute(sql, params).fetchone()[0]

        name = f"locked {uuid.uuid4().hex[:8]}"
        pid = str(q("INSERT INTO lab.project (name) VALUES (%s) RETURNING project_id", name))
        assert call("get_project_locks", project_id=pid)["row_count"] == 0
        q("SELECT lab.fn_lock_project(%s, 'first')", pid)
        q("SELECT lab.fn_unlock_project(%s)", pid)
        assert call("get_project_locks", project_id=pid)["row_count"] == 0
        q("SELECT lab.fn_lock_project(%s, 'published')", pid)
        now = call("get_project_locks", project_id=pid)["rows"]
        assert [(r["project_id"], r["note"]) for r in now] == [(pid, "published")]
        assert now[0]["locked_login"] and now[0]["locked_at"]
        log = call("get_project_locks", project_id=pid, current_only=False)["rows"]
        assert [(r["op"], r["note"]) for r in log] == [
            ("lock", "first"), ("unlock", None), ("lock", "published")]
        assert log[-1]["lock_id"] == now[0]["lock_id"]
        q("SELECT lab.fn_unlock_project(%s)", pid)


def test_protocol_assignments_current_and_history(seed_colony):
    c = seed_colony
    now = call("get_protocol_assignments", subject_id=c["pup1"])["rows"]
    assert [(r["assignment_id"], r["protocol_code"]) for r in now] == [(int(c["a2"]), c["new"])]
    # PUP2's assignment to the new protocol was withdrawn: it is on the old one.
    on_new = call("get_protocol_assignments", protocol_code=c["new"])["rows"]
    assert [r["subject_id"] for r in on_new] == [c["pup1"]]
    history = call("get_protocol_assignments", subject_id=c["pup2"], current_only=False)["rows"]
    assert [(r["assignment_id"], r["is_withdrawn"], r["is_current"]) for r in history] == [
        (int(c["a3"]), False, True), (int(c["a4"]), True, False)]
    assert history[1]["withdrawal_reason"] == "entered for the wrong animal"
    assert history[0]["assigned_on"] is None            # not recorded, not made up
    # The log pages in its order: every row once.
    rows = page_through("get_protocol_assignments", protocol_code=c["old"], current_only=False)
    assert [r["assignment_id"] for r in rows] == [int(c["a1"]), int(c["a3"])]


def test_protocol_usage_and_integrity(seed_colony):
    c = seed_colony
    usage = call("get_protocol_usage", protocol_code=c["new"])["rows"]
    assert [(r["species_code"], r["approved_n"], r["n_ever_assigned"], r["n_current_alive"],
             r["n_remaining"]) for r in usage] == [("meriones_unguiculatus", 5, 1, 1, 4)]
    usage = call("get_protocol_usage", protocol_code=c["old"],
                 species_code="meriones_unguiculatus")["rows"]
    assert [(r["approved_n"], r["n_ever_assigned"], r["n_current_alive"]) for r in usage] == [
        (None, 2, 1)]
    report = call("get_integrity_report", limit=1000)["rows"]
    expired = [r for r in report if r["check_name"] == "subject_protocol_expired"
               and r["subject"] in (c["pup1"], c["pup2"])]
    assert [(r["severity"], r["subject"]) for r in expired] == [("error", c["pup2"])]
    unlimited = [r for r in report if r["check_name"] == "protocol_limit_exceeded"
                 and r["subject"] == c["old"]]
    assert [r["severity"] for r in unlimited] == ["warning"]


# -- Exact values, the strict role rule, and the stdio protocol ----------------

@pytest.fixture(scope="module")
def seed_exact(seed):
    """A recording whose values a float would change: digits, scale, keys with spaces."""
    import psycopg

    tag = seed["tag"]
    subject = f"MCPX-{tag}"
    with psycopg.connect(dbname=TEST_DB, autocommit=True) as conn:
        q = conn.execute
        root = q("SELECT root_id FROM lab.storage_root WHERE name = %s", [f"nas-{tag}"]).fetchone()[0]
        q("INSERT INTO lab.subject (subject_id, project_id) VALUES (%s, %s)", [subject, seed["project"]])
        sess = q("INSERT INTO lab.session (subject_id, label, storage_root_id, relative_path) "
                 "VALUES (%s, 's1', %s, %s) RETURNING session_id",
                 [subject, root, f"{subject}/s1"]).fetchone()[0]
        with conn.transaction():
            event = q("INSERT INTO lab.event (event_type, session_id, occurred_at, attributes) "
                      "VALUES ('recording', %s, '2026-09-07 10:00-04', "
                      "'{\"probe depth\": 1.50, \"n\": [7], \"big\": 12345678901234567890.123}') "
                      "RETURNING event_id", [sess]).fetchone()[0]
            q("INSERT INTO lab.recording_event (event_id, sample_rate_hz, duration_s, hardware_config) "
              "VALUES (%s, 30000.50, 12345678901234567890.1230, "
              "'{\"gain\": 1.50, \"tiny\": 0.000000000000000000001}')", [event])
        attributes, hardware = q("SELECT e.attributes::text, r.hardware_config::text "
                                 "FROM lab.event e JOIN lab.recording_event r USING (event_id) "
                                 "WHERE event_id = %s", [event]).fetchone()
    return {"subject": subject, "event": str(event), "attributes": attributes,
            "hardware_config": hardware}


def _exact(row, seed_exact):
    assert row["sample_rate_hz"] == "30000.50"
    assert row["duration_s"] == "12345678901234567890.1230"
    # json/jsonb: the text PostgreSQL prints, every digit and every key kept.
    assert row["attributes"] == seed_exact["attributes"]
    assert row["hardware_config"] == seed_exact["hardware_config"]
    assert "1.50" in row["attributes"] and "12345678901234567890.123" in row["attributes"]
    assert '"probe depth"' in row["attributes"] and "0.000000000000000000001" in row["hardware_config"]


def test_numbers_and_json_values_are_returned_exactly(seed_exact):
    _exact(call("get_event_detail", event_id=seed_exact["event"]), seed_exact)
    row, = call("get_events", subject_id=seed_exact["subject"])["rows"]
    assert row["attributes"] == seed_exact["attributes"]


@pytest.fixture
def strict(monkeypatch):
    """--require-read-only-role for the tests in-process; the connection is reopened."""
    db._discard_conn()
    monkeypatch.setattr(db, "REQUIRE_READ_ONLY_ROLE", True)
    yield
    db._discard_conn()


def test_strict_mode_refuses_a_login_that_can_write(seed, strict):
    for _ in range(2):                    # and keeps refusing: nothing is cached
        with pytest.raises(Exception, match="--require-read-only-role"):
            call("get_species")
    assert db._conn is None


def test_strict_mode_serves_a_login_that_inherits_lab_ro(seed, ro_login, strict):
    assert call("get_species")["row_count"] >= 1
    assert db.role_warning is None


def _over_stdio(server_args, steps):
    """Start the server as a client does (a process, stdio) and run `steps(session)`."""
    import sys

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def run():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "caraslabdb_mcp.server", *server_args],
            env=dict(os.environ))
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await steps(session)
    return asyncio.run(run())


def test_over_stdio_a_lab_ro_login_gets_exact_text_and_read_only_tools(seed_exact, ro_login):
    async def steps(session):
        tools = (await session.list_tools()).tools
        result = await session.call_tool("get_event_detail", {"event_id": seed_exact["event"]})
        return tools, result

    tools, result = _over_stdio(["--require-read-only-role", "--conninfo", f"dbname={TEST_DB}"],
                                steps)
    assert len(tools) == 43
    assert all(t.annotations and t.annotations.readOnlyHint is True
               and t.annotations.destructiveHint is False for t in tools)
    assert not result.isError
    text, = [c.text for c in result.content]
    _exact(json.loads(text), seed_exact)
    # The text itself carries the digits: a client that passes it on unchanged
    # (rather than decoding and re-encoding it) loses nothing.
    assert '"sample_rate_hz": "30000.50"' in text


def test_over_stdio_strict_mode_refuses_a_login_that_can_write(seed):
    async def steps(session):
        return await session.call_tool("get_species", {})

    result = _over_stdio(["--require-read-only-role"], steps)
    assert result.isError
    assert "--require-read-only-role" in " ".join(c.text for c in result.content)

"""The client against a real database (see conftest.py for how to run these)."""

import datetime
import decimal
import pathlib
import runpy
import uuid
import warnings

import psycopg
import pytest

from caraslabdb import CarasLabDB, CarasLabDBWarning, JsonText, Rows

from conftest import TEST_DB, World, connect, raises, sha, unique, when

pytestmark = pytest.mark.skipif(not TEST_DB, reason="CARASLABDB_TEST_DB not set")


REPO = pathlib.Path(__file__).resolve().parents[2]


def new_id():
    return str(uuid.uuid4())


# ---------------------------------------------------------------------------
# Connection, schema version, the current person
# ---------------------------------------------------------------------------

def test_connects_and_reads_the_schema_version(db):
    assert db.is_open() and db.schema_version == CarasLabDB.SCHEMA_VERSION_EXPECTED
    assert db.run_query("SELECT %s::int + 1 AS n", [41])[0]["n"] == 42
    db.disconnect()
    assert not db.is_open()


def test_another_schema_version_is_refused(monkeypatch):
    monkeypatch.setattr(CarasLabDB, "SCHEMA_VERSION_EXPECTED", 999)
    with raises("schemaVersionMismatch"):
        connect()
    with pytest.warns(CarasLabDBWarning) as caught:
        client = CarasLabDB(dbname=TEST_DB, allow_schema_mismatch=True)
    assert "schemaVersionMismatch" in [w.message.identifier for w in caught]
    client.disconnect()


def test_schema_must_be_a_plain_identifier():
    with raises("invalidSchema"):
        CarasLabDB(dbname=TEST_DB, schema="lab; DROP SCHEMA lab")


def test_the_current_person(db):
    name = "Dana " + unique()
    email = unique("Dana.") + "@Lab.Test"
    person = db.add_person(full_name=name, email=email)
    with warnings.catch_warnings():
        warnings.simplefilter("error")          # naming a person: no warning
        assert CarasLabDB(dbname=TEST_DB, person_email=email.upper()).current_person_id == person
        assert CarasLabDB(dbname=TEST_DB, person_name=name).current_person_id == person
        assert CarasLabDB(dbname=TEST_DB,
                          person_id=person.upper()).current_person_id == person
    with raises("personNotFound"):
        connect(person_email="nobody@lab.test")
    with raises("personNotFound"):
        connect(person_id=new_id())
    db.add_person(full_name=name)
    with raises("personAmbiguous"):
        connect(person_name=name)
    with pytest.warns(CarasLabDBWarning, match="noCurrentPerson"):
        CarasLabDB(dbname=TEST_DB)
    assert db.get_persons(email=email.lower()).column("person_id") == [person]


def test_a_login_mapped_to_a_person_needs_to_name_nobody(db):
    login = unique("pytest_")
    person = db.add_person(full_name="Mapped " + login)
    db.run_command(f"CREATE ROLE {login} LOGIN PASSWORD 'pw-{login}' IN ROLE lab_rw")
    try:
        db.run_command("UPDATE lab.person SET db_login = %s WHERE person_id = %s",
                       [login, person])
        world = World(db)
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            member = CarasLabDB(dbname=TEST_DB, user=login, password="pw-" + login)
        assert member.current_person_id == person
        event = member.add_husbandry_event(subject_id=world.subject, occurred_at=when(),
                                           measure="weight", weight_g=70)
        row = member.get_events(event_id=event)[0]
        assert row["recorded_by"] == person and row["recorded_login"] == login

        # lab_rw may read the list of directories to search, not change it.
        assert member.can_edit_scan_directories() == {
            "insert": False, "update": False, "login": login}
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            member.add_scan_directory(storage_root_id=world.root, relative_path="rig1/x",
                                      layout="epsych", time_zone="America/New_York",
                                      scan_interval_min=60)
        assert isinstance(member.get_scan_directories(), Rows)
        member.disconnect()
    finally:
        db.run_command("UPDATE lab.person SET db_login = NULL WHERE person_id = %s", [person])
        db.run_command(f"REVOKE ALL ON DATABASE {TEST_DB} FROM {login}")
        db.run_command(f"DROP ROLE {login}")


def test_a_connection_given_must_autocommit(db):
    conninfo = db.connection.info.dsn + " password=" + (db.connection.info.password or "")
    with psycopg.connect(conninfo) as plain:
        with raises("connectionNotAutocommit"):
            CarasLabDB(connection=plain)
    with psycopg.connect(conninfo, autocommit=True) as shared:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", CarasLabDBWarning)
            with CarasLabDB(connection=shared) as client:
                assert client.schema_version == 1
        assert not shared.closed            # a connection given is left open by `with`
        # The caller's own cursors still read a uuid as a UUID.
        value = shared.execute("SELECT gen_random_uuid()").fetchone()[0]
        assert isinstance(value, uuid.UUID)


def test_timeouts_and_time_zone():
    client = connect(statement_timeout=2.5, lock_timeout=0, time_zone="America/New_York")
    assert client.run_query("SHOW statement_timeout")[0]["statement_timeout"] == "2500ms"
    assert client.run_query("SHOW lock_timeout")[0]["lock_timeout"] == "0"
    stamp = client.run_query("SELECT timestamptz '2026-07-02 14:00:00+00' AS t")[0]["t"]
    assert stamp == when(10) and str(stamp.tzinfo) == "America/New_York"


# ---------------------------------------------------------------------------
# Reference tables, projects, subjects, sessions
# ---------------------------------------------------------------------------

def test_reference_tables(db):
    code = unique("sp_")
    assert db.add_species(code=code, common_name="Test species") == code
    assert code in db.get_species().column("code")
    probe = db.add_probe(manufacturer="NeuroNexus", model="A1x32", n_channels=32,
                         geometry={"pitch_um": 50, "shanks": [1]})
    row = db.get_probes(probe_id=probe)[0]
    assert row["n_channels"] == 32 and row["geometry"] == {"pitch_um": 50, "shanks": [1]}
    assert db.get_probes(probe_id=db.add_probe())[0]["model"] is None
    name = unique("pipe-")
    pipeline = db.add_pipeline(name=name, repo_url="https://example.org/repo")
    assert db.get_pipelines(name=name).column("pipeline_id") == [pipeline]
    role = unique("role_")
    db.add_artifact_role(code=role, label="A role")
    system = unique("sys_")
    db.add_acquisition_system(code=system, label="A system")
    assert role in db.get_artifact_roles().column("code")
    assert system in db.get_acquisition_systems().column("code")
    assert "observation" in db.get_event_types().column("code")
    assert db.get_storage_roots().columns[:2] == ("root_id", "name")


def test_projects(world):
    db = world.db
    project = db.get_projects(project_id=world.project)[0]
    assert project["created_by"] == world.person and project["is_active"] is True
    other = db.add_project(name=unique("project-"), started_on=datetime.date(2026, 1, 2),
                           is_active=False)
    assert db.get_projects(project_id=other)[0]["started_on"] == datetime.date(2026, 1, 2)
    assert other not in db.get_projects(is_active=True).column("project_id")
    db.add_project_member(project_id=world.project, person_id=world.person, role="lead")
    assert db.get_project_members(project_id=world.project)[0]["role"] == "lead"
    link = db.add_project_artifact(project_id=world.project, title="Protocol", kind="url",
                                   uri="https://example.org/protocol")
    document = db.add_project_artifact(project_id=world.project, title="Notes",
                                       storage_root_id=world.root, relative_path="notes.docx")
    assert set(db.get_project_artifacts(project_id=world.project).column(
        "project_artifact_id")) == {link, document}
    assert db.get_project_artifacts(project_id=world.project, kind="url").column(
        "title") == ["Protocol"]
    with raises("invalidValue"):
        db.add_project_artifact(project_id=world.project, title="x", kind="pdf")
    with pytest.raises(psycopg.errors.CheckViolation):
        db.add_project_artifact(project_id=world.project, title="x", kind="url")


def test_projects_are_edited_in_place(world):
    db = world.db
    name = unique("project-")
    pid = db.add_project(name=name, description="first", protocol_ids="R-JAN-25-03",
                         notes="pilot", started_on=datetime.date(2026, 1, 5))
    row = db.get_projects(project_id=pid)[0]
    assert (row["protocol_ids"], row["notes"]) == ("R-JAN-25-03", "pilot")

    db.update_project(pid, name=name + " b", protocol_ids="R-JAN-25-03, IBC-1187",
                      is_active=False, clear=["notes", "started_on"])
    row = db.get_projects(project_id=pid)[0]
    assert (row["name"], row["protocol_ids"], row["description"]) == (
        name + " b", "R-JAN-25-03, IBC-1187", "first")
    assert row["is_active"] is False and row["notes"] is None and row["started_on"] is None
    with raises("clearAndSet"):
        db.update_project(pid, notes="x", clear="notes")
    with raises("invalidValue"):
        db.update_project(pid, clear="name")
    with raises("invalidValue"):
        db.update_project(pid, name="  ")
    with raises("projectNotFound"):
        db.update_project(new_id(), notes="x")
    with pytest.warns(CarasLabDBWarning, match="nothingToUpdate"):
        db.update_project(pid)

    # People: add, change the role, clear it, remove.
    db.add_project_member(project_id=pid, person_id=world.person, role="experimenter")
    db.update_project_member(project_id=pid, person_id=world.person, role="lead")
    assert db.get_project_members(project_id=pid)[0]["role"] == "lead"
    db.update_project_member(project_id=pid, person_id=world.person, role=" ")
    assert db.get_project_members(project_id=pid)[0]["role"] is None
    db.remove_project_member(project_id=pid, person_id=world.person)
    assert len(db.get_project_members(project_id=pid)) == 0
    with raises("projectMemberNotFound"):
        db.remove_project_member(project_id=pid, person_id=world.person)
    with raises("projectMemberNotFound"):
        db.update_project_member(project_id=pid, person_id=world.person, role="lead")
    with raises("invalidValue"):
        db.remove_project_member(project_id=pid, person_id=None)

    # Documents: a link becomes a file on lab storage.
    aid = db.add_project_artifact(project_id=pid, title="Surgery log", kind="google_sheet",
                                  uri="https://docs.google.com/spreadsheets/d/x")
    db.update_project_artifact(aid, title="Surgery log 2026", description="one row per surgery")
    db.update_project_artifact(aid, kind="file", storage_root_id=world.root,
                               relative_path="surgery-log.xlsx", clear="uri")
    row = db.get_project_artifacts(project_artifact_id=aid)[0]
    assert (row["title"], row["kind"], row["relative_path"], row["uri"]) == (
        "Surgery log 2026", "file", "surgery-log.xlsx", None)
    with pytest.raises(psycopg.errors.CheckViolation):
        db.update_project_artifact(aid, kind="url")
    with raises("invalidValue"):
        db.update_project_artifact(aid, kind="pdf")
    db.remove_project_artifact(aid)
    assert len(db.get_project_artifacts(project_id=pid)) == 0
    with raises("projectArtifactNotFound"):
        db.remove_project_artifact(aid)
    with raises("projectArtifactNotFound"):
        db.update_project_artifact(aid, title="x")

    # What was removed is kept in the history the database keeps.
    removed = db.run_query(
        "SELECT table_name FROM lab.row_history WHERE operation = 'DELETE' AND "
        "(row_key->>'project_id' = %s OR row_key->>'project_artifact_id' = %s) "
        "ORDER BY table_name", [pid, aid]).column("table_name")
    assert removed == ["project_artifact", "project_member"]


def test_project_badge(world, tmp_path):
    db = world.db
    svg = db.get_project_badge(world.project)
    assert svg == world.text("SELECT svg AS v FROM lab.project_badge WHERE project_id = %s",
                             [world.project])
    assert svg == world.text("SELECT lab.fn_project_badge_svg(project_id, design_no) AS v "
                             "FROM lab.project_badge WHERE project_id = %s", [world.project])
    assert svg.startswith("<svg ") and svg.endswith("</svg>")
    path = tmp_path / "badge.svg"
    path.write_bytes(b"an older file")
    assert db.get_project_badge(world.project.upper(), file=path) == svg
    assert path.read_bytes() == svg.encode("utf-8")
    with raises("projectNotFound"):
        db.get_project_badge(new_id())
    with raises("invalidValue"):
        db.get_project_badge("not a uuid")
    with raises("invalidValue"):
        db.get_project_badge(None)


def test_subjects_and_sessions(world):
    db = world.db
    subject = db.get_subjects(subject_id=world.subject)[0]
    assert subject["sex"] == "F" and subject["date_of_birth"] is None
    db.update_subject(world.subject, strain="Long-Evans", date_of_birth="2026-01-05",
                      notes="re-typed", sex="M")
    subject = db.get_subjects(subject_id=world.subject)[0]
    assert (subject["strain"], subject["sex"], subject["date_of_birth"], subject["notes"]) == (
        "Long-Evans", "M", datetime.date(2026, 1, 5), "re-typed")
    db.update_subject(world.subject, clear=["notes", "date_of_birth"])
    subject = db.get_subjects(subject_id=world.subject)[0]
    assert subject["notes"] is None and subject["date_of_birth"] is None
    assert subject["strain"] == "Long-Evans"
    with raises("clearAndSet"):
        db.update_subject(world.subject, notes="x", clear="notes")
    with raises("invalidValue"):
        db.update_subject(world.subject, clear="project_id")
    with raises("invalidValue"):
        db.update_subject(world.subject, sex="X")
    with raises("subjectNotFound"):
        db.update_subject("no-such-animal", strain="x")
    with pytest.warns(CarasLabDBWarning, match="nothingToUpdate"):
        db.update_subject(world.subject)
    # The change is in the history the database keeps.
    assert db.run_query("SELECT count(*) AS n FROM lab.row_history WHERE table_name = 'subject' "
                        "AND row_key->>'subject_id' = %s", [world.subject])[0]["n"] == 2

    minted = new_id()
    session = db.add_session(session_id=minted.upper(), subject_id=world.subject, label="s2",
                             storage_root_id=world.root, relative_path=f"{world.subject}/s2",
                             started_at=when(9), ended_at=when(10), rig="rig-A")
    assert session == minted
    db.update_session(session, rig="rig-B", notes="moved")
    db.update_session(session, clear="ended_at")
    row = db.get_sessions(session_id=session)[0]
    assert (row["rig"], row["notes"], row["ended_at"], row["started_at"]) == (
        "rig-B", "moved", None, when(9))
    assert db.get_sessions(subject_id=world.subject).column("label") == ["s1", "s2"]
    assert db.get_sessions(storage_root_id=world.root,
                           relative_path=f"{world.subject}/s2").column("session_id") == [session]
    with raises("sessionNotFound"):
        db.update_session(new_id(), rig="x")
    with raises("invalidValue"):
        db.add_subject(subject_id=unique("G-"), project_id=world.project, sex="male")


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------

def test_every_event_type_writes_its_base_and_detail_row(world):
    db, common = world.db, dict(subject_id=world.subject, occurred_at=when())
    probe = db.add_probe(model="A1x32")
    litter = unique("L-")      # a birth's litter is a row of lab.litter
    db.run_command("INSERT INTO lab.litter (litter_id) VALUES (%s)", [litter])
    made = {
        "birth": db.add_birth_event(litter_id=litter, birth_weight_g=4.2, **common),
        "surgery": db.add_surgery_event(procedure="craniotomy", hemisphere="R",
                                        stereotax_ap_mm=-4.2, surgeon_id=world.person,
                                        probe_id=probe, **common),
        "recording": db.add_recording_event(session_id=world.session, modality="ephys",
                                            sample_rate_hz=30000, n_channels=64,
                                            duration_s=1800.5, probe_id=probe,
                                            hardware_config={"gain": 0.195}, **common),
        "behavior": db.add_behavior_event(task="2AFC", trials_completed=240,
                                          performance=0.78, **common),
        "husbandry": db.add_husbandry_event(measure="weight", weight_g=72.4, **common),
        "endpoint": db.add_endpoint_event(method="perfusion", tissue_collected=True, **common),
        "histology": db.add_histology_event(technique="immunostain", stain="DAPI", **common),
        "analysis": db.add_analysis_event(pipeline_name="kilosort4", code_version="v4.0.1",
                                          parameters={"Th": [9, 3]}, started_at=when(10),
                                          finished_at=when(11), status="succeeded", **common),
    }
    for event_type, event_id in made.items():
        row = db.get_event_detail(event_id=event_id)
        assert len(row) == 1 and row.columns[:2] == ("event_id", "event_type")
        assert row[0]["event_type"] == event_type and row[0]["recorded_by"] == world.person
        assert row[0]["occurred_at"] == when() and row[0]["recorded_login"]
    assert db.get_event_detail(event_id=made["surgery"])[0]["stereotax_ap_mm"] == \
        decimal.Decimal("-4.2")
    assert db.get_event_detail(event_id=made["endpoint"])[0]["tissue_collected"] is True
    assert db.get_event_detail(event_id=made["analysis"])[0]["parameters"] == {"Th": [9, 3]}
    assert db.get_event_detail(event_id=made["recording"])[0]["hardware_config"] == {
        "gain": decimal.Decimal("0.195")}

    events = db.get_events(subject_id=world.subject)
    assert set(events.column("event_id")) == set(made.values())
    assert db.get_events(subject_id=world.subject, event_type="birth").column("event_id") == [
        made["birth"]]
    assert len(db.get_events(subject_id=world.subject, limit=3)) == 3
    assert db.get_events(session_id=world.session).column("event_id") == [made["recording"]]
    full = db.get_events(subject_id=world.subject, active_only=False)
    assert {"superseded_by", "is_current", "is_retracted"} <= set(full.columns)

    for bad in (dict(hemisphere="left"), dict(surgeon_id="not-a-uuid")):
        with raises("invalidValue"):
            db.add_surgery_event(**bad, **common)
    with raises("invalidValue"):
        db.add_recording_event(n_channels=64.5, session_id=world.session, **common)
    with raises("eventNotFound"):
        db.get_event_detail(event_id=new_id())
    # The database's own rule: a recording needs a session.
    with pytest.raises(psycopg.Error, match="session"):
        db.add_recording_event(**common)


def test_values_are_stored_exactly_as_given(world):
    db = world.db
    moment = when(10, 30, 123456)
    event = db.add_husbandry_event(subject_id=world.subject, occurred_at=moment,
                                   measure="weight", weight_g=71.9, water_ml=0.1 + 0.2,
                                   attributes=JsonText('{"scale": "B", "tare": 0.1000}'))
    detail = "FROM lab.husbandry_event WHERE event_id = %s"
    assert world.text(f"SELECT weight_g::text AS v {detail}", [event]) == "71.9"
    assert world.text(f"SELECT water_ml::text AS v {detail}", [event]) == "0.30000000000000004"
    assert world.text("SELECT to_char(occurred_at AT TIME ZONE 'UTC', "
                      "'YYYY-MM-DD HH24:MI:SS.US') AS v FROM lab.event WHERE event_id = %s",
                      [event]) == "2026-07-02 14:30:00.123456"
    assert world.text("SELECT attributes::text AS v FROM lab.event WHERE event_id = %s",
                      [event]) == '{"tare": 0.1000, "scale": "B"}'
    row = db.get_event_detail(event_id=event)[0]
    assert row["weight_g"] == decimal.Decimal("71.9") and row["occurred_at"] == moment
    assert row["attributes"] == {"scale": "B", "tare": decimal.Decimal("0.1000")}
    exact = db.add_husbandry_event(subject_id=world.subject, occurred_at=moment,
                                   measure="weight", weight_g=decimal.Decimal("70.250"))
    assert world.text(f"SELECT weight_g::text AS v {detail}", [exact]) == "70.250"
    # A float that is a whole number is stored as the whole number, as the
    # MATLAB class and the R client store it.
    whole = db.add_husbandry_event(subject_id=world.subject, occurred_at=moment,
                                   measure="weight", weight_g=72.0, water_ml=3)
    assert world.text(f"SELECT weight_g::text || '/' || water_ml::text AS v {detail}",
                      [whole]) == "72/3"
    recording = world.recording(sample_rate_hz=30000.0, duration_s=1800.0)
    assert world.text("SELECT sample_rate_hz::text || '/' || duration_s::text AS v "
                      "FROM lab.recording_event WHERE event_id = %s", [recording]) == "30000/1800"
    name = unique("whole ")
    db.set_variable("session", world.session, name, 1200.0)
    assert db.get_variable_values(name)[0]["value"] == "1200"
    # At any size: 2**53 and above as well, where repr writes "...992.0".
    for number, stored in ((2.0**53, "9007199254740992"), (9.5e15, "9500000000000000"),
                           (1e22, "10000000000000000000000")):
        name = unique("large ")
        db.set_variable("session", world.session, name, number)
        assert db.get_variable_values(name)[0]["value"] == stored
    large = world.recording(sample_rate_hz=2.0**53)
    assert world.text("SELECT sample_rate_hz::text AS v FROM lab.recording_event "
                      "WHERE event_id = %s", [large]) == "9007199254740992"


def test_a_time_without_a_zone_writes_nothing(world):
    db = world.db
    before = len(db.get_events(subject_id=world.subject))
    with raises("unzonedTime"):
        db.add_husbandry_event(subject_id=world.subject, measure="weight", weight_g=70,
                               occurred_at=datetime.datetime(2026, 7, 2, 10, 0))
    with raises("unzonedTime"):
        db.add_analysis_event(subject_id=world.subject, occurred_at=when(),
                              started_at=datetime.datetime(2026, 7, 2, 10, 0))
    with raises("nonFiniteValue"):
        db.add_husbandry_event(subject_id=world.subject, measure="weight",
                               weight_g=float("inf"), occurred_at=when())
    # Text is not a time: it would be read in whatever zone the session has.
    for call, argument in ((db.add_husbandry_event, "occurred_at"),
                           (db.add_husbandry_event, "recorded_at")):
        args = dict(subject_id=world.subject, measure="weight", occurred_at=when())
        args[argument] = "2026-07-02 10:00:00"
        with raises("invalidValue"):
            call(**args)
    with raises("invalidValue"):
        db.add_session(subject_id=world.subject, label="s9", storage_root_id=world.root,
                       relative_path=f"{world.subject}/s9", started_at="2026-07-02 10:00")
    with raises("unzonedTime"):
        db.update_session(world.session, ended_at=datetime.datetime(2026, 7, 2, 11))
    # Nor in a JSON document, where it would be stored as zone-less text.
    with raises("unzonedTime"):
        db.add_husbandry_event(subject_id=world.subject, measure="weight", weight_g=70,
                               occurred_at=when(),
                               attributes={"weighed": datetime.datetime(2026, 7, 2, 10, 0)})
    assert len(db.get_events(subject_id=world.subject)) == before
    assert db.get_sessions(subject_id=world.subject).column("label") == ["s1"]


def test_a_caller_minted_event_id(world):
    minted = new_id()
    event = world.db.add_behavior_event(event_id=minted, subject_id=world.subject,
                                        occurred_at=when(), task="2AFC")
    assert event == minted
    with pytest.raises(psycopg.errors.UniqueViolation):
        world.db.add_behavior_event(event_id=minted, subject_id=world.subject,
                                    occurred_at=when(), task="2AFC")
    with raises("invalidValue"):
        world.db.add_behavior_event(event_id="abc", subject_id=world.subject,
                                    occurred_at=when())


def test_an_event_is_written_whole_or_not_at_all(world):
    db = world.db
    before = db.run_query("SELECT count(*) AS n FROM lab.event")[0]["n"]
    with pytest.raises(psycopg.errors.CheckViolation):      # the detail row is refused
        db.add_husbandry_event(subject_id=world.subject, occurred_at=when(),
                               measure="weight", weight_g=-1)
    assert db.run_query("SELECT count(*) AS n FROM lab.event")[0]["n"] == before
    assert db.connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


def test_husbandry_batch(world):
    db = world.db
    second = unique("G-")
    db.add_subject(subject_id=second, project_id=world.project)
    sheet = [{"subject_id": world.subject, "weight_g": 71.9, "ignored": 1},
             {"subject_id": second},                                    # not weighed
             {"subject_id": second, "weight_g": float("nan"), "water_ml": 2.5,
              "health_status": " ", "notes": "thin"}]
    ids = db.add_husbandry_batch(sheet, occurred_at=when(8), notes="week 3")
    assert ids[1] is None and ids[0] and ids[2]
    first, third = (db.get_event_detail(event_id=i)[0] for i in (ids[0], ids[2]))
    assert (first["weight_g"], first["notes"], first["measure"]) == (
        decimal.Decimal("71.9"), "week 3", "weight")
    assert (third["weight_g"], third["water_ml"], third["notes"], third["health_status"]) == (
        None, decimal.Decimal("2.5"), "thin", None)
    assert first["occurred_at"] == when(8) and first["recorded_by"] == world.person
    assert db.get_subject_current(subject_id=world.subject)[0]["latest_weight_g"] == \
        decimal.Decimal("71.9")

    count = lambda: db.run_query("SELECT count(*) AS n FROM lab.event")[0]["n"]   # noqa: E731
    before = count()
    with pytest.raises(psycopg.errors.ForeignKeyViolation):     # all or none
        db.add_husbandry_batch([{"subject_id": world.subject, "weight_g": 70},
                                {"subject_id": "no-such-animal", "weight_g": 70}])
    with raises("invalidValue") as info:
        db.add_husbandry_batch([{"subject_id": world.subject, "weight_g": 70},
                                {"subject_id": second, "weight_g": 0},
                                {"subject_id": second, "weight_g": -3}])
    assert "Row(s) 2, 3 " in str(info.value)
    for bad in ([{"weight_g": 70}], [{"subject_id": world.subject}],
                [{"subject_id": None, "weight_g": 70}],
                [{"subject_id": world.subject, "water_ml": -1}],
                [{"subject_id": world.subject, "weight_g": "70"}]):
        with raises("invalidValue"):
            db.add_husbandry_batch(bad)
    assert count() == before
    assert db.add_husbandry_batch([]) == []
    assert db.add_husbandry_batch([{"subject_id": world.subject, "weight_g": None}]) == [None]


def test_husbandry_batch_from_a_data_frame(world):
    pd = pytest.importorskip("pandas")
    frame = pd.DataFrame({"subject_id": [world.subject, world.subject, world.subject],
                          "weight_g": [71.9, float("nan"), 72],      # a float64 column
                          "health_status": [None, "alert", None]})
    ids = world.db.add_husbandry_batch(frame, measure="health_check")
    rows = [world.db.get_event_detail(event_id=i)[0] for i in ids]
    assert [r["weight_g"] for r in rows] == [decimal.Decimal("71.9"), None, 72]
    assert world.text("SELECT weight_g::text AS v FROM lab.husbandry_event WHERE event_id = %s",
                      [ids[2]]) == "72"
    rows = rows[:2]
    assert [r["health_status"] for r in rows] == [None, "alert"]
    assert {r["measure"] for r in rows} == {"health_check"}


# ---------------------------------------------------------------------------
# Artifacts, verification, lineage
# ---------------------------------------------------------------------------

def test_artifacts(world):
    db = world.db
    recording = world.recording()
    checksum = sha("raw bytes of " + world.subject)
    artifact = db.add_artifact(produced_by_event_id=recording, storage_root_id=world.root,
                               relative_path=f"{world.subject}/s1/raw_100%.dat",
                               checksum="  " + checksum.upper() + " ", role="raw", format="dat",
                               size_bytes=12_000_000_000, session_id=world.session,
                               attributes={"channels": 64})
    row = db.get_artifacts(artifact_id=artifact)[0]
    assert (row["checksum"], row["size_bytes"], row["subject_id"], row["created_by"]) == (
        checksum, 12_000_000_000, world.subject, world.person)
    assert row["checksum_algo"] == "sha256" and row["attributes"] == {"channels": 64}
    other = world.artifact(recording, "raw_100x.dat")
    by_checksum = db.get_artifacts(checksum=checksum.upper() + "  ")
    assert by_checksum.column("artifact_id") == [artifact]
    assert set(db.get_artifacts(produced_by_event_id=recording).column("artifact_id")) == {
        artifact, other}
    # '%' and '_' in a prefix are ordinary characters.
    prefix = f"{world.subject}/s1/raw_100%"
    assert db.get_artifacts(storage_root_id=world.root, path_prefix=prefix).column(
        "artifact_id") == [artifact]
    assert db.get_artifacts(storage_root_id=world.root, relative_path=row["relative_path"],
                            role="raw", subject_id=world.subject, session_id=world.session,
                            limit=5).column("artifact_id") == [artifact]
    with raises("invalidValue"):
        db.get_artifacts(present_only=True, active_only=False)
    with raises("invalidValue"):
        world.artifact(recording, "x.dat", checksum_algo="crc32")
    with raises("invalidValue"):
        world.artifact(recording, "x.dat", size_bytes=-1)
    with pytest.raises(psycopg.Error):                      # a truncated checksum
        world.artifact(recording, "y.dat", checksum="abc123")
    with pytest.raises(psycopg.Error):                      # an absolute path
        db.add_artifact(produced_by_event_id=recording, storage_root_id=world.root,
                        relative_path="/abs/raw.dat", checksum=sha("z"))


def test_artifact_from_file(world, tmp_path):
    db = world.db
    folder = tmp_path / "mount" / world.subject / "s1"
    folder.mkdir(parents=True)
    path = folder / "Raw.DAT"
    path.write_bytes(b"abc")
    recording = world.recording()
    minted = new_id()
    out = db.add_artifact_from_file(path, produced_by_event_id=recording,
                                    storage_root_id=world.root, root_path=tmp_path / "mount",
                                    role="raw", session_id=world.session, artifact_id=minted)
    assert out == {"artifact_id": minted,
                   "checksum": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
                   "checksum_algo": "sha256", "size_bytes": 3,
                   "relative_path": f"{world.subject}/s1/Raw.DAT"}
    row = db.get_artifacts(artifact_id=minted)[0]
    assert (row["format"], row["size_bytes"], row["relative_path"], row["role"]) == (
        "dat", 3, out["relative_path"], "raw")
    before = len(db.get_artifacts(produced_by_event_id=recording))
    (tmp_path / "elsewhere").mkdir()
    with raises("fileNotUnderRoot"):
        db.add_artifact_from_file(path, produced_by_event_id=recording,
                                  storage_root_id=world.root, root_path=tmp_path / "elsewhere")
    with raises("fileNotFound"):
        db.add_artifact_from_file(folder / "missing.dat", produced_by_event_id=recording,
                                  storage_root_id=world.root, root_path=tmp_path / "mount")
    assert len(db.get_artifacts(produced_by_event_id=recording)) == before


def test_provenance_and_lineage(world):
    db = world.db
    recording = world.recording()
    raw = world.artifact(recording, "raw.dat", role="raw")
    analysis = world.analysis()
    assert db.add_event_input(event_id=analysis, artifact_id=raw, role="raw") is True
    assert db.add_event_input(event_id=analysis, artifact_id=raw, if_exists="skip") is False
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.add_event_input(event_id=analysis, artifact_id=raw)
    spikes = world.artifact(analysis, "spikes.npy", role="spikes")
    edges = db.get_event_inputs(event_id=analysis)
    assert edges.column("artifact_id") == [raw] and edges[0]["role"] == "raw"

    up = db.artifact_lineage(spikes)
    assert up.columns == ("depth", "event_id", "artifact_id")
    assert {(r["depth"], r["artifact_id"]) for r in up} == {(0, spikes), (1, raw)}
    assert {r["event_id"] for r in up} == {analysis, recording}
    down = db.artifact_lineage(raw, direction="down")
    assert {(r["depth"], r["artifact_id"]) for r in down} == {(0, raw), (1, spikes)}
    assert {r["edge_type"] for r in db.get_provenance_edges(to_id=spikes)} == {"produces"}
    assert db.get_provenance_edges(from_id=raw, edge_type="consumes")[0]["to_id"] == analysis
    with raises("invalidValue"):
        db.artifact_lineage(raw, direction="sideways")

    # A correction of the recording: lineage follows it by default.
    corrected = db.supersede_event(recording, detail_overrides={"n_channels": 32})
    current_raw = db.get_artifacts(produced_by_event_id=corrected).column("artifact_id")
    followed = db.artifact_lineage(spikes)
    assert corrected in followed.column("event_id") and current_raw[0] in followed.column(
        "artifact_id")
    as_recorded = db.artifact_lineage(spikes, follow_corrections=False)
    assert recording in as_recorded.column("event_id") and raw in as_recorded.column(
        "artifact_id")
    # None is "not given": the default (follow), never the rows as recorded
    assert db.artifact_lineage(spikes, follow_corrections=None) == followed


def test_verifications(world):
    db = world.db
    recording = world.recording()
    artifact = world.artifact(recording, "raw.dat")
    checksum = db.get_artifacts(artifact_id=artifact)[0]["checksum"]
    first = db.add_artifact_verification(artifact_id=artifact, status="ok",
                                         observed_checksum=checksum, verified_at=when(12))
    assert isinstance(first, int)
    successor = db.supersede_artifact(artifact, overrides={"role": "raw"})
    second = db.add_artifact_verification(artifact_id=successor, status="mismatch",
                                          observed_checksum=sha("other"))
    assert db.get_artifact_verifications(artifact_id=successor).column(
        "verification_id") == [second]
    by_file = db.get_artifact_verifications(artifact_id=successor, by_file=True)
    assert set(by_file.column("verification_id")) == {first, second}
    assert by_file[0]["verified_by"] == world.person
    with raises("invalidValue"):
        db.add_artifact_verification(artifact_id=artifact, status="fine")
    with raises("invalidValue"):
        db.get_artifact_verifications(by_file=True)
    assert "artifact_verification_failed" in [
        r["check_name"] for r in db.check_integrity() if r["subject"] == successor]


# ---------------------------------------------------------------------------
# Corrections
# ---------------------------------------------------------------------------

def test_supersede_event_carries_every_value_exactly(world):
    db = world.db
    moment = when(10, 30, 123456)
    old = db.add_husbandry_event(subject_id=world.subject, occurred_at=moment,
                                 measure="weight", weight_g=decimal.Decimal("71.900"),
                                 water_ml=2, notes="first",
                                 attributes=JsonText('{"tare": 0.1000}'))
    db.set_variable("event", old, "cage temp", 21.5, units="C")
    new = db.supersede_event(old, detail_overrides={"water_ml": None}, notes="corrected")
    assert new != old
    detail = "FROM lab.husbandry_event WHERE event_id = %s"
    assert world.text(f"SELECT weight_g::text AS v {detail}", [new]) == "71.900"
    assert world.text(f"SELECT water_ml IS NULL AS v {detail}", [new]) is True
    row = db.get_events(event_id=new)[0]
    assert (row["occurred_at"], row["notes"], row["supersedes"], row["recorded_by"]) == (
        moment, "corrected", old, world.person)
    assert world.text("SELECT attributes::text AS v FROM lab.event WHERE event_id = %s",
                      [new]) == '{"tare": 0.1000}'
    # The old row leaves the active view and says what replaced it.
    assert db.get_events(event_id=old) == []
    history = db.get_events(event_id=old, active_only=False)[0]
    assert history["superseded_by"] == new and history["is_current"] is False
    with raises("eventNotFound"):
        db.get_event_detail(event_id=old)
    assert db.get_event_detail(event_id=old, active_only=False)[0]["notes"] == "first"
    # The database carries the variables.
    assert db.get_variables("event", new)[0]["value"] == "21.5"

    moved = db.supersede_event(new, occurred_at=when(9), event_overrides={"notes": None},
                               detail_overrides={"weight_g": 72.4, "measure": "weigh-in"})
    row = db.get_event_detail(event_id=moved)[0]
    assert (row["occurred_at"], row["notes"], row["weight_g"], row["measure"]) == (
        when(9), None, decimal.Decimal("72.4"), "weigh-in")

    with raises("supersedesNotOverridable"):
        db.supersede_event(moved, event_overrides={"supersedes": old})
    # An override is held to its column's kind: text is not an instant (it
    # would be read in the session's zone), and a whole-number column is not
    # rounded for the caller.
    for bad, identifier in (
            (dict(event_overrides={"occurred_at": "2026-07-02 10:00"}), "invalidValue"),
            (dict(event_overrides={"occurred_at": datetime.datetime(2026, 7, 2, 10)}),
             "unzonedTime"),
            (dict(event_overrides={"recorded_at": "2026-07-02 10:00:00+00"}), "invalidValue")):
        with raises(identifier):
            db.supersede_event(moved, **bad)
    recording = world.recording()
    with raises("invalidValue"):
        db.supersede_event(recording, detail_overrides={"n_channels": 64.5})
    file = world.artifact(recording, "kinds.dat", size_bytes=10)
    with raises("invalidValue"):
        db.supersede_artifact(file, overrides={"size_bytes": 10.5})
    with raises("invalidValue"):
        db.supersede_artifact(file, overrides={"created_at": "2026-07-02"})
    assert db.get_events(event_id=recording) and db.get_artifacts(artifact_id=file)
    for bad in (dict(detail_overrides={"weight": 70}),
                dict(event_overrides={"notes; DROP TABLE lab.event": "x"}),
                dict(detail_overrides={"notes": "x"})):
        with raises("invalidValue"):
            db.supersede_event(moved, **bad)
    with raises("eventNotFound"):
        db.supersede_event(new_id())
    with pytest.raises(psycopg.Error):          # only the current version can be corrected
        db.supersede_event(old)
    assert db.get_events(subject_id=world.subject, event_type="husbandry").column(
        "event_id") == [moved]


def test_a_correction_takes_over_the_events_provenance(world):
    db = world.db
    recording = world.recording()
    raw = world.artifact(recording, "raw.dat", role="raw", size_bytes=10)
    video = world.artifact(recording, "cam.mp4", role="video")
    analysis = world.analysis()
    db.add_event_input(event_id=analysis, artifact_id=raw, role="raw")
    result = world.artifact(analysis, "spikes.npy", role="spikes")
    db.add_tag("event", analysis, ["qc:pass", "topic:tonotopy"])
    db.add_tag("artifact", result, ["topic:tonotopy", "pilot"])
    db.set_variable("artifact", result, "n units", 42)

    corrected = db.supersede_event(analysis, detail_overrides={"code_version": "v2"})
    assert db.get_event_inputs(event_id=corrected).column("artifact_id") == [raw]
    assert db.get_entity_tags("event", corrected).column("tag") == ["qc:pass", "topic:tonotopy"]
    files = db.get_artifacts(produced_by_event_id=corrected)
    assert len(files) == 1 and files[0]["supersedes"] == result
    assert files[0]["checksum"] == db.get_artifacts(
        artifact_id=result, active_only=False)[0]["checksum"]
    assert db.get_entity_tags("artifact", files[0]["artifact_id"]).column("tag") == \
        db.get_entity_tags("artifact", result).column("tag")
    note = db.get_entity_tags("event", corrected)[0]["note"]
    assert note == f"carried forward from {analysis}"
    assert db.get_variables("artifact", files[0]["artifact_id"])[0]["value"] == "42"
    assert db.get_artifacts(produced_by_event_id=analysis) == []

    # carry_inputs=False: the inputs themselves were wrong.
    again = db.supersede_event(corrected, carry_inputs=False)
    assert db.get_event_inputs(event_id=again) == []
    db.add_event_input(event_id=again, artifact_id=video)
    # carry_inputs=None is "not given": the inputs are carried, as by default
    kept = db.supersede_event(again, carry_inputs=None)
    assert db.get_event_inputs(event_id=kept).column("artifact_id") == [video]
    again = kept

    # A correction that moves the event to another session moves its files.
    other = db.add_session(subject_id=world.subject, label="s2", storage_root_id=world.root,
                           relative_path=f"{world.subject}/s2")
    moved = db.supersede_event(recording, event_overrides={"session_id": other})
    files = db.get_artifacts(produced_by_event_id=moved)
    assert len(files) == 2 and set(files.column("session_id")) == {other}
    assert set(files.column("supersedes")) == {raw, video}
    assert world.text("SELECT size_bytes::text AS v FROM lab.artifact WHERE supersedes = %s",
                      [raw]) == "10"
    problems = [r["check_name"] for r in db.check_integrity()
                if r["subject"] in (corrected, again, moved)]
    assert "tag_not_carried_forward" not in problems


def test_supersedes_on_an_add_method_is_a_correction(world):
    db = world.db
    old = world.analysis()
    raw = world.artifact(world.recording(), "raw.dat")
    db.add_event_input(event_id=old, artifact_id=raw)
    out = world.artifact(old, "out.mat")
    db.add_tag("event", old, "qc:pass")
    new = db.add_analysis_event(subject_id=world.subject, session_id=world.session,
                                occurred_at=when(12), pipeline_name="kilosort4",
                                status="succeeded", supersedes=old)
    assert db.get_event_inputs(event_id=new).column("artifact_id") == [raw]
    assert db.get_artifacts(produced_by_event_id=new).column("supersedes") == [out]
    assert db.get_entity_tags("event", new).column("tag") == ["qc:pass"]
    fresh = db.add_analysis_event(subject_id=world.subject, session_id=world.session,
                                  occurred_at=when(13), supersedes=new, carry_inputs=False)
    assert db.get_event_inputs(event_id=fresh) == []


def test_supersede_artifact(world):
    db = world.db
    recording = world.recording()
    old = world.artifact(recording, "raw.dat", role="raw", size_bytes=10, format="dat",
                         attributes=JsonText('{"a": 1.50}'))
    db.add_tag("artifact", old, ["stage:raw", "pilot"])
    db.set_variable("artifact", old, "n channels", 64)
    new = db.supersede_artifact(old, overrides={"role": "derived", "format": None})
    row = db.get_artifacts(artifact_id=new)[0]
    assert (row["role"], row["format"], row["size_bytes"], row["supersedes"]) == (
        "derived", None, 10, old)
    assert world.text("SELECT attributes::text AS v FROM lab.artifact WHERE artifact_id = %s",
                      [new]) == '{"a": 1.50}'
    assert db.get_artifacts(artifact_id=old) == []
    assert db.get_artifacts(artifact_id=old, active_only=False)[0]["superseded_by"] == new
    assert db.get_entity_tags("artifact", new).column("tag") == ["stage:raw", "tag:pilot"]
    assert db.get_variables("artifact", new)[0]["value_num"] == 64
    with raises("supersedesNotOverridable"):
        db.supersede_artifact(new, overrides={"supersedes": old})
    with raises("invalidValue"):
        db.supersede_artifact(new, overrides={"rol": "raw"})
    with raises("artifactNotFound"):
        db.supersede_artifact(new_id())
    # supersedes= on add_artifact carries the tags too.
    third = db.add_artifact(produced_by_event_id=recording, storage_root_id=world.root,
                            relative_path=row["relative_path"], checksum=sha("new bytes"),
                            session_id=world.session, supersedes=new)
    assert db.get_entity_tags("artifact", third).column("tag") == ["stage:raw", "tag:pilot"]


def test_a_retired_tag_is_not_carried_forward(world):
    db = world.db
    tag = "topic:" + unique("t")
    event = world.analysis()
    db.add_tag("event", event, [tag, "qc:pass"])
    db.retire_tag(tag)
    with pytest.warns(CarasLabDBWarning, match="retiredTagsNotCarried"):
        new = db.supersede_event(event)
    assert db.get_entity_tags("event", new).column("tag") == ["qc:pass"]
    assert "tag_not_carried_forward" in [
        r["check_name"] for r in db.check_integrity() if r["subject"] == new]
    db.retire_tag(tag, unretire=True)


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------

def test_tags_on_rows(world):
    db = world.db
    artifact = world.artifact(world.recording(), "raw.dat")
    first = db.set_tag("artifact", artifact, "stage:raw")
    assert first["changed"] is True
    assert db.set_tag("artifact", artifact, " Stage:RAW ") == {
        "assignment_id": first["assignment_id"], "changed": False}
    db.register_tag("stage:" + (stage := unique("s")), description="made for a test")
    assert db.set_tag("artifact", artifact, "stage:" + stage)["changed"] is True
    ids = db.add_tag("artifact", artifact, ["topic:a1", "Auditory_Cortex", "auditory_cortex"],
                     note="at registration")
    assert len(ids) == 2
    current = db.get_entity_tags("artifact", artifact)
    assert current.column("tag") == ["stage:" + stage, "tag:auditory_cortex", "topic:a1"]
    assert current.column("display_tag")[1] == "auditory_cortex"
    assert current[2]["note"] == "at registration" and current[2]["applied_by"] == world.person
    removed = db.remove_tag("artifact", artifact, "topic:a1", note="wrong")
    assert len(removed) == 1
    history = db.get_entity_tags("artifact", artifact, history=True)
    assert history.column("op") == ["add", "remove", "add", "add", "add", "remove"]
    assert history.columns == ("assignment_id", "tag", "display_tag", "op", "applied_at",
                               "applied_by", "note")

    db.add_tag("subject", world.subject, "cohort:a")
    with pytest.raises(psycopg.Error):          # immutable: cannot be replaced or removed
        db.add_tag("subject", world.subject, "cohort:b")
    with pytest.raises(psycopg.Error):
        db.remove_tag("subject", world.subject, "cohort:a")
    with pytest.raises(psycopg.Error):          # already current
        db.add_tag("artifact", artifact, "auditory_cortex")
    with pytest.raises(psycopg.Error):          # closed vocabulary
        db.add_tag("artifact", artifact, "qc:" + unique("x"))
    with pytest.raises(psycopg.Error):          # stage does not apply to subjects
        db.add_tag("subject", world.subject, "stage:raw")
    with raises("notSingleValued"):
        db.set_tag("artifact", artifact, "topic:a1")
    with raises("tagNamespaceNotFound"):
        db.set_tag("artifact", artifact, unique("ns") + ":x")
    with raises("invalidTag"):
        db.add_tag("artifact", artifact, "bad tag")
    with raises("unknownEntityKind"):
        db.add_tag("probe", artifact, "pilot")
    with raises("invalidValue"):
        db.add_tag("artifact", artifact, [])

    # Several tags are all or none.
    before = len(db.get_entity_tags("artifact", artifact, history=True))
    with pytest.raises(psycopg.Error):
        db.add_tag("artifact", artifact, ["topic:b2", "qc:" + unique("x")])
    assert len(db.get_entity_tags("artifact", artifact, history=True)) == before


def test_tag_filters(world):
    db = world.db
    recording = world.recording()
    a, b, c = (world.artifact(recording, name) for name in ("a.dat", "b.dat", "c.dat"))
    topic = "topic:" + unique("t")
    db.set_tag("artifact", a, "stage:raw")
    db.set_tag("artifact", b, "stage:raw")
    db.add_tag("artifact", b, ["qc:fail", topic])
    db.add_tag("artifact", c, topic)
    mine = dict(produced_by_event_id=recording)
    ids = lambda **f: set(db.get_artifacts(**mine, **f).column("artifact_id"))  # noqa: E731
    assert ids(tags="stage:raw") == {a, b}
    assert ids(tags="stage:raw", not_tags="qc:fail") == {a}
    assert ids(any_tags=["qc:*", topic]) == {b, c}
    assert ids(tags=["stage:raw", topic]) == {b}
    assert ids(not_tags="stage:*") == {c}
    assert ids(tags=[None, " "]) == {a, b, c}           # blank tokens: no filter
    found = db.find_by_tags("artifact", tags=topic)
    assert found == sorted([b, c])
    assert set(db.find_by_tags("artifact", tags=topic, not_tags="qc:fail")) == {c}
    with raises("tagFilterProblem") as info:
        db.get_artifacts(not_tags="qc:fial")
    assert "qc:fial" in str(info.value)
    with raises("tagFilterProblem"):
        db.find_by_tags("subject", tags="stage:raw")        # stage is not for subjects
    with raises("tagFilterProblem"):
        db.get_events(tags=unique("ns") + ":x")
    with raises("invalidTag"):
        db.get_artifacts(tags="bad tag")

    db.add_tag("subject", world.subject, "cohort:a")
    db.add_tag("session", world.session, "qc:pass")
    db.add_tag("project", world.project, "pilot")
    db.add_tag("event", recording, "qc:pass")
    assert world.subject in db.get_subjects(tags="cohort:a").column("subject_id")
    assert db.get_sessions(subject_id=world.subject, tags="qc:pass").column("session_id") == [
        world.session]
    assert world.project in db.get_projects(tags="pilot").column("project_id")
    assert db.get_events(subject_id=world.subject, tags="qc:pass").column("event_id") == [
        recording]
    # A superseded artifact is not a match unless history is asked for.
    newer = db.supersede_artifact(c)
    assert set(db.find_by_tags("artifact", tags=topic)) == {b, newer}
    assert set(db.find_by_tags("artifact", tags=topic, active_only=False)) == {b, c, newer}


def test_a_flag_or_choice_given_as_none_takes_the_column_default(world):
    db = world.db
    person = db.add_person(full_name=unique("P"), is_active=None)
    assert world.text("SELECT is_active::text AS v FROM lab.person WHERE person_id = %s",
                      [person]) == "true"
    project = db.add_project(name=unique("proj"), is_active=None)
    assert world.text("SELECT is_active::text AS v FROM lab.project WHERE project_id = %s",
                      [project]) == "true"
    document = db.add_project_artifact(project_id=project, title="Notes", kind=None,
                                       storage_root_id=world.root, relative_path="n.docx")
    assert world.text("SELECT kind AS v FROM lab.project_artifact "
                      "WHERE project_artifact_id = %s", [document]) == "file"
    subject = db.add_subject(subject_id=unique("S"), project_id=project, sex=None)
    assert world.text("SELECT sex::text AS v FROM lab.subject WHERE subject_id = %s",
                      [subject]) == "U"
    namespace = unique("ns")
    db.add_tag_namespace(namespace=namespace, mutability="mutable", cardinality="multi",
                         applies_to=["event"], open_vocabulary=None)
    assert world.text("SELECT open_vocabulary::text AS v FROM lab.tag_namespace "
                      "WHERE namespace = %s", [namespace]) == "true"


def test_tag_vocabulary(world):
    db = world.db
    namespace = unique("ns")
    assert db.add_tag_namespace(namespace=namespace, mutability="mutable", cardinality="single",
                                applies_to=["session", "event"], open_vocabulary=False,
                                description="for a test") == namespace
    row = db.get_tag_namespaces(namespace=namespace)[0]
    assert (row["applies_to"], row["open_vocabulary"], row["cardinality"], row["created_by"]) == (
        "event,session", False, "single", world.person)
    assert namespace in db.get_tag_namespaces(applies_to="session").column("namespace")
    assert namespace not in db.get_tag_namespaces(applies_to="artifact").column("namespace")
    db.update_tag_namespace(namespace, description="changed", open_vocabulary=True,
                            applies_to=["event", "session", "artifact"])
    row = db.get_tag_namespaces(namespace=namespace)[0]
    assert (row["description"], row["open_vocabulary"], row["applies_to"]) == (
        "changed", True, "event,artifact,session")
    with raises("tagNamespaceNotFound"):
        db.update_tag_namespace(unique("ns"), description="x")
    with pytest.warns(CarasLabDBWarning, match="nothingToUpdate"):
        db.update_tag_namespace(namespace)
    for bad in (dict(namespace="Bad_Name"), dict(mutability="sometimes"),
                dict(cardinality="few"), dict(applies_to=["probe"]), dict(applies_to=[])):
        args = dict(namespace=unique("ns"), mutability="mutable", cardinality="multi",
                    applies_to="event")
        args.update(bad)
        with raises("invalidValue"):
            db.add_tag_namespace(**args)

    tag = f"{namespace}:first"
    assert db.register_tag(" " + tag.upper(), description="one") == tag
    assert db.register_tag(tag, description="not overwritten") == tag
    row = [r for r in db.get_tags(namespace=namespace) if r["tag"] == tag][0]
    assert row["description"] == "one" and row["value"] == "first"
    db.retire_tag(tag)
    db.retire_tag(tag)                                   # already retired: nothing changes
    assert db.get_tags(namespace=namespace) == []
    assert db.get_tags(namespace=namespace, include_retired=True).column("tag") == [tag]
    with pytest.warns(CarasLabDBWarning, match="tagRetired"):
        db.register_tag(tag)
    db.retire_tag(tag, unretire=True)
    assert db.get_tags(namespace=namespace).column("tag") == [tag]
    with raises("tagNotFound"):
        db.retire_tag(f"{namespace}:nope")
    with raises("tagNamespaceNotFound"):
        db.register_tag(unique("ns") + ":x")


# ---------------------------------------------------------------------------
# Variables
# ---------------------------------------------------------------------------

def test_variables(world):
    db = world.db
    name = unique("depth ")
    first = db.set_variable("session", world.session, "  " + name.upper() + " ", 1200,
                            units="um", label="Probe Depth", description="below the pia",
                            note="first pass")
    second = db.set_variable("session", world.session, name, 1350.25)
    assert second > first
    housing = unique("housing ")
    db.set_variable("subject", world.subject, housing, "pair")
    exact = unique("exact ")
    db.set_variable("session", world.session, exact, decimal.Decimal("0.3000"))

    current = {r["variable"]: r for r in db.get_variables("session", world.session)}
    assert set(current) == {name, exact}
    row = current[name]
    assert (row["value"], row["value_num"], row["units"], row["value_type"], row["label"]) == (
        "1350.25", decimal.Decimal("1350.25"), "um", "number", "Probe Depth")
    assert row["set_by"] == world.person and row["set_login"]
    assert current[exact]["value"] == "0.3000"
    text = db.get_variables("subject", world.subject)[0]
    assert (text["value"], text["value_num"], text["value_text"], text["value_type"]) == (
        "pair", None, "pair", "text")
    history = db.get_variables("session", world.session, history=True)
    assert [r["value_num"] for r in history if r["variable"] == name] == [1200, 1350.25]
    assert history[0]["note"] == "first pass" and history[0]["op"] == "set"
    # The log's values as the text stored, as the current values have them.
    assert [r["value"] for r in history if r["variable"] == name] == ["1200", "1350.25"]
    assert [r["value"] for r in history if r["variable"] == exact] == ["0.3000"]

    values = db.get_variable_values(name.upper())
    assert values.column("entity_id") == [world.session] and values[0]["units"] == "um"
    assert db.get_variable_values(name, kind="subject") == []

    unset = db.unset_variable("session", world.session, name, note="wrong probe")
    assert unset > second
    assert name not in db.get_variables("session", world.session).column("variable")
    last = db.get_variables("session", world.session, history=True)[-1]
    assert (last["op"], last["value"]) == ("unset", None)
    with pytest.raises(psycopg.Error):              # nothing to unset
        db.unset_variable("session", world.session, name)
    with pytest.raises(psycopg.Error):              # other units
        db.set_variable("session", world.session, name, 1.2, units="mm")
    with pytest.raises(psycopg.Error):              # text where it holds a number
        db.set_variable("session", world.session, name, "deep")
    for bad in (float("nan"), float("inf"), "  ", None, [1, 2], True):
        with raises("invalidVariableValue"):
            db.set_variable("session", world.session, name, bad)
    with raises("invalidVariableName"):
        db.set_variable("session", world.session, "9 lives", 1)
    with raises("unknownEntityKind"):
        db.set_variable("probe", world.session, name, 1)


def test_variable_names_fold_what_the_database_folds(db):
    # Every character lab.fn_canonical_variable reads as white space here
    # (its \s follows the database's locale) is white space to the client
    # too, so no name the database accepts is refused locally; a character
    # the client folds and this database does not leaves a name the database
    # refuses, so the client's spelling is the only one stored.
    pattern = "^[a-z][a-z0-9_-]*( [a-z0-9_-]+)*$"
    db_folds = set(db.run_query(
        "SELECT c FROM generate_series(1, 1114111) AS c WHERE c NOT BETWEEN 55296 AND 57343 "
        "AND lab.fn_canonical_variable('probe' || chr(c) || 'depth') = 'probe depth'").column("c"))
    assert {9, 10, 11, 12, 13, 32} <= db_folds
    client_folds = set()
    for c in range(1, 0x110000):
        if 0xD800 <= c <= 0xDFFF:
            continue
        try:
            if CarasLabDB.normalize_variable_name("probe" + chr(c) + "depth") == "probe depth":
                client_folds.add(c)
        except Exception:
            pass
    assert db_folds <= client_folds
    extra = sorted(client_folds - db_folds)
    if extra:
        refused = db.run_query(
            "SELECT count(*) AS n FROM unnest(%s::int[]) AS c "
            "WHERE lab.fn_canonical_variable('probe' || chr(c) || 'depth') ~ %s",
            [extra, pattern])[0]["n"]
        assert refused == 0, "the database would store another spelling"


def test_variable_definitions(world):
    db = world.db
    name = unique("isi ")
    assert db.define_variable("  " + name.upper(), units="ms", applies_to=["event", "session"],
                              description="inter-stimulus interval") == name
    row = db.get_variable_definitions(name=name)[0]
    assert (row["units"], row["value_type"], row["applies_to"], row["label"]) == (
        "ms", "number", "event,session", name)
    assert row["created_by"] == world.person
    assert db.define_variable(name, units="ms") == name          # the same meaning: unchanged
    with pytest.raises(psycopg.Error):
        db.define_variable(name, value_type="text")
    with pytest.raises(psycopg.Error):                           # not for subjects
        db.set_variable("subject", world.subject, name, 5)
    db.update_variable_definition(name, label="ISI", description="changed")
    row = db.get_variable_definitions(name=name)[0]
    assert (row["label"], row["description"]) == ("ISI", "changed")
    with raises("variableNotFound"):
        db.update_variable_definition(unique("nope "), label="x")
    db.retire_variable(name)
    db.retire_variable(name)
    assert db.get_variable_definitions(name=name) == []
    assert db.get_variable_definitions(name=name, include_retired=True)[0]["retired_at"]
    with pytest.raises(psycopg.Error):
        db.set_variable("session", world.session, name, 5)
    db.retire_variable(name, retired=False)
    assert db.set_variable("session", world.session, name, 5) > 0
    db.retire_variable(name, retired=None)     # not given: the default, True (never False)
    assert db.get_variable_definitions(name=name) == []
    db.retire_variable(name, retired=False)
    with raises("variableNotFound"):
        db.retire_variable(unique("nope "))
    with raises("invalidValue"):
        db.define_variable(unique("v "), value_type="date")
    text_name = unique("housing ")
    db.define_variable(text_name, value_type="text", applies_to="subject")
    assert db.get_variable_definitions(name=text_name)[0]["applies_to"] == "subject"

    # A corrected event carries its values; active_only lists the current row only.
    event = world.analysis()
    db.set_variable("event", event, name, 7)
    newer = db.supersede_event(event)
    assert db.get_variable_values(name, kind="event").column("entity_id") == [newer]
    assert set(db.get_variable_values(name, kind="event", active_only=False).column(
        "entity_id")) == {event, newer}


# ---------------------------------------------------------------------------
# Retraction, dispositions, moves
# ---------------------------------------------------------------------------

def test_retraction(world):
    db = world.db
    recording = world.recording()
    artifact = world.artifact(recording, "raw.dat")
    twice = world.analysis()
    retraction = db.retract_event(twice, "entered twice")
    assert isinstance(retraction, int)
    assert db.get_events(event_id=twice) == []
    assert db.get_events(event_id=twice, active_only=False)[0]["is_retracted"] is True
    log = db.get_retractions(event_id=twice)
    assert (log[0]["reason"], log[0]["retracted_by"], log[0]["entity_kind"]) == (
        "entered twice", world.person, "event")
    assert retraction in db.get_retractions(kind="event").column("retraction_id")
    db.retract_artifact(artifact, "registered under the wrong path")
    assert db.get_artifacts(artifact_id=artifact) == []
    assert db.get_retractions(artifact_id=artifact)[0]["entity_kind"] == "artifact"
    for reason in ("", "   ", None):
        with raises("reasonRequired"):
            db.retract_event(recording, reason)
    with pytest.raises(psycopg.Error):              # only once
        db.retract_event(twice, "again")
    with raises("invalidValue"):
        db.get_retractions(kind="subject")


def test_dispositions(world):
    db = world.db
    recording = world.recording()
    artifact = world.artifact(recording, "raw.dat")
    assert db.get_artifacts(artifact_id=artifact, present_only=True).column(
        "artifact_id") == [artifact]
    deleted = db.add_artifact_disposition(artifact_id=artifact, disposition="deleted",
                                          occurred_at=when(15), note="disk cleaned",
                                          attributes={"by": "script"})
    assert db.get_artifacts(artifact_id=artifact, present_only=True) == []
    assert db.get_artifacts(artifact_id=artifact).column("artifact_id") == [artifact]
    with pytest.raises(psycopg.Error):              # already gone
        db.add_artifact_disposition(artifact_id=artifact, disposition="deleted",
                                    occurred_at=when(16))
    restored = db.add_artifact_disposition(artifact_id=artifact, disposition="restored",
                                           occurred_at=when(17))
    log = db.get_artifact_dispositions(artifact_id=artifact)
    assert log.column("disposition_id") == [restored, deleted]
    assert (log[1]["note"], log[1]["recorded_by"], log[1]["attributes"]) == (
        "disk cleaned", world.person, {"by": "script"})
    latest = db.get_artifact_dispositions(artifact_id=artifact, latest_per_file=True)
    assert latest.column("disposition") == ["restored"]
    assert db.get_artifact_dispositions(artifact_id=artifact, disposition="deleted").column(
        "disposition_id") == [deleted]
    with raises("invalidValue"):
        db.add_artifact_disposition(artifact_id=artifact, disposition="lost",
                                    occurred_at=when())
    with raises("unzonedTime"):
        db.add_artifact_disposition(artifact_id=artifact, disposition="deleted",
                                    occurred_at=datetime.datetime(2026, 7, 2))


def test_record_artifact_move(world):
    db = world.db
    recording = world.recording()
    artifact = world.artifact(recording, "raw.dat", role="raw", size_bytes=10,
                              attributes=JsonText('{"a": 1.50}'))
    db.add_tag("artifact", artifact, "pilot")
    row = db.get_artifacts(artifact_id=artifact)[0]
    there = f"{world.subject}/archive/raw.dat"
    out = db.record_artifact_move(artifact, storage_root_id=world.root, relative_path=there,
                                  occurred_at=when(15), observed_checksum=row["checksum"].upper(),
                                  verified_at=when(16), note="found by its checksum")
    assert out["registered"] is True and out["verification_id"] and out["disposition_id"]
    moved = db.get_artifacts(artifact_id=out["successor_artifact_id"])[0]
    assert (moved["relative_path"], moved["checksum"], moved["size_bytes"], moved["role"],
            moved["supersedes"], moved["produced_by_event_id"], moved["created_by"]) == (
        there, row["checksum"], 10, "raw", None, recording, world.person)
    assert world.text("SELECT attributes::text AS v FROM lab.artifact WHERE artifact_id = %s",
                      [moved["artifact_id"]]) == '{"a": 1.50}'
    assert db.get_entity_tags("artifact", moved["artifact_id"]) == []     # not a correction
    check = db.get_artifact_verifications(artifact_id=moved["artifact_id"])[0]
    assert (check["status"], check["verified_at"], check["observed_checksum"]) == (
        "ok", when(16), row["checksum"])
    latest = db.get_artifact_dispositions(artifact_id=artifact, latest_per_file=True)[0]
    assert (latest["disposition"], latest["successor_artifact_id"]) == (
        "moved", moved["artifact_id"])
    logged = db.get_artifact_dispositions(artifact_id=artifact)[0]
    assert (logged["disposition_id"], logged["note"], logged["occurred_at"]) == (
        out["disposition_id"], "found by its checksum", when(15))
    # The old row stays active; its file is no longer present there.
    assert db.get_artifacts(artifact_id=artifact).column("artifact_id") == [artifact]
    assert db.get_artifacts(artifact_id=artifact, present_only=True) == []

    # A second file moving to a path whose row exists uses that row, also when
    # the path is spelt another way (compared as lab.fn_normalized_path writes it).
    other = world.artifact(recording, "copy.dat", content=world.subject + "raw.dat")
    count = db.run_query("SELECT count(*) AS n FROM lab.artifact")[0]["n"]
    again = db.record_artifact_move(other, storage_root_id=world.root,
                                    relative_path=there.replace("/", "\\") + "\\",
                                    occurred_at=when(18))
    assert again == {"successor_artifact_id": moved["artifact_id"], "registered": False,
                     "verification_id": None, "disposition_id": again["disposition_id"]}
    assert db.run_query("SELECT count(*) AS n FROM lab.artifact")[0]["n"] == count

    third = world.artifact(recording, "third.dat")
    args = dict(storage_root_id=world.root, relative_path=f"{world.subject}/archive/third.dat",
                occurred_at=when(19))
    with raises("checksumMismatch"):
        db.record_artifact_move(third, observed_checksum=sha("other bytes"),
                                verified_at=when(20), **args)
    with raises("invalidValue"):                    # the checksum without its time
        db.record_artifact_move(third, observed_checksum=sha("x"), **args)
    with raises("invalidValue"):                    # the time without the checksum
        db.record_artifact_move(third, verified_at=when(20), **args)
    with raises("invalidValue"):                    # the path it already has
        db.record_artifact_move(third, storage_root_id=world.root, occurred_at=when(19),
                                relative_path=f"{world.subject}/s1/third.dat")
    with raises("invalidValue"):                    # ... spelt another way
        db.record_artifact_move(third, storage_root_id=world.root, occurred_at=when(19),
                                relative_path=f"{world.subject}\\s1\\./third.dat")
    with raises("artifactNotFound"):
        db.record_artifact_move(new_id(), **args)
    with pytest.raises(psycopg.Error):              # already recorded as moved
        db.record_artifact_move(artifact, storage_root_id=world.root, occurred_at=when(21),
                                relative_path=f"{world.subject}/elsewhere/raw.dat")
    assert db.run_query("SELECT count(*) AS n FROM lab.artifact")[0]["n"] == count + 1
    assert db.get_artifact_dispositions(artifact_id=third) == []


# ---------------------------------------------------------------------------
# record_event: a record that is safe to send twice
# ---------------------------------------------------------------------------

def record(world, event_id, digest, **more):
    args = dict(event_id=event_id, digest=digest, occurred_at=when(11),
                session_id=world.session,
                detail={"pipeline_name": "toolbox/signals", "code_version": "c677202",
                        "parameters": JsonText('{"fs": 30000.0}'), "started_at": when(10),
                        "finished_at": when(11, 30), "status": "succeeded"})
    args.update(more)
    return world.db.record_event("analysis", **args)


def test_record_event_is_safe_to_send_again(world):
    db = world.db
    raw = world.artifact(world.recording(), "raw.dat")
    event, digest, output = new_id(), sha("record 1"), new_id()
    files = [{"artifact_id": output, "storage_root_id": world.root,
              "relative_path": f"{world.subject}/s1/extract.mat", "checksum": sha("v1").upper(),
              "size_bytes": 5, "role": "lfp", "format": "mat", "attributes": {"n": 1}}]
    inputs = [{"artifact_id": raw, "role": "raw"}]
    out = record(world, event, digest.upper(), inputs=inputs, outputs=files,
                 attributes={"host": "rig1"})
    assert out == {"event_id": event, "outcome": "inserted", "output_ids": [output],
                   "unchanged": [False], "skipped_inputs": [], "skipped_replaces": []}
    row = db.get_event_detail(event_id=event)[0]
    assert row["attributes"] == {"host": "rig1", "client_digest": digest}
    assert (row["subject_id"], row["recorded_by"], row["finished_at"]) == (
        world.subject, world.person, when(11, 30))
    assert world.text("SELECT parameters::text AS v FROM lab.analysis_event WHERE event_id = %s",
                      [event]) == '{"fs": 30000.0}'
    assert db.get_event_inputs(event_id=event).column("artifact_id") == [raw]
    file_row = db.get_artifacts(artifact_id=output)[0]
    assert (file_row["subject_id"], file_row["session_id"], file_row["checksum"],
            file_row["created_by"]) == (world.subject, world.session, sha("v1"), world.person)

    counts = lambda: tuple(db.run_query(f"SELECT count(*) AS n FROM lab.{t}")[0]["n"]  # noqa: E731
                           for t in ("event", "artifact", "event_input", "artifact_disposition"))
    before = counts()
    again = record(world, event, digest, inputs=inputs, outputs=files)
    assert again["outcome"] == "existing" and again["output_ids"] == [output]
    assert again["unchanged"] == [False] and counts() == before
    with raises("idConflict"):
        record(world, event, sha("another record"), inputs=inputs, outputs=files)
    assert counts() == before


def test_record_event_outputs_and_replaced_files(world):
    db = world.db
    path = f"{world.subject}/s1/extract.mat"
    first = record(world, new_id(), sha("run 1"), outputs=[
        {"storage_root_id": world.root, "relative_path": path, "checksum": sha("v1")}])
    old_file = first["output_ids"][0]

    # New bytes at the same path: the old row is recorded as replaced by the new one.
    second = record(world, new_id(), sha("run 2"), outputs=[
        {"storage_root_id": world.root, "relative_path": path, "checksum": sha("v2"),
         "replaces": old_file}])
    new_file = second["output_ids"][0]
    latest = db.get_artifact_dispositions(artifact_id=old_file, latest_per_file=True)[0]
    assert (latest["disposition"], latest["successor_artifact_id"], latest["occurred_at"]) == (
        "replaced", new_file, when(11, 30))
    assert db.get_artifacts(storage_root_id=world.root, relative_path=path,
                            present_only=True).column("artifact_id") == [new_file]

    # The first bytes written again: the same row, listed as unchanged, and restored.
    third_id = new_id()
    third = record(world, third_id, sha("run 3"), outputs=[
        {"storage_root_id": world.root, "relative_path": path, "checksum": sha("v1"),
         "replaces": new_file},
        {"storage_root_id": world.root, "relative_path": path + ".log",
         "checksum": sha("log")}])
    assert third["output_ids"][0] == old_file and third["unchanged"] == [True, False]
    assert db.get_events(event_id=third_id)[0]["attributes"]["unchanged_outputs"] == [old_file]
    assert db.get_artifact_dispositions(artifact_id=old_file, latest_per_file=True)[0][
        "disposition"] == "restored"
    assert db.get_artifact_dispositions(artifact_id=new_file, latest_per_file=True)[0][
        "disposition"] == "replaced"
    resent = record(world, third_id, sha("run 3"), outputs=[
        {"storage_root_id": world.root, "relative_path": path, "checksum": sha("v1"),
         "replaces": new_file},
        {"storage_root_id": world.root, "relative_path": path + ".log",
         "checksum": sha("log")}])
    assert resent["outcome"] == "existing" and resent["unchanged"] == [True, False]
    assert resent["output_ids"] == third["output_ids"]


def test_record_event_missing_inputs(world):
    db = world.db
    missing, gone = new_id(), new_id()
    raw = world.artifact(world.recording(), "raw.dat")
    event = new_id()
    args = dict(inputs=[{"artifact_id": raw}, {"artifact_id": missing}],
                outputs=[{"storage_root_id": world.root, "checksum": sha("o"),
                          "relative_path": f"{world.subject}/s1/o.mat", "replaces": gone}])
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        record(world, event, sha("r"), **args)
    assert db.get_events(event_id=event) == []                     # nothing half written
    out = record(world, event, sha("r"), missing_inputs="skip", **args)
    assert out["skipped_inputs"] == [missing] and out["skipped_replaces"] == [gone]
    assert db.get_event_inputs(event_id=event).column("artifact_id") == [raw]

    # Sent again (the answer to the first send was lost): what that send left
    # out is still out, and is said again, so the caller can still add it.
    again = record(world, event, sha("r"), missing_inputs="skip", **args)
    assert again["outcome"] == "existing"
    assert again["skipped_inputs"] == [missing] and again["skipped_replaces"] == [gone]
    # Once the input's file is there and its edge added, it is no longer left out.
    db.add_artifact(artifact_id=missing, produced_by_event_id=world.recording(),
                    storage_root_id=world.root, relative_path=f"{world.subject}/s1/late.dat",
                    checksum=sha("late input"), session_id=world.session)
    assert record(world, event, sha("r"), missing_inputs="skip", **args)[
        "skipped_inputs"] == [missing]                              # no edge yet
    db.add_event_input(event_id=event, artifact_id=missing, if_exists="skip")
    done = record(world, event, sha("r"), missing_inputs="skip", **args)
    assert done["skipped_inputs"] == [] and done["skipped_replaces"] == [gone]


def test_record_event_compares_paths_as_the_database_writes_them(world):
    db = world.db
    windows = f"{world.subject}\\s1\\paths\\out.mat"           # fullfile on Windows
    stored = f"{world.subject}/s1/paths/out.mat"
    output = {"storage_root_id": world.root, "relative_path": windows, "checksum": sha("p1")}
    event = new_id()
    first = record(world, event, sha("paths 1"), outputs=[output])
    assert world.text("SELECT relative_path AS v FROM lab.artifact WHERE artifact_id = %s",
                      first["output_ids"]) == stored
    # Sent again: the file it registered is found under the path as given.
    again = record(world, event, sha("paths 1"), outputs=[output])
    assert (again["outcome"], again["output_ids"]) == ("existing", first["output_ids"])
    # Another record of the same bytes, spelt another way: the same row, unchanged.
    for spelling in (windows, stored + "/", f" {world.subject}//s1/./paths/out.mat\t"):
        out = record(world, new_id(), sha("paths " + spelling),
                     outputs=[dict(output, relative_path=spelling)])
        assert (out["output_ids"], out["unchanged"]) == (first["output_ids"], [True])
    # Two outputs that are one file are refused, also when spelt differently.
    count = db.run_query("SELECT count(*) AS n FROM lab.event")[0]["n"]
    with raises("invalidValue"):
        record(world, new_id(), sha("paths twice"),
               outputs=[dict(output, checksum=sha("p2")),
                        dict(output, relative_path=stored, checksum=sha("p3"))])
    assert db.run_query("SELECT count(*) AS n FROM lab.event")[0]["n"] == count
    # The getters compare the same way.
    assert db.get_artifacts(storage_root_id=world.root, relative_path=windows).column(
        "artifact_id") == first["output_ids"]
    assert db.get_sessions(storage_root_id=world.root,
                           relative_path=f"{world.subject}\\s1\\").column(
        "session_id") == [world.session]


def test_record_event_refuses_a_file_whose_rows_are_withdrawn(world):
    db = world.db
    path = f"{world.subject}/s1/withdrawn.mat"
    output = {"storage_root_id": world.root, "relative_path": path, "checksum": sha("w1")}
    first = record(world, new_id(), sha("w run 1"), outputs=[output])
    row = first["output_ids"][0]
    count = lambda: db.run_query("SELECT count(*) AS n FROM lab.event")[0]["n"]  # noqa: E731
    before = count()

    # Retracted: the row is not reused (the new event would produce nothing,
    # and no active row would describe the file).
    db.retract_artifact(row, "a bad run")
    with raises("fileWithdrawn") as info:
        record(world, new_id(), sha("w run 2"), outputs=[output])
    assert row in str(info.value) and "retracted" in str(info.value)
    assert count() == before

    # Corrected to describe another file: the row there is not this file's.
    other = {"storage_root_id": world.root, "relative_path": f"{world.subject}/s1/moved.mat",
             "checksum": sha("w2")}
    moved_from = record(world, new_id(), sha("w run 3"), outputs=[other])["output_ids"][0]
    before = count()
    moved_to = db.supersede_artifact(moved_from, overrides={
        "relative_path": f"{world.subject}/s1/elsewhere/moved.mat"})
    with raises("fileWithdrawn") as info:
        record(world, new_id(), sha("w run 4"), outputs=[other])
    assert moved_from in str(info.value) and moved_to in str(info.value)
    assert count() == before

    # Superseding the retracted row restores it: then it is reused.
    restored = db.supersede_artifact(row)
    out = record(world, new_id(), sha("w run 5"), outputs=[output])
    assert (out["output_ids"], out["unchanged"]) == ([restored], [True])


def test_record_event_checks_before_it_writes(world):
    db = world.db
    before = db.run_query("SELECT count(*) AS n FROM lab.event")[0]["n"]
    output = {"storage_root_id": world.root, "relative_path": "a/b.mat", "checksum": sha("b")}
    bad_calls = [
        dict(digest="xyz"),
        dict(event_id="not-a-uuid"),
        dict(detail={"weight_g": 70}),
        dict(detail={"status": "done"}),
        dict(inputs=[{"role": "raw"}]),
        dict(inputs=[{"artifact_id": new_id(), "weight": 1}]),
        dict(outputs=[{"storage_root_id": world.root, "checksum": sha("b")}]),
        dict(outputs=[dict(output, produced_by_event_id=new_id())]),
        dict(outputs=[dict(output, checksum_algo="crc32")]),
        dict(outputs=[output, dict(output, checksum=sha("c"))]),
        dict(missing_inputs="ignore"),
        dict(attributes={"client_digest": "mine"}),
        dict(attributes="{}"),
    ]
    same = new_id()
    bad_calls.append(dict(inputs=[{"artifact_id": same}, {"artifact_id": same.upper()}]))
    for bad in bad_calls:
        args = dict(event_id=new_id(), digest=sha("d"))
        args.update(bad)
        with raises("invalidValue"):
            record(world, args.pop("event_id"), args.pop("digest"), **args)
    with raises("unzonedTime"):
        record(world, new_id(), sha("d"), occurred_at=datetime.datetime(2026, 7, 2, 10))
    with raises("unzonedTime"):
        record(world, new_id(), sha("d"), detail={"started_at": datetime.datetime(2026, 7, 2)})
    with raises("invalidValue"):                    # text is not an instant
        record(world, new_id(), sha("d"), detail={"finished_at": "2026-07-02 10:05"})
    with raises("invalidValue"):                    # a size is a whole number of bytes
        record(world, new_id(), sha("d"), outputs=[dict(output, size_bytes=10.5)])
    with raises("invalidValue"):
        db.record_event("recording", event_id=new_id(), digest=sha("d"), occurred_at=when(),
                        session_id=world.session, detail={"n_channels": 4.5})
    with raises("invalidValue"):
        db.record_event("surgery", event_id=new_id(), digest=sha("d"), occurred_at=when())
    assert db.run_query("SELECT count(*) AS n FROM lab.event")[0]["n"] == before

    for event_type, detail in (("recording", {"modality": "ephys", "n_channels": 4}),
                               ("behavior", {"task": "2AFC", "trials_completed": 10}),
                               ("husbandry", {"measure": "weight", "weight_g": 70.5})):
        event = new_id()
        out = db.record_event(event_type, event_id=event, digest=sha(event_type),
                              occurred_at=when(), session_id=world.session, detail=detail)
        assert out["outcome"] == "inserted"
        assert db.get_event_detail(event_id=event)[0]["event_type"] == event_type


# ---------------------------------------------------------------------------
# Directory searches
# ---------------------------------------------------------------------------

def test_scan_directories(world):
    db = world.db
    assert db.can_edit_scan_directories()["insert"] is True
    assert {"epsych", "intan"} <= set(db.get_scan_layouts().column("code"))
    first = db.add_scan_directory(storage_root_id=world.root, relative_path="rig1/epsych",
                                  layout="epsych", time_zone="America/New_York",
                                  scan_interval_min=60)
    second = db.add_scan_directory(storage_root_id=world.root, relative_path="rig1/intan",
                                   layout="intan", time_zone="America/New_York",
                                   scan_interval_min=1440, window_start=" 01:00",
                                   window_end="05:00", min_age_min=720, mode="register",
                                   rig="rig1", pair_with=first, notes="nightly")
    rows = db.get_scan_directories(storage_root_id=world.root)
    assert rows.column("scan_directory_id") == [first, second]
    one, two = rows
    assert (one["mode"], one["min_age_min"], one["window_start_text"], one["created_by"]) == (
        "report", 1440, None, world.person)
    assert (two["window_start_text"], two["window_end_text"], two["pair_with"], two["rig"],
            two["scan_interval_min"], two["is_due"]) == ("01:00", "05:00", first, "rig1", 1440,
                                                         two["is_due"])
    assert db.get_scan_directories(storage_root_id=world.root, mode="register").column(
        "scan_directory_id") == [second]

    db.update_scan_directory(second, mode="off", scan_interval_min=30, window_start="22:00",
                             window_end="04:00")
    db.update_scan_directory(second, clear=["window", "rig", "pair_with", "notes"])
    row = db.get_scan_directories(scan_directory_id=second)[0]
    assert (row["mode"], row["scan_interval_min"], row["window_start_text"], row["rig"],
            row["pair_with"], row["notes"]) == ("off", 30, None, None, None, None)
    with raises("scanDirectoryNotFound"):
        db.update_scan_directory(2_000_000_000, mode="off")
    with raises("clearAndSet"):
        db.update_scan_directory(second, rig="x", clear="rig")
    with raises("invalidValue"):
        db.update_scan_directory(second, clear="mode")
    args = dict(storage_root_id=world.root, relative_path="rig2/x", layout="epsych",
                time_zone="America/New_York", scan_interval_min=60)
    for bad in (dict(window_start="01:00"), dict(window_start="1:00", window_end="05:00"),
                dict(window_start="24:00", window_end="05:00"),
                dict(window_start="03:00", window_end="03:00")):
        with raises("invalidWindow"):
            db.add_scan_directory(**dict(args, **bad))
    for bad in (dict(mode="on"), dict(scan_interval_min=0), dict(scan_interval_min=1.5),
                dict(min_age_min=-1)):
        with raises("invalidValue"):
            db.add_scan_directory(**dict(args, **bad))
    # The database's own refusals reach the caller with its message.
    with pytest.raises(psycopg.Error):              # nested in rig1/epsych
        db.add_scan_directory(**dict(args, relative_path="rig1/epsych/sub"))
    with pytest.raises(psycopg.Error):
        db.add_scan_directory(**dict(args, time_zone="EST5"))
    assert len(db.get_scan_directories(storage_root_id=world.root)) == 2

    runs = db.get_scan_runs(scan_directory_id=first)
    assert runs == [] and "is_running" in runs.columns and "details" in runs.columns
    files = db.get_scan_files(storage_root_id=world.root, path_prefix="rig1/epsych/",
                              status="held")
    assert files == [] and "mtime_ns" in files.columns
    assert db.get_scan_files(storage_root_id=world.root, latest_per_file=False) == []
    assert db.get_scan_files(storage_root_id=world.root, latest_per_file=None) == []
    with raises("invalidValue"):
        db.get_scan_files(status="lost")


def test_scan_logs_are_read_as_stored(world):
    db = world.db
    directory = db.add_scan_directory(storage_root_id=world.root, relative_path="rig3/epsych",
                                      layout="epsych", time_zone="America/New_York",
                                      scan_interval_min=60)
    run = db.run_query(
        "INSERT INTO lab.scan_run (scan_directory_id, command, mode, tool_version, host) "
        "VALUES (%s, 'run', 'report', 'test', 'here') RETURNING scan_run_id",
        [directory])[0]["scan_run_id"]
    mtime = 1764300000123456789                      # more digits than a double holds
    db.run_command(
        "INSERT INTO lab.scan_file (scan_run_id, storage_root_id, relative_path, size_bytes, "
        "mtime_ns, group_key, status, reason_code, reason) VALUES (%s, %s, %s, 12, %s, 'g', "
        "'held', 'would_correct', 'a person must look')",
        [run, world.root, "rig3/epsych/a_b%.mat", mtime])
    files = db.get_scan_files(storage_root_id=world.root, path_prefix="rig3/epsych/a_b%",
                              status="held")
    assert len(files) == 1
    assert (files[0]["mtime_ns"], files[0]["size_bytes"], files[0]["scan_directory_id"],
            files[0]["reason_code"]) == (str(mtime), 12, directory, "would_correct")
    assert db.get_scan_files(scan_run_id=run, latest_per_file=False).column(
        "relative_path") == ["rig3/epsych/a_b%.mat"]
    assert db.get_scan_files(storage_root_id=world.root, path_prefix="rig3/epsych/a_bX") == []
    runs = db.get_scan_runs(scan_directory_id=directory, limit=5)
    assert (runs[0]["scan_run_id"], runs[0]["has_result"], runs[0]["is_running"],
            runs[0]["outcome"]) == (run, False, True, None)
    assert db.get_scan_directories(scan_directory_id=directory)[0]["n_held"] == 1
    # Once searched, the directory's place is frozen by the database.
    with pytest.raises(psycopg.Error):
        db.update_scan_directory(directory, relative_path="rig3/elsewhere")


# ---------------------------------------------------------------------------
# The breeding colony and IACUC protocols
# ---------------------------------------------------------------------------

def test_breeder_pairs_litters_and_protocols_are_read(world):
    db = world.db
    dam, sire, pair = unique("BF-"), unique("BM-"), unique("P-")
    litter, code = unique("L-"), unique("R-")
    for subject in (dam, sire):
        db.add_subject(subject_id=subject, project_id=world.project,
                       species_code="meriones_unguiculatus")
    db.run_command("INSERT INTO lab.breeder_pair (pair_code, dam_subject_id, sire_subject_id, "
                   "arrived_on) VALUES (%s, %s, %s, '2025-01-10')", [pair, dam, sire])
    db.run_command("INSERT INTO lab.litter (litter_id, pair_code, litter_number, born_on, n_pups) "
                   "VALUES (%s, %s, 1, '2025-05-01', 3)", [litter, pair])
    db.run_command("INSERT INTO lab.protocol (code, title, approved_on, expires_on) "
                   "VALUES (%s, 'Test protocol', '2019-06-26', '2022-06-25')", [code])

    assert db.get_breeder_pairs(pair_code=pair).column("dam_subject_id") == [dam]
    assert db.get_breeder_pairs(subject_id=sire).column("pair_code") == [pair]
    assert db.get_breeder_pairs(subject_id=dam, pair_code=unique("P-")).column("pair_code") == []
    rows = db.get_litters(pair_code=pair)
    assert rows.column("litter_id") == [litter]
    assert (rows[0]["n_pups"], rows[0]["born_on"]) == (3, datetime.date(2025, 5, 1))
    assert db.get_litters(litter_id=litter).column("pair_code") == [pair]
    protocol = db.get_protocols(code=code)
    assert protocol.columns[-1] == "is_expired"
    assert (protocol[0]["is_expired"], protocol[0]["expires_on"]) == (
        True, datetime.date(2022, 6, 25))

    # A birth names a litter that exists.
    event = db.add_birth_event(subject_id=world.subject, occurred_at=when(), litter_id=litter,
                               dam_subject_id=dam, sire_subject_id=sire)
    assert db.get_event_detail(event_id=event)[0]["litter_id"] == litter
    with pytest.raises(psycopg.errors.ForeignKeyViolation, match="litter"):
        db.add_birth_event(subject_id=world.subject, occurred_at=when(), litter_id=unique("NO-"))


def test_protocol_assignments_are_a_log_with_withdrawals(world):
    db = world.db
    old, new = unique("R-OLD-"), unique("R-NEW-")
    db.run_command("INSERT INTO lab.protocol (code, expires_on) VALUES (%s, '2022-06-25'), "
                   "(%s, '2099-06-25')", [old, new])
    db.run_command("INSERT INTO lab.protocol_species_limit (protocol_code, species_code, "
                   "approved_n, note) VALUES (%s, 'meriones_unguiculatus', 1, 'letter')", [new])

    # The Master Log gives no date: the assignment says so, and where it came from.
    first = db.assign_protocol(world.subject, old, attributes={"import": {"source_value": old}})
    second = db.assign_protocol(world.subject, new, assigned_on=datetime.date(2025, 7, 1),
                                note="moved")
    assert isinstance(first, int) and second > first
    now = db.get_protocol_assignments(subject_id=world.subject)
    assert now.column("assignment_id") == [second]
    assert (now[0]["protocol_code"], now[0]["assigned_on"], now[0]["assigned_by"]) == (
        new, datetime.date(2025, 7, 1), world.person)
    assert now[0]["assigned_login"]
    assert db.get_protocol_assignments(protocol_code=new).column("subject_id") == [world.subject]
    history = db.get_protocol_assignments(subject_id=world.subject, current_only=False)
    assert history.column("assignment_id") == [first, second]
    assert history.column("is_current") == [False, True]
    assert history[0]["assigned_on"] is None
    assert history[0]["attributes"] == {"import": {"source_value": old}}
    assert world.text("SELECT assigned_on::text AS v FROM lab.protocol_assignment "
                      "WHERE assignment_id = %s", [second]) == "2025-07-01"

    # What the database refuses reaches the caller with its message.
    with pytest.raises(psycopg.Error, match="is already on protocol"):
        db.assign_protocol(world.subject, new)
    with pytest.raises(psycopg.Error, match="which is earlier"):
        db.assign_protocol(world.subject, old, assigned_on="2025-06-30")
    with pytest.raises(psycopg.Error, match="is not registered"):
        db.assign_protocol(world.subject, new.lower())
    # What is refused here, before anything is sent.
    with raises("invalidValue"):
        db.assign_protocol(world.subject, new, attributes=["not", "an", "object"])
    with raises("invalidValue"):
        db.assign_protocol(world.subject, new, assigned_on="1 July 2025")
    with raises("invalidValue"):
        db.assign_protocol(world.subject, None)
    with raises("reasonRequired"):
        db.withdraw_protocol_assignment(second, "  ")
    with raises("invalidValue"):
        db.withdraw_protocol_assignment(1.5, "a fraction is no id")

    # Withdrawn: it stays in the log, marked; the one before is current again
    # and only that one is counted.
    withdrawal = db.withdraw_protocol_assignment(second, "entered for the wrong animal")
    assert db.get_protocol_assignments(subject_id=world.subject).column("assignment_id") == [first]
    row = db.get_protocol_assignments(subject_id=world.subject, current_only=False)[1]
    assert (row["assignment_id"], row["is_withdrawn"], row["is_current"], row["withdrawal_id"],
            row["withdrawal_reason"], row["withdrawn_by"]) == (
        second, True, False, withdrawal, "entered for the wrong animal", world.person)
    with pytest.raises(psycopg.Error, match="already withdrawn"):
        db.withdraw_protocol_assignment(second, "again")

    usage = db.get_protocol_usage(protocol_code=new)
    assert [(r["species_code"], r["approved_n"], r["n_ever_assigned"], r["n_current_alive"],
             r["n_remaining"], r["limit_note"]) for r in usage] == [
        ("meriones_unguiculatus", 1, 0, 0, 1, "letter")]
    usage = db.get_protocol_usage(protocol_code=old, species_code="meriones_unguiculatus")
    assert [(r["approved_n"], r["n_ever_assigned"], r["n_current_alive"]) for r in usage] == [
        (None, 1, 1)]

    # The subject is alive on a protocol that has expired.
    found = [(r["severity"], r["detail"]) for r in db.check_integrity()
             if r["check_name"] == "subject_protocol_expired" and r["subject"] == world.subject]
    assert found == [("error", f"on protocol {old} (assignment {first}), "
                               "whose approval ended on 2022-06-25")]


# ---------------------------------------------------------------------------
# Raw SQL and the integrity report
# ---------------------------------------------------------------------------

def test_a_result_with_two_columns_of_one_name_is_refused(db):
    with raises("duplicateColumns") as info:
        db.run_query("SELECT 1 AS a, 2 AS a, 3 AS b")
    assert " a;" in str(info.value)
    assert db.run_query("SELECT 1 AS a, 2 AS b")[0] == {"a": 1, "b": 2}


def test_read_only_query(world):
    db = world.db
    rows = db.run_read_only_query("SELECT subject_id FROM lab.subject WHERE subject_id = %s",
                                  [world.subject])
    assert rows.column("subject_id") == [world.subject]
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        db.run_read_only_query("UPDATE lab.subject SET notes = 'x' WHERE subject_id = %s "
                               "RETURNING subject_id", [world.subject])
    with pytest.raises(psycopg.Error):              # several commands in one text
        db.run_read_only_query("SELECT 1; COMMIT; UPDATE lab.subject SET notes = 'x'")
    assert db.get_subjects(subject_id=world.subject)[0]["notes"] is None
    assert db.connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    assert db.run_query("SHOW transaction_read_only")[0]["transaction_read_only"] == "off"
    with raises("notReadOnly"):                     # a statement that ends the transaction
        db.run_read_only_query("COMMIT")
    assert db.connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    db.update_subject(world.subject, notes="still writable")
    with db.connection.transaction():
        with raises("transactionInProgress"):
            db.run_read_only_query("SELECT 1 AS n")


def test_a_write_inside_the_owners_transaction_is_refused(world):
    conninfo = world.db.connection.info.dsn + " password=" + (
        world.db.connection.info.password or "")
    with psycopg.connect(conninfo, autocommit=True) as shared:
        client = CarasLabDB(connection=shared, person_id=world.person)

        def weigh(grams):
            return client.add_husbandry_event(subject_id=world.subject, occurred_at=when(),
                                              measure="weight", weight_g=grams)

        def weights():
            return world.db.run_query(
                "SELECT h.weight_g::text AS v FROM lab.husbandry_event h JOIN lab.event e "
                "USING (event_id) WHERE e.subject_id = %s ORDER BY h.weight_g",
                [world.subject]).column("v")

        # A write of several statements is a transaction of the client's own ...
        first = weigh(70.5)
        assert weights() == ["70.5"]
        # ... and inside the owner's it is refused, rather than made a savepoint
        # of it: committed with the owner's work, or rolled back with it.
        with shared.transaction(force_rollback=True):
            for write in (lambda: weigh(71),
                          lambda: client.supersede_event(first, detail_overrides={"weight_g": 72}),
                          lambda: client.add_tag("event", first, ["qc:pass", "pilot"]),
                          lambda: client.run_read_only_query("SELECT 1 AS n")):
                with raises("transactionInProgress"):
                    write()
            assert shared.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS
        assert weights() == ["70.5"]
        # The same when the transaction was opened with a statement.
        client.run_command("BEGIN")
        with raises("transactionInProgress"):
            weigh(71)
        client.run_command("ROLLBACK")
        weigh(71.5)
        assert weights() == ["70.5", "71.5"]
        # Inside a transaction of its own the client nests: one commit, or none.
        with client._transaction():
            client.add_tag("event", first, ["qc:pass", "pilot"])
            weigh(72.5)
        assert weights() == ["70.5", "71.5", "72.5"]
        with pytest.raises(psycopg.errors.CheckViolation):
            with client._transaction():
                weigh(73.5)
                weigh(-1)
        assert weights() == ["70.5", "71.5", "72.5"]
        assert shared.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        assert sorted(client.get_entity_tags("event", first).column("tag")) == [
            "qc:pass", "tag:pilot"]


def test_integrity_report_and_frames(world):
    db = world.db
    artifact = world.artifact(world.recording(), "raw.dat")
    report = db.check_integrity()
    assert report.columns == ("severity", "check_name", "subject", "detail")
    assert ("warning", "artifact_never_verified") in [
        (r["severity"], r["check_name"]) for r in report if r["subject"] == artifact]
    pd = pytest.importorskip("pandas")
    frame = db.get_artifacts(artifact_id=artifact).to_frame()
    assert list(frame.columns) == list(db.get_artifacts(artifact_id=artifact).columns)
    assert frame["artifact_id"][0] == artifact and str(frame["size_bytes"].dtype) == "object"
    events = db.get_events(subject_id=world.subject).to_frame()
    assert str(events["occurred_at"].dtype).startswith("datetime64")
    assert events["occurred_at"][0] == pd.Timestamp(when())
    assert len(db.get_events(event_id=new_id()).to_frame().columns) == len(events.columns)


def test_the_demo_script_runs(monkeypatch, capsys):
    monkeypatch.setenv("PGDATABASE", TEST_DB)
    runpy.run_path(str(REPO / "examples" / "caraslabdb_demo.py"), run_name="__main__")
    assert "demo finished for subject G-" in capsys.readouterr().out


def test_record_event_sent_again_after_a_correction_still_knows_the_replaced_file(world):
    # The disposition names the output's row at the time; after the event is
    # corrected the file's current row is a new one of its correction chain,
    # and the 'replaced' row is still recorded: not reported as skipped.
    db = world.db
    path = f"{world.subject}/s1/corrected.mat"
    old_file = record(world, new_id(), sha("before"), outputs=[
        {"storage_root_id": world.root, "relative_path": path, "checksum": sha("c v1")}])[
        "output_ids"][0]
    event, digest = new_id(), sha("replacing run")
    files = [{"storage_root_id": world.root, "relative_path": path, "checksum": sha("c v2"),
              "replaces": old_file}]
    first = record(world, event, digest, outputs=files)
    assert first["skipped_replaces"] == []
    db.supersede_event(event, detail_overrides={"code_version": "v2"})
    again = record(world, event, digest, outputs=files)
    assert again["outcome"] == "existing"
    assert again["output_ids"] != first["output_ids"]           # the corrected row
    assert again["skipped_replaces"] == []

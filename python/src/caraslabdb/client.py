"""The CarasLabDB client class."""

from __future__ import annotations

from . import _values as V
from ._artifacts import Artifacts
from ._base import Base
from ._events import Events
from ._protocols import Protocols
from ._reference import Reference
from ._scans import Scans
from ._tags import Tags
from ._variables import Variables


class CarasLabDB(Reference, Events, Artifacts, Tags, Variables, Scans, Protocols, Base):
    """Read and write the Caras Lab metadata database (schema `lab`) from Python.

    The Python counterpart of the MATLAB class @CarasLabDB: the same
    methods under snake_case names (addRecordingEvent -> add_recording_event,
    SubjectId= -> subject_id=), the same SQL, the same write paths
    (lab.fn_tag, lab.fn_set_variable, lab.fn_retract, supersede for
    corrections). See design_docs/python-r-clients.md.

        from datetime import datetime
        from caraslabdb import CarasLabDB

        db = CarasLabDB(host="nas-main.lab", dbname="lab", user="jdoe", password=secret)
        pid = db.add_project(name="Gerbil AC plasticity")
        db.add_subject(subject_id="G-0421", project_id=pid,
                       species_code="meriones_unguiculatus", sex="M")
        sid = db.add_session(subject_id="G-0421", label="2026-07-02_pen1",
                             storage_root_id=1, relative_path="G-0421/2026-07-02_pen1")
        eid = db.add_recording_event(subject_id="G-0421", session_id=sid,
                                     occurred_at=datetime.now().astimezone(),
                                     acquisition_system_code="intan_rhx",
                                     sample_rate_hz=30000, n_channels=64, duration_s=1800)
        out = db.add_artifact_from_file("/mnt/data/G-0421/2026-07-02_pen1/raw.dat",
                                        produced_by_event_id=eid, storage_root_id=1,
                                        root_path="/mnt/data", role="raw")
        rows = db.get_artifacts(subject_id="G-0421")      # a Rows: a list of dicts
        frame = rows.to_frame()                           # a pandas DataFrame

    Connection. user, password, host, port and dbname are passed to libpq;
    one that is not given comes from the PG* environment variables, the
    password also from ~/.pgpass (%APPDATA%\\postgresql\\pgpass.conf), so a
    script need not hold it. dbname falls back to PGDATABASE and then to
    "lab". Every lab member connects with a login of their own.
    connection= takes an open psycopg connection instead (it must be in
    autocommit mode). connect_timeout, statement_timeout and lock_timeout
    are in seconds; time_zone sets the zone timestamps are read in (default:
    the server's or the login's).

    The current person. person_id=, person_email= or person_name= names the
    person written to recorded_by / created_by; with none of them it is the
    person the database login is mapped to (lab.person.db_login). When that
    is nobody either, a "noCurrentPerson" warning says rows will be written
    with a NULL recorded_by -- the database still stamps the login.

    Reading. The get_* methods return Rows: a list of dicts with a
    `columns` attribute and to_frame(). By default they read the *_active
    views (rows neither superseded nor retracted); pass active_only=False,
    or construct with use_active_views=False, for full history.

    Values. A uuid is its text; a `numeric` column is a decimal.Decimal and
    a float written to one is stored with the digits it prints with (71.9 as
    71.9); a timestamp is a datetime with its zone, and a datetime without a
    zone is refused ("unzonedTime") rather than guessed; jsonb is a dict or
    list, or JsonText to send JSON text as written. None means "not given":
    the column is left to its default.

    Errors. This client raises CarasLabDBError with an `identifier`
    ("eventNotFound", "invalidValue", "idConflict", ...; the MATLAB
    identifier without its "CarasLabDB:" prefix). What the database refuses
    -- a constraint, a trigger, a missing privilege -- reaches the caller as
    the psycopg error with the database's message.

    The schema version is read at connection; another version than
    SCHEMA_VERSION_EXPECTED is an error unless allow_schema_mismatch=True.
    """

    # The static helpers of the MATLAB class, also importable from the package.
    normalize_tag = staticmethod(V.normalize_tag)
    parse_tag = staticmethod(V.parse_tag)
    display_tag = staticmethod(V.display_tag)
    normalize_variable_name = staticmethod(V.normalize_variable_name)
    record_event_columns = staticmethod(V.record_event_columns)
    file_checksum = staticmethod(V.file_checksum)
    json_text = staticmethod(V.json_text)

    def __repr__(self) -> str:
        state = "open" if self.is_open() else "closed"
        return (f"<CarasLabDB schema={self.schema!r} version={self.schema_version} "
                f"person={self.current_person_id} ({state})>")

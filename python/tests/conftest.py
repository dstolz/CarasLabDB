"""Fixtures for the tests that need a database.

They are skipped unless CARASLABDB_TEST_DB names a scratch database that
already has design_docs/schema.sql and design_docs/grants.sql applied; the
rest of the connection comes from the PG* environment, as for the MCP
server's tests:

    createdb lab_pyclient
    psql -X -q -v ON_ERROR_STOP=1 -d lab_pyclient -f design_docs/schema.sql -f design_docs/grants.sql
    CARASLABDB_TEST_DB=lab_pyclient python -m pytest python/tests

The tests commit what they write (each makes its own person, storage root,
project, subject and session under random names), so give them a database of
their own. The login must be a superuser: two tests create a throw-away
login in lab_rw and drop it again.
"""

import datetime
import hashlib
import os
import uuid
import warnings
import zoneinfo

import pytest

from caraslabdb import CarasLabDB, CarasLabDBError, CarasLabDBWarning

TEST_DB = os.environ.get("CARASLABDB_TEST_DB")
ZONE = zoneinfo.ZoneInfo("America/New_York")


def raises(identifier):
    """pytest.raises for a CarasLabDBError with this identifier."""
    class _Check:
        def __enter__(self):
            self._ctx = pytest.raises(CarasLabDBError)
            self.info = self._ctx.__enter__()
            return self.info

        def __exit__(self, *exc):
            done = self._ctx.__exit__(*exc)
            assert self.info.value.identifier == identifier, str(self.info.value)
            return done
    return _Check()


def connect(**kwargs):
    """A client on the test database; the "no current person" warning is expected here."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", CarasLabDBWarning)
        return CarasLabDB(dbname=TEST_DB, **kwargs)


def unique(prefix=""):
    return prefix + uuid.uuid4().hex[:10]


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def when(hour=10, minute=0, micro=0, day=2):
    """A zoned time on 2026-07-<day>."""
    return datetime.datetime(2026, 7, day, hour, minute, 0, micro, tzinfo=ZONE)


class World:
    """One test's own rows: a person (the current one), a root, a project, a subject, a session."""

    def __init__(self, db):
        self.db = db
        self.person = db.add_person(full_name="Tester " + unique(),
                                    email=unique("t") + "@lab.test")
        db.set_person(person_id=self.person)
        self.root = db.add_storage_root(name=unique("root-"))
        self.project = db.add_project(name=unique("project-"))
        self.subject = unique("G-")
        db.add_subject(subject_id=self.subject, project_id=self.project,
                       species_code="meriones_unguiculatus", sex="F")
        self.session = db.add_session(subject_id=self.subject, label="s1",
                                      storage_root_id=self.root,
                                      relative_path=f"{self.subject}/s1")

    def recording(self, **more):
        args = dict(subject_id=self.subject, session_id=self.session, occurred_at=when(),
                    acquisition_system_code="intan_rhx", sample_rate_hz=30000, n_channels=64)
        args.update(more)
        return self.db.add_recording_event(**args)

    def analysis(self, **more):
        args = dict(subject_id=self.subject, session_id=self.session, occurred_at=when(11),
                    pipeline_name="kilosort4", status="succeeded")
        args.update(more)
        return self.db.add_analysis_event(**args)

    def artifact(self, event_id, name, content=None, **more):
        args = dict(produced_by_event_id=event_id, storage_root_id=self.root,
                    relative_path=f"{self.subject}/s1/{name}",
                    checksum=sha(content or self.subject + name), session_id=self.session)
        args.update(more)
        return self.db.add_artifact(**args)

    def text(self, sql, params=()):
        """One value, as the text the database prints for it."""
        return self.db.run_query(sql, params)[0]["v"]


@pytest.fixture()
def db():
    client = connect()
    yield client
    client.disconnect()


@pytest.fixture()
def world(db):
    return World(db)

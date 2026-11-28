"""CarasLabDB from Python -- usage walkthrough.

The Python counterpart of examples/carasLabDB_demo.m: connect, reference
data, a subject and a session, a recording and its file, tags, variables, an
analysis that consumes the file, retrieval, lineage, a correction and a
retraction. A script for reading and adapting. It assumes a reachable
database whose schema was created from design_docs/schema.sql, and writes to
it: point it at a scratch database, not at the lab's.

    pip install -e python            # from a checkout of the repository
    PGHOST=localhost PGDATABASE=lab_test PGUSER=jdoe python examples/caraslabdb_demo.py

Every name it creates ends in a random suffix, so it can be run again.
"""

import hashlib
import uuid
import warnings
from datetime import date, datetime, timedelta

from caraslabdb import CarasLabDB, CarasLabDBWarning, JsonText

suffix = uuid.uuid4().hex[:8]

# --- Connect ----------------------------------------------------------------
# Host, database, login and password come from the PG* environment variables
# and the password file (~/.pgpass); any of them can be given here instead
# (host=, dbname=, user=, password=). With a login of your own that the
# administrator has mapped to you (lab.person.db_login) the current person is
# taken from the login; otherwise name one with person_email=.
with warnings.catch_warnings():
    warnings.simplefilter("ignore", CarasLabDBWarning)     # "no current person", set below
    db = CarasLabDB()
assert db.is_open()

person = db.add_person(full_name="Demo Person " + suffix, email=f"demo.{suffix}@lab.test")
db.set_person(person_id=person)

# --- Reference rows, a project, a subject and a session ---------------------
root = db.add_storage_root(name="nas-demo-" + suffix, description="demo storage root")
db.add_probe(manufacturer="Cambridge NeuroTech", model="H6", n_channels=64,
             geometry={"layout": "linear", "pitch_um": 20})

project = db.add_project(name="Gerbil AC plasticity " + suffix, started_on=date(2026, 1, 1))
db.add_project_member(project_id=project, person_id=db.current_person_id, role="PI")
db.add_project_artifact(project_id=project, title="Grant aims", kind="google_doc",
                        uri="https://docs.google.com/document/d/abc123/edit")

subject = "G-" + suffix
db.add_subject(subject_id=subject, project_id=project, species_code="meriones_unguiculatus",
               sex="M", date_of_birth=date(2026, 1, 15))

now = datetime.now().astimezone()           # a datetime must carry its time zone
session = db.add_session(subject_id=subject, label="2026-07-02_pen1", storage_root_id=root,
                         relative_path=f"{subject}/2026-07-02_pen1", started_at=now,
                         rig="rig-A")

# --- A recording event (it must reference a session) and its raw file -------
recording = db.add_recording_event(
    subject_id=subject, session_id=session, occurred_at=now,
    acquisition_system_code="intan_rhx", sample_rate_hz=30000, n_channels=64,
    duration_s=1800, hardware_config={"gain": 200, "reference": "common_median"})

raw = db.add_artifact(
    produced_by_event_id=recording, storage_root_id=root, session_id=session,
    relative_path=f"{subject}/2026-07-02_pen1/raw.dat",
    checksum=hashlib.sha256(b"raw " + suffix.encode()).hexdigest(),
    size_bytes=12_000_000_000, role="raw", format="dat")
# A file that is on disk is registered from its path instead; the size, the
# SHA-256 and the path relative to the storage root's mount are worked out:
#   db.add_artifact_from_file("/mnt/data/G-0421/2026-07-02_pen1/raw.dat",
#                             produced_by_event_id=recording, storage_root_id=root,
#                             root_path="/mnt/data", role="raw", session_id=session)

# --- Tags ---------------------------------------------------------------------
db.set_tag("artifact", raw, "stage:raw")
assert db.set_tag("artifact", raw, "stage:raw")["changed"] is False     # already set
db.add_tag("artifact", raw, ["topic:tonotopy", "pilot"], note="first penetration")
db.set_tag("subject", subject, "cohort:a")
db.set_tag("artifact", raw, "stage:preprocessed")                      # replaces stage:raw
print("tags:", db.get_entity_tags("artifact", raw).column("tag"))
print("preprocessed files of the session:",
      len(db.get_artifacts(session_id=session, tags="stage:preprocessed", not_tags="qc:fail")))

# --- Variables ---------------------------------------------------------------
db.set_variable("session", session, "Probe Depth", 1200, units="um")
db.set_variable("session", session, "probe depth", 1350)               # an update
print("probe depth:", db.get_variables("session", session)[0]["value"], "um")

# --- An analysis run that consumes the raw file and produces spikes ---------
analysis = db.add_analysis_event(
    subject_id=subject, session_id=session, occurred_at=now, pipeline_name="kilosort4",
    code_version="v4.0.1", parameters=JsonText('{"Th": [9, 3], "nblocks": 5}'),
    started_at=now, finished_at=now + timedelta(minutes=40), status="succeeded")
db.add_event_input(event_id=analysis, artifact_id=raw, role="raw")
spikes = db.add_artifact(
    produced_by_event_id=analysis, storage_root_id=root, session_id=session,
    relative_path=f"{subject}/2026-07-02_pen1/spikes.npy",
    checksum=hashlib.sha256(b"spikes " + suffix.encode()).hexdigest(), role="spikes",
    format="npy")

# --- Retrieval (the *_active views by default) ------------------------------
events = db.get_events(subject_id=subject)                 # Rows: a list of dicts
print("events:", [(e["event_type"], e["occurred_at"].isoformat()) for e in events])
detail = db.get_event_detail(event_id=recording)[0]
print("recording:", detail["sample_rate_hz"], "Hz,", detail["n_channels"], "channels")
lineage = db.artifact_lineage(spikes, direction="up")
print("spikes derive from:", [row["artifact_id"] for row in lineage if row["depth"] > 0])
# frame = db.get_artifacts(subject_id=subject).to_frame()   # a pandas DataFrame

# --- Husbandry: one sheet, one transaction ----------------------------------
ids = db.add_husbandry_batch([{"subject_id": subject, "weight_g": 71.9}], occurred_at=now)

# --- A correction: a superseding copy, never an UPDATE ----------------------
corrected = db.supersede_event(ids[0], detail_overrides={"weight_g": 72.4},
                               notes="scale re-read")
assert db.get_events(event_id=ids[0]) == []                 # the old row is history now
assert db.get_events(event_id=ids[0], active_only=False)[0]["superseded_by"] == corrected

# --- A retraction: a row that should never have been recorded ---------------
twice = db.add_husbandry_event(subject_id=subject, occurred_at=now, measure="weight",
                               weight_g=72.4)
db.retract_event(twice, "entered twice")

report = db.check_integrity()
print("integrity findings for this demo's files:",
      sorted({r["check_name"] for r in report if r["subject"] in (raw, spikes)}))
db.disconnect()
print("demo finished for subject", subject)

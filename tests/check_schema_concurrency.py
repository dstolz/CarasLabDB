#!/usr/bin/env python3
"""Checks of design_docs/schema.sql that need two writers at once.

tests/schema_test.sql runs in one session, so it cannot see what happens when
a second transaction writes while a first one has not committed. This check
opens two connections and makes the second one write while the first holds
its changes open, then asserts that the second waited for the first (it is
seen waiting on a lock) and that what both leave behind is what the rules say.

Run against a database that has schema.sql applied and that this check may
write to (it commits rows under random names; use a throw-away database):

    createdb lab_concurrency
    psql -X -q -v ON_ERROR_STOP=1 -d lab_concurrency -f design_docs/schema.sql
    PGDATABASE=lab_concurrency python tests/check_schema_concurrency.py

The connection comes from the PG* environment. Needs psycopg (v3). Exits
non-zero with a message on the first failure; prints
``check_schema_concurrency: OK``.
"""
import atexit
import hashlib
import json
import random
import sys
import threading
import time
import uuid
from collections import Counter

import psycopg

WAIT_S = 10.0       # how long the second writer is given to start waiting


def fail(msg):
    sys.exit("check_schema_concurrency: " + msg)


def check(ok, msg):
    if not ok:
        fail(msg)


def connect(autocommit=False):
    return psycopg.connect(autocommit=autocommit)


s = connect(autocommit=True)       # setup and reads, outside the two writers
tag = uuid.uuid4().hex[:8]         # keeps reruns on one database apart


def one(sql, params=()):
    row = s.execute(sql, params).fetchone()
    return row[0] if row else None


class Second(threading.Thread):
    """The second writer: runs SQL on its own connection and commits it."""

    def __init__(self, sql, params=()):
        super().__init__(daemon=True)
        self.conn = connect()
        self.pid = self.conn.info.backend_pid
        self.sql, self.params = sql, params
        self.result = self.error = None

    def run(self):
        try:
            cur = self.conn.execute(self.sql, self.params)
            self.result = cur.fetchone() if cur.description else None
            self.conn.commit()
        except psycopg.Error as exc:
            self.error = exc
            self.conn.rollback()

    def waits(self, what):
        """Start, and require that it is soon waiting on a lock."""
        self.start()
        deadline = time.monotonic() + WAIT_S
        while time.monotonic() < deadline:
            if not self.is_alive():
                fail("%s: the second writer did not wait for the first (result %r, error %r)"
                     % (what, self.result, self.error))
            if one("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid = %s AND NOT granted)",
                   (self.pid,)):
                return
            time.sleep(0.02)
        fail("%s: the second writer is not waiting on a lock" % what)

    def finish(self):
        self.join(WAIT_S * 3)
        check(not self.is_alive(), "the second writer never finished: %s" % self.sql)
        self.conn.close()
        return self


def refused(second, pattern, what):
    check(second.error is not None and pattern in str(second.error),
          "%s: expected an error with %r, got result %r, error %r"
          % (what, pattern, second.result, second.error))


project = one("INSERT INTO lab.project (name) VALUES (%s) RETURNING project_id::text",
              ("concurrency " + tag,))


# ---------------------------------------------------------------------------
# "Latest" is the order in which the policy accepted the rows (identity drawn
# after the lock), for tags, variables and dispositions.
# ---------------------------------------------------------------------------
ns = "cq" + tag
s.execute("INSERT INTO lab.tag_namespace (namespace, mutability, cardinality, applies_to) "
          "VALUES (%s, 'mutable', 'multi', ARRAY['project'])", (ns,))
s.execute("SELECT lab.fn_register_tag(%s), lab.fn_register_tag(%s)", (ns + ":a", ns + ":x"))
s.execute("SELECT lab.fn_tag('project', %s, %s)", (project, ns + ":x"))
first = connect()
first.execute("SELECT lab.fn_tag('project', %s, %s)", (project, ns + ":a"))
second = Second("SELECT lab.fn_tag('project', %s, %s)", (project, ns + ":x"))
second.waits("tag order")
first.execute("SELECT lab.fn_tag('project', %s, %s, 'remove')", (project, ns + ":x"))
first.commit()
second.finish()
check(second.error is None, "tag order: the second writer's add was refused: %s" % second.error)
check(one("SELECT array_agg(tag ORDER BY tag)::text FROM lab.tag_current "
          "WHERE entity_kind = 'project' AND entity_id = %s", (project,))
      == "{%s:a,%s:x}" % (ns, ns),
      "tag order: the add the policy accepted last is not the current state")

var = "cq order " + tag
s.execute("SELECT lab.fn_define_variable(%s, 'number', 'um')", (var,))
first.execute("SELECT lab.fn_set_variable('project', %s, %s, 1)", (project, var))
second = Second("SELECT lab.fn_set_variable('project', %s, %s, 2)", (project, var))
second.waits("variable order")
first.execute("SELECT lab.fn_set_variable('project', %s, %s, 3)", (project, var))
first.commit()
second.finish()
check(second.error is None, "variable order: the second value was refused: %s" % second.error)
check(one("SELECT value FROM lab.variable_current WHERE entity_kind = 'project' "
          "AND entity_id = %s AND variable = %s", (project, var)) == "2",
      "variable order: the value set last is not the current value")

root = one("INSERT INTO lab.storage_root (name) VALUES (%s) RETURNING root_id", ("cq-" + tag,))
subject = "CQ-" + tag
s.execute("INSERT INTO lab.subject (subject_id, project_id) VALUES (%s, %s)", (subject, project))
event = one("INSERT INTO lab.event (event_type, subject_id, occurred_at) "
            "VALUES ('husbandry', %s, now()) RETURNING event_id::text", (subject,))
s.execute("INSERT INTO lab.husbandry_event (event_id, measure, weight_g) VALUES (%s, 'weight', 60)",
          (event,))
artifact = one("INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, "
               "checksum) VALUES (%s, %s, %s, %s) RETURNING artifact_id::text",
               (event, root, subject + "/w.csv", "ab" * 32))
disposition = ("INSERT INTO lab.artifact_disposition (artifact_id, disposition, occurred_at) "
               "VALUES (%s, %s, now())")
first.execute(disposition, (artifact, "deleted"))
second = Second(disposition, (artifact, "deleted"))
second.waits("disposition order")
first.execute(disposition, (artifact, "restored"))
first.commit()
second.finish()
check(second.error is None, "disposition order: the second deletion was refused: %s" % second.error)
check(one("SELECT disposition FROM lab.artifact_disposition_latest WHERE artifact_id = %s",
          (artifact,)) == "deleted"
      and not one("SELECT EXISTS (SELECT 1 FROM lab.artifact_present WHERE artifact_id = %s)",
                  (artifact,)),
      "disposition order: the disposition recorded last is not the file's state")


# ---------------------------------------------------------------------------
# A freeze holds against a first value written while the definition changes,
# in either order.
# ---------------------------------------------------------------------------
var = "cq units " + tag
s.execute("SELECT lab.fn_define_variable(%s, 'number', 'um')", (var,))
first.execute("UPDATE lab.variable SET units = 'mm' WHERE name = %s", (var,))
second = Second("SELECT lab.fn_set_variable('project', %s, %s, 1200, p_units => 'um')",
                (project, var))
second.waits("units change, then a first value")
first.commit()
refused(second.finish(), "recorded in mm, not in um", "units change, then a first value")
check(one("SELECT count(*) FROM lab.variable_value WHERE variable = %s", (var,)) == 0,
      "a value in um was stored under a variable now in mm")

var = "cq units2 " + tag
s.execute("SELECT lab.fn_define_variable(%s, 'number', 'um')", (var,))
first.execute("SELECT lab.fn_set_variable('project', %s, %s, 1200)", (project, var))
second = Second("UPDATE lab.variable SET units = 'mm' WHERE name = %s", (var,))
second.waits("a first value, then a units change")
first.commit()
refused(second.finish(), "has values, so its value type and units are frozen",
        "a first value, then a units change")
check(one("SELECT units FROM lab.variable WHERE name = %s", (var,)) == "um",
      "the units of a variable with a value were changed")

ns = "cf" + tag
s.execute("INSERT INTO lab.tag_namespace (namespace, mutability, cardinality, applies_to) "
          "VALUES (%s, 'immutable', 'multi', ARRAY['project'])", (ns,))
s.execute("SELECT lab.fn_register_tag(%s), lab.fn_register_tag(%s)", (ns + ":a", ns + ":b"))
first.execute("UPDATE lab.tag_namespace SET cardinality = 'single' WHERE namespace = %s", (ns,))
second = Second("SELECT lab.fn_tag('project', %s, %s), lab.fn_tag('project', %s, %s)",
                (project, ns + ":a", project, ns + ":b"))
second.waits("namespace policy change, then assignments")
first.commit()
refused(second.finish(), "is immutable and single-valued", "namespace policy change, then assignments")
check(one("SELECT count(*) FROM lab.tag_current WHERE namespace = %s", (ns,)) == 0,
      "two tags were put in a namespace made single-valued meanwhile")

ns = "cg" + tag
s.execute("INSERT INTO lab.tag_namespace (namespace, mutability, cardinality, applies_to) "
          "VALUES (%s, 'immutable', 'multi', ARRAY['project'])", (ns,))
first.execute("SELECT lab.fn_tag('project', %s, %s), lab.fn_tag('project', %s, %s)",
              (project, ns + ":a", project, ns + ":b"))
second = Second("UPDATE lab.tag_namespace SET cardinality = 'single' WHERE namespace = %s", (ns,))
second.waits("assignments, then a namespace policy change")
first.commit()
refused(second.finish(), "is in use, so its policy is frozen",
        "assignments, then a namespace policy change")

# A published version binds its variables' units: the publication and a
# change of units happen one after the other, in either order.
var = "cq bound " + tag
s.execute("SELECT lab.fn_define_variable(%s, 'number', 'g')", (var,))
definition = ('{"format": 1, "sections": [{"fields": [{"widget": "number", "variable": "%s", '
              '"units": "g"}]}]}' % var)
first.execute("UPDATE lab.variable SET units = 'kg' WHERE name = %s", (var,))
second = Second("SELECT * FROM lab.fn_publish_form(%s, %s)", ("cq form " + tag, definition))
second.waits("units change, then a publication")
first.commit()
refused(second.finish(), "is recorded in kg, not in g", "units change, then a publication")

var = "cq bound2 " + tag
s.execute("SELECT lab.fn_define_variable(%s, 'number', 'g')", (var,))
definition = ('{"format": 1, "sections": [{"fields": [{"widget": "number", "variable": "%s", '
              '"units": "g"}]}]}' % var)
first.execute("SELECT * FROM lab.fn_publish_form(%s, %s)", ("cq form2 " + tag, definition))
second = Second("UPDATE lab.variable SET units = 'kg' WHERE name = %s", (var,))
second.waits("a publication, then a units change")
first.commit()
refused(second.finish(), "is bound to a field of form", "a publication, then a units change")

# Two first writers of one new variable: the second finds it defined only when
# its INSERT meets the first's row, and still compares its units and type.
var = "cq first " + tag
first.execute("SELECT lab.fn_set_variable('project', %s, %s, 1, p_units => 'um')", (project, var))
second = Second("SELECT lab.fn_set_variable('project', %s, %s, 2, p_units => 'mm')",
                (project, var))
second.waits("two first values of a new variable in other units")
first.commit()
refused(second.finish(), "is already defined as a number in um; asked for a number in mm",
        "two first values of a new variable in other units")
check(one("SELECT string_agg(value || ' ' || units, ',') FROM lab.variable_current "
          "WHERE variable = %s", (var,)) == "1 um",
      "a value in mm was stored under a variable defined in um meanwhile")

var = "cq first2 " + tag
first.execute("SELECT lab.fn_define_variable(%s, 'number', 'um')", (var,))
second = Second("SELECT lab.fn_define_variable(%s, 'text', 'um')", (var,))
second.waits("two definitions of a new variable as other types")
first.commit()
refused(second.finish(), "is already defined as a number in um; asked for a text in um",
        "two definitions of a new variable as other types")


# ---------------------------------------------------------------------------
# An entry being corrected takes no other change meanwhile.
# ---------------------------------------------------------------------------
ns = "ce" + tag
s.execute("INSERT INTO lab.tag_namespace (namespace, mutability, cardinality, applies_to) "
          "VALUES (%s, 'mutable', 'multi', ARRAY['event'])", (ns,))
s.execute("SELECT lab.fn_register_tag(%s), lab.fn_register_tag(%s)", (ns + ":a", ns + ":b"))
form = "cq entry " + tag
s.execute("SELECT * FROM lab.fn_publish_form(%s, %s)",
          (form, '{"format": 1, "sections": [{"fields": [{"widget": "text", '
                 '"variable": "cq comment"}]}]}'))
sf = one("SELECT lab.fn_add_subject_form(%s, %s)::text", (subject, form))
e1, e2, e3, e4 = (str(uuid.uuid4()) for _ in range(4))
s.execute("SELECT lab.fn_record_observation(%s, %s, now(), 'day 1', %s, p_note => 'one', "
          "p_tags => ARRAY[%s])", (e1, sf, '{"cq comment": "one"}', ns + ":a"))
correct = ("SELECT lab.fn_record_observation(%s, %s, now(), 'day 1', %s, p_note => 'one', "
           "p_supersedes => %s)")
first.execute(correct, (e2, sf, '{"cq comment": "two"}', e1))
second = Second("SELECT lab.fn_set_entry_tags(%s, ARRAY[%s, %s])", (e1, ns + ":a", ns + ":b"))
second.waits("a correction, then a change of the corrected entry's tags")
first.commit()
refused(second.finish(), "has been corrected", "a correction, then a change of the corrected entry's tags")
check(one("SELECT tags::text FROM lab.observation_active WHERE event_id = %s", (e2,))
      == "{%s:a}" % ns
      and one("SELECT array_agg(tag)::text FROM lab.tag_current WHERE entity_kind = 'event' "
              "AND entity_id = %s", (e1,)) == "{%s:a}" % ns,
      "a tag change of a corrected entry was written")

first.execute(correct, (e3, sf, '{"cq comment": "three"}', e2))
second = Second("SELECT lab.fn_set_entry_note(%s, 'changed')", (e2,))
second.waits("a correction, then a change of the corrected entry's note")
first.commit()
refused(second.finish(), "has been corrected", "a correction, then a change of the corrected entry's note")
check(one("SELECT note FROM lab.observation_active WHERE event_id = %s", (e3,)) == "one",
      "the note of a corrected entry was changed")

first.execute(correct, (e4, sf, '{"cq comment": "four"}', e3))
second = Second(correct, (str(uuid.uuid4()), sf, '{"cq comment": "five"}', e3))
second.waits("two corrections of one entry")
first.commit()
second.finish()
check(second.error is not None and second.error.sqlstate == "CLB03",
      "two corrections of one entry: the second is not CLB03: %r" % second.error)

# A withdrawal and a correction of one entry: whichever comes second is
# refused (superseding a retracted event at large restores it, below; an entry
# withdrawn is never brought back by a correction).
withdraw = "SELECT lab.fn_retract('event', %s, 'entered in error')"
e5, e6 = str(uuid.uuid4()), str(uuid.uuid4())
first.execute(correct, (e5, sf, '{"cq comment": "five"}', e4))
second = Second(withdraw, (e4,))
second.waits("a correction, then a withdrawal of the corrected entry")
first.commit()
refused(second.finish(), "has been superseded by " + e5,
        "a correction, then a withdrawal of the corrected entry")
check(one("SELECT count(*) FROM lab.retraction WHERE event_id = %s", (e4,)) == 0
      and one("SELECT string_agg(event_id::text, ',') FROM lab.observation_active "
              "WHERE subject_form_id = %s", (sf,)) == e5,
      "a withdrawal and a correction of one entry were both recorded")
first.execute(withdraw, (e5,))
second = Second(correct, (e6, sf, '{"cq comment": "six"}', e5))
second.waits("a withdrawal, then a correction of the withdrawn entry")
first.commit()
second.finish()
check(second.error is not None and second.error.sqlstate == "CLB10",
      "a withdrawal, then a correction: the correction is not CLB10: %r" % (second.error or second.result))
check(one("SELECT count(*) FROM lab.event WHERE event_id = %s", (e6,)) == 0
      and one("SELECT count(*) FROM lab.observation_active WHERE subject_form_id = %s", (sf,)) == 0,
      "a correction brought a withdrawn entry back")

# The same through the general correction function, whose correction meets the
# rule in the trigger every correction passes: in either order.
new_entry = "SELECT lab.fn_record_observation(%s, %s, now(), 'day 2', %s)"
e7 = str(uuid.uuid4())
s.execute(new_entry, (e7, sf, '{"cq comment": "seven"}'))
first.execute(withdraw, (e7,))
second = Second("SELECT lab.fn_supersede_event(%s)", (e7,))
second.waits("a withdrawal, then a general correction of the withdrawn entry")
first.commit()
second.finish()
check(second.error is not None and second.error.sqlstate == "CLB10"
      and second.error.diag.message_primary.startswith("entry %s has been withdrawn, so " % e7),
      "a withdrawal, then lab.fn_supersede_event: not CLB10: %r" % (second.error or second.result))
check(one("SELECT count(*) FROM lab.event WHERE supersedes = %s", (e7,)) == 0
      and one("SELECT count(*) FROM lab.observation_active WHERE subject_form_id = %s", (sf,)) == 0,
      "lab.fn_supersede_event brought a withdrawn entry back")
e8 = str(uuid.uuid4())
s.execute(new_entry, (e8, sf, '{"cq comment": "eight"}'))
first.execute("SELECT lab.fn_supersede_event(%s)", (e8,))
second = Second(withdraw, (e8,))
second.waits("a general correction, then a withdrawal of the corrected entry")
first.commit()
refused(second.finish(), "has been superseded by ",
        "a general correction, then a withdrawal of the corrected entry")
check(one("SELECT count(*) FROM lab.retraction WHERE event_id = %s", (e8,)) == 0,
      "an entry corrected by lab.fn_supersede_event was withdrawn too")


# ---------------------------------------------------------------------------
# A retraction and a correction of one row happen one after the other: a
# retraction that comes second is refused (the row is superseded); a
# correction that comes second is allowed and its row is active.
# ---------------------------------------------------------------------------
def weighing():
    eid = one("INSERT INTO lab.event (event_type, subject_id, occurred_at) "
              "VALUES ('husbandry', %s, now()) RETURNING event_id::text", (subject,))
    s.execute("INSERT INTO lab.husbandry_event (event_id, measure, weight_g) "
              "VALUES (%s, 'weight', 61)", (eid,))
    return eid


correct_event = ("WITH e AS (INSERT INTO lab.event (event_id, event_type, subject_id, "
                 "occurred_at, supersedes) VALUES (%s, 'husbandry', %s, now(), %s) "
                 "RETURNING event_id) "
                 "INSERT INTO lab.husbandry_event (event_id, measure, weight_g) "
                 "SELECT event_id, 'weight', 62 FROM e")
retract = "SELECT lab.fn_retract(%s, %s, 'entered in error')"

old, new = weighing(), str(uuid.uuid4())
first.execute(correct_event, (new, subject, old))
second = Second(retract, ("event", old))
second.waits("a correction, then a retraction of the corrected event")
first.commit()
refused(second.finish(), "has been superseded by " + new,
        "a correction, then a retraction of the corrected event")
check(one("SELECT count(*) FROM lab.retraction WHERE event_id = %s", (old,)) == 0
      and one("SELECT count(*) FROM lab.event_active WHERE event_id = %s", (new,)) == 1,
      "a retraction of an event was recorded while a correction of it was being written")

old, new = weighing(), str(uuid.uuid4())
first.execute(retract, ("event", old))
second = Second(correct_event, (new, subject, old))
second.waits("a retraction, then a correction of the retracted event")
first.commit()
check(second.finish().error is None,
      "a correction of a retracted event was refused: %s" % second.error)
check(one("SELECT count(*) FROM lab.retraction WHERE event_id = %s", (old,)) == 1
      and one("SELECT count(*) FROM lab.event_active WHERE event_id = %s", (new,)) == 1,
      "the correction of a retracted event is not the active row")

file_event = weighing()
old = one("INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, "
          "checksum) VALUES (%s, %s, %s, %s) RETURNING artifact_id::text",
          (file_event, root, subject + "/r.csv", "cd" * 32))
new = str(uuid.uuid4())
correct_artifact = ("INSERT INTO lab.artifact (artifact_id, produced_by_event_id, storage_root_id, "
                    "relative_path, checksum, role, supersedes) SELECT %s, produced_by_event_id, "
                    "storage_root_id, relative_path, checksum, 'derived', artifact_id "
                    "FROM lab.artifact WHERE artifact_id = %s")
first.execute(correct_artifact, (new, old))
second = Second(retract, ("artifact", old))
second.waits("a correction, then a retraction of the corrected artifact")
first.commit()
refused(second.finish(), "has been superseded by " + new,
        "a correction, then a retraction of the corrected artifact")
check(one("SELECT count(*) FROM lab.retraction WHERE artifact_id = %s", (old,)) == 0
      and one("SELECT count(*) FROM lab.artifact_active WHERE artifact_id = %s", (new,)) == 1,
      "a retraction of an artifact was recorded while a correction of it was being written")

old, new = new, str(uuid.uuid4())
first.execute(retract, ("artifact", old))
second = Second(correct_artifact, (new, old))
second.waits("a retraction, then a correction of the retracted artifact")
first.commit()
check(second.finish().error is None,
      "a correction of a retracted artifact was refused: %s" % second.error)
check(one("SELECT count(*) FROM lab.artifact_active WHERE artifact_id = %s", (new,)) == 1,
      "the correction of a retracted artifact is not the active row")


# ---------------------------------------------------------------------------
# A subject's protocol assignments and withdrawals: one writer at a time per
# subject, so each is decided on what the one before it committed, and the
# subject's protocol now is the assignment the policy accepted last.
# ---------------------------------------------------------------------------
pa, pb = "CQ-PA-" + tag, "CQ-PB-" + tag
s.execute("INSERT INTO lab.protocol (code) VALUES (%s), (%s)", (pa, pb))
assign = "SELECT lab.fn_assign_protocol(%s, %s)"
first.execute(assign, (subject, pa))
second = Second(assign, (subject, pa))
second.waits("two assignments of one subject to one protocol")
first.commit()
refused(second.finish(), "is already on protocol " + pa,
        "two assignments of one subject to one protocol")
check(one("SELECT count(*) FROM lab.protocol_assignment WHERE subject_id = %s", (subject,)) == 1,
      "a subject was put on one protocol twice by two writers")

first.execute(assign, (subject, pb))
second = Second(assign, (subject, pa))
second.waits("assignments of one subject to two protocols")
first.commit()
second.finish()
check(second.error is None, "protocol order: the second assignment was refused: %s" % second.error)
check(one("SELECT protocol_code FROM lab.protocol_assignment_current WHERE subject_id = %s",
          (subject,)) == pa,
      "protocol order: the assignment accepted last is not the subject's protocol now")

latest = one("SELECT assignment_id FROM lab.protocol_assignment_current WHERE subject_id = %s",
             (subject,))
first.execute("SELECT lab.fn_withdraw_protocol_assignment(%s, 'entered in error')", (latest,))
second = Second(assign, (subject, pb))
second.waits("a withdrawal, then an assignment of the same subject")
first.commit()
refused(second.finish(), "is already on protocol " + pb,
        "a withdrawal, then an assignment of the same subject")
check(one("SELECT protocol_code FROM lab.protocol_assignment_current WHERE subject_id = %s",
          (subject,)) == pb,
      "after the withdrawal the subject is not back on the protocol before it")


# ---------------------------------------------------------------------------
# Two projects created at once: the second badge is chosen after the first is
# committed, so it is its first attempt's design that no other project has,
# counting the first's.
# ---------------------------------------------------------------------------
create = "INSERT INTO lab.project (name) VALUES (%s) RETURNING project_id::text"
p1 = first.execute(create, ("cq badge 1 " + tag,)).fetchone()[0]
second = Second(create, ("cq badge 2 " + tag,))
second.waits("two projects created at once")
first.commit()
second.finish()
check(second.error is None, "badges: the second project was refused: %s" % second.error)
p2 = second.result[0]
check(one("""
    SELECT (SELECT design_no FROM lab.project_badge WHERE project_id = %s::uuid)
         = (SELECT lab.fn_project_badge_attempt(%s::uuid, k)
              FROM generate_series(0, 100) AS k
             WHERE NOT EXISTS (SELECT 1 FROM lab.project_badge b
                               WHERE b.project_id <> %s::uuid
                                 AND b.design_no = lab.fn_project_badge_attempt(%s::uuid, k))
             ORDER BY k LIMIT 1)
       AND EXISTS (SELECT 1 FROM lab.project_badge WHERE project_id = %s::uuid)""",
          (p2, p2, p2, p2, p1)),
      "badges: the second project's design is not its first attempt no other project has")

# ---------------------------------------------------------------------------
# lab.fn_record_event: one record sent by two senders at once is one event and
# one "existing"; two records naming the same new files, in opposite order,
# neither deadlock nor collide on the file.
# ---------------------------------------------------------------------------
root = one("INSERT INTO lab.storage_root (name) VALUES (%s) RETURNING root_id", ("cq root " + tag,))
rec = ("SELECT lab.fn_record_event(%s::jsonb, %s)::text")


def record(event_id, files):
    return json.dumps({
        "event_id": event_id, "event_type": "analysis", "subject_id": subject,
        "occurred_at": "2026-11-14T09:30:00-05:00",
        "outputs": [{"storage_root_id": root, "relative_path": "cq/%s/%s" % (tag, name),
                     "checksum": name * 64} for name in files]})


ev = str(uuid.uuid4())
digest = "c" * 64
first.execute(rec, (record(ev, "ab"), digest))
second = Second(rec, (record(ev, "ab"), digest))
second.waits("one record sent by two senders at once")
first.commit()
second.finish()
check(second.error is None, "record_event: the second sender was refused: %s" % second.error)
check(json.loads(second.result[0])["outcome"] == "existing",
      "record_event: the second sender of one record is not told existing: %r" % (second.result,))
check(one("SELECT count(*) FROM lab.event WHERE event_id = %s", (ev,)) == 1
      and one("SELECT count(*) FROM lab.artifact WHERE produced_by_event_id = %s", (ev,)) == 2,
      "record_event: one record sent twice at once did not leave one event with its two files")

ev1, ev2 = str(uuid.uuid4()), str(uuid.uuid4())
first.execute(rec, (record(ev1, "de"), "d" * 64))
second = Second(rec, (record(ev2, "ed"), "e" * 64))
second.waits("two records naming the same new files in opposite order")
first.commit()
second.finish()
check(second.error is None,
      "record_event: two records of the same files at once failed: %s" % second.error)
out = json.loads(second.result[0])
check(out["outcome"] == "inserted" and all(o["unchanged"] for o in out["outputs"]),
      "record_event: the second record did not reuse the files the first registered: %r" % (out,))
check(one("SELECT count(*) FROM lab.artifact WHERE relative_path IN (%s, %s)",
          ("cq/%s/d" % tag, "cq/%s/e" % tag)) == 2,
      "record_event: a file was registered twice")


# One piece of work recorded by two senders at once, each under an id of its
# own (work_key): the second waits for the first, writes nothing and is told
# the first one's event. The two name the files in opposite order.
def work_record(event_id, files, key):
    made = json.loads(record(event_id, files))
    made["work_key"] = key
    return json.dumps(made)


work = "cq-work:%s" % tag
ev1, ev2 = str(uuid.uuid4()), str(uuid.uuid4())
first.execute(rec, (work_record(ev1, "cf", work), "1" * 64))
second = Second(rec, (work_record(ev2, "fc", work), "2" * 64))
second.waits("one work recorded by two senders at once")
first.commit()
second.finish()
check(second.error is None,
      "record_event: the second record of one work was refused: %s" % second.error)
out = json.loads(second.result[0])
check(out["outcome"] == "same_work" and out["event_id"] == ev1
      and all(o["unchanged"] and o["artifact_id"] for o in out["outputs"]),
      "record_event: the second record of one work is not told same_work and the first one's "
      "event: %r" % (out,))
check(one("SELECT count(*) FROM lab.event WHERE attributes->>'work_key' = %s", (work,)) == 1
      and one("SELECT count(*) FROM lab.event WHERE event_id = %s", (ev2,)) == 0
      and one("SELECT count(*) FROM lab.artifact WHERE produced_by_event_id = %s", (ev1,)) == 2
      and one("SELECT count(*) FROM lab.artifact WHERE relative_path IN (%s, %s)",
              ("cq/%s/c" % tag, "cq/%s/f" % tag)) == 2,
      "record_event: one work recorded twice at once did not leave one event with its two files")
# The first sender rolls back: the second is then the work's record.
ev1, ev2 = str(uuid.uuid4()), str(uuid.uuid4())
first.execute(rec, (work_record(ev1, "12", work + ":2"), "3" * 64))
second = Second(rec, (work_record(ev2, "12", work + ":2"), "4" * 64))
second.waits("one work recorded by two senders at once, the first rolling back")
first.rollback()
second.finish()
check(second.error is None and json.loads(second.result[0])["outcome"] == "inserted"
      and one("SELECT event_id::text FROM lab.event WHERE attributes->>'work_key' = %s",
              (work + ":2",)) == ev2,
      "record_event: after the first sender of a work rolled back, the second did not record it: "
      "%r %r" % (second.result, second.error))


# ---------------------------------------------------------------------------
# Copies: two writers cannot each record half of a cycle (a copy of b while
# b is recorded a copy of a), nor two sources for one file.
# ---------------------------------------------------------------------------
copies = [one("INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, "
              "checksum) VALUES (%s, %s, %s, %s) RETURNING artifact_id::text",
              (event, root, "%s/copy/%s.csv" % (subject, name), "cd" * 32))
          for name in ("a", "b", "c")]
copy = "INSERT INTO lab.artifact_copy (artifact_id, source_artifact_id) VALUES (%s, %s)"
first.execute(copy, (copies[0], copies[1]))
second = Second(copy, (copies[1], copies[0]))
second.waits("copy cycle")
first.commit()
second.finish()
refused(second, "through its sources, a copy of the file of", "copy cycle")
first.execute(copy, (copies[2], copies[0]))
second = Second(copy, (copies[2], copies[1]))
second.waits("copy with two sources")
first.commit()
second.finish()
refused(second, "already recorded as a copy of", "copy with two sources")
check(one("SELECT count(*) FROM lab.artifact_copy WHERE artifact_id = ANY(%s::uuid[])",
          (copies,)) == 2,
      "copies: other than the two records the first writer made were kept")

# ---------------------------------------------------------------------------
# A value and a correction of the row it is written to happen one after the
# other: a value that comes second is refused (nothing reads the replaced
# row); a correction that comes second carries the value onto its row.
# ---------------------------------------------------------------------------
var = "cq corrected " + tag
s.execute("SELECT lab.fn_define_variable(%s, 'number', 'um', p_applies_to => ARRAY['event'])", (var,))
set_value = "SELECT lab.fn_set_variable('event', %s, %s, 7)"

old, new = weighing(), str(uuid.uuid4())
first.execute(correct_event, (new, subject, old))
second = Second(set_value, (old, var))
second.waits("a correction, then a value on the corrected event")
first.commit()
refused(second.finish(), "was corrected by " + new,
        "a correction, then a value on the corrected event")
check(one("SELECT count(*) FROM lab.variable_value WHERE variable = %s AND event_id = %s",
          (var, old)) == 0,
      "a value was written to an event while a correction of it was being written")

old, new = weighing(), str(uuid.uuid4())
first.execute(set_value, (old, var))
second = Second(correct_event, (new, subject, old))
second.waits("a value, then a correction of the event")
first.commit()
check(second.finish().error is None,
      "a correction of an event that got a value meanwhile was refused: %s" % second.error)
check(one("SELECT value FROM lab.variable_current WHERE entity_kind = 'event' "
          "AND entity_id = %s AND variable = %s", (new, var)) == "7",
      "a value written while the correction waited was not carried onto the correction")

# ---------------------------------------------------------------------------
# An input edge or a tag and a correction of the row it is written to happen
# one after the other: one that comes second is refused, one that comes first
# is there for the correction to copy, and never do the two wait for each
# other in a circle. The correction is made as the clients make one: the
# successor, then the edges, then the tags, each its own statement.
# ---------------------------------------------------------------------------
def copy_edges(new, old):
    return ("INSERT INTO lab.event_input (event_id, artifact_id, role) SELECT '%s', artifact_id, "
            "role FROM lab.event_input WHERE event_id = '%s'" % (new, old))


def copy_tags(kind, new, old):
    return ("INSERT INTO lab.tag_assignment (entity_kind, %s_id, tag, op) SELECT '%s', '%s', tag, "
            "'add' FROM lab.tag_current WHERE entity_kind = '%s' AND entity_id = '%s'"
            % (kind, kind, new, kind, old))


def whole_correction(new, old):
    """The correction of a weighing with its edges and tags, for Second."""
    return ("DO $$ BEGIN INSERT INTO lab.event (event_id, event_type, subject_id, occurred_at, "
            "supersedes) VALUES ('%s', 'husbandry', '%s', now(), '%s'); "
            "INSERT INTO lab.husbandry_event (event_id, measure, weight_g) VALUES ('%s', 'weight', "
            "62); %s; %s; END $$" % (new, subject, old, new, copy_edges(new, old),
                                     copy_tags("event", new, old)))


def tags_of(kind, eid):
    return one("SELECT array_agg(tag ORDER BY tag)::text FROM lab.tag_current "
               "WHERE entity_kind = %s AND entity_id = %s", (kind, eid))


def edges_of(eid):
    return one("SELECT count(*) FROM lab.event_input WHERE event_id = %s", (eid,))


ns = "cl" + tag
s.execute("INSERT INTO lab.tag_namespace (namespace, mutability, cardinality, applies_to) "
          "VALUES (%s, 'mutable', 'multi', ARRAY['event', 'artifact'])", (ns,))
s.execute("SELECT lab.fn_register_tag(%s)", (ns + ":a",))
edge = "INSERT INTO lab.event_input (event_id, artifact_id) VALUES (%s, %s)"

old, new = weighing(), str(uuid.uuid4())
s.execute(edge, (old, copies[0]))
first.execute(correct_event, (new, subject, old))
second = Second(edge, (old, copies[1]))
second.waits("a correction, then an input edge on the corrected event")
# The late edge holds nothing the correction still needs (the provenance
# lock): with the two taken the other way round this is a deadlock.
first.execute(copy_edges(new, old))
first.commit()
refused(second.finish(), "event %s was corrected by %s: an input cannot be added" % (old, new),
        "a correction, then an input edge on the corrected event")
check(second.error.sqlstate == "23514", "a late edge is refused as %s" % second.error.sqlstate)
check(edges_of(old) == 1 and edges_of(new) == 1,
      "an input edge was written to an event while a correction of it was being written")

old, new = weighing(), str(uuid.uuid4())
first.execute(edge, (old, copies[1]))
second = Second(whole_correction(new, old))
second.waits("an input edge, then a correction of the event")
first.commit()
check(second.finish().error is None,
      "a correction of an event that got an edge meanwhile was refused: %s" % second.error)
check(edges_of(new) == 1, "an edge written while the correction waited is not on the correction")

old, new = weighing(), str(uuid.uuid4())
s.execute("SELECT lab.fn_tag('event', %s, %s)", (old, ns + ":a"))
first.execute(correct_event, (new, subject, old))
second = Second("SELECT lab.fn_tag('event', %s, %s)", (old, ns + ":new"))
second.waits("a correction, then a tag on the corrected event")
# Nor has the late tag registered the new value yet, which the correction
# would wait for if it used the same one.
first.execute(copy_tags("event", new, old))
first.execute("SELECT lab.fn_tag('event', %s, %s)", (new, ns + ":new"))
first.commit()
refused(second.finish(), "event %s was corrected by %s: tag %s:new cannot be changed"
        % (old, new, ns), "a correction, then a tag on the corrected event")
check(second.error.sqlstate == "23514", "a late tag is refused as %s" % second.error.sqlstate)
check(tags_of("event", old) == "{%s:a}" % ns and tags_of("event", new) == "{%s:a,%s:new}" % (ns, ns),
      "a tag was written to an event while a correction of it was being written")

old, new = weighing(), str(uuid.uuid4())
first.execute("SELECT lab.fn_tag('event', %s, %s)", (old, ns + ":a"))
second = Second(whole_correction(new, old))
second.waits("a tag, then a correction of the event")
first.commit()
check(second.finish().error is None,
      "a correction of an event that got a tag meanwhile was refused: %s" % second.error)
check(tags_of("event", new) == "{%s:a}" % ns,
      "a tag written while the correction waited is not on the correction")

old = one("INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, "
          "checksum) VALUES (%s, %s, %s, %s) RETURNING artifact_id::text",
          (event, root, subject + "/tagged.csv", "ef" * 32))
new = str(uuid.uuid4())
s.execute("SELECT lab.fn_tag('artifact', %s, %s)", (old, ns + ":a"))
first.execute(correct_artifact, (new, old))
second = Second("SELECT lab.fn_tag('artifact', %s, %s, 'remove')", (old, ns + ":a"))
second.waits("a correction, then the removal of a tag of the corrected artifact")
first.execute(copy_tags("artifact", new, old))
first.commit()
refused(second.finish(), "artifact %s was corrected by %s: tag %s:a cannot be changed"
        % (old, new, ns), "a correction, then the removal of a tag of the corrected artifact")
check(tags_of("artifact", old) == "{%s:a}" % ns and tags_of("artifact", new) == "{%s:a}" % ns,
      "a tag of an artifact was removed while a correction of it was being written")

# ---------------------------------------------------------------------------
# Two replacements at once in a mutable single-valued namespace: the second
# waits before it reads the value to replace, and replaces the first's.
# ---------------------------------------------------------------------------
ns = "cr" + tag
s.execute("INSERT INTO lab.tag_namespace (namespace, mutability, cardinality, applies_to) "
          "VALUES (%s, 'mutable', 'single', ARRAY['project'])", (ns,))
s.execute("SELECT lab.fn_register_tag(%s), lab.fn_register_tag(%s), lab.fn_register_tag(%s)",
          (ns + ":a", ns + ":b", ns + ":c"))
s.execute("SELECT lab.fn_tag('project', %s, %s)", (project, ns + ":a"))
first.execute("SELECT lab.fn_tag('project', %s, %s)", (project, ns + ":b"))
second = Second("SELECT lab.fn_tag('project', %s, %s)", (project, ns + ":c"))
second.waits("two replacements of one single-valued tag")
first.commit()
check(second.finish().error is None,
      "the second replacement of a single-valued tag was refused: %s" % second.error)
check(one("SELECT array_agg(tag ORDER BY tag)::text FROM lab.tag_current "
          "WHERE entity_kind = 'project' AND entity_id = %s AND namespace = %s", (project, ns))
      == "{%s:c}" % ns,
      "two replacements at once did not leave the second writer's tag as the one value")

# ---------------------------------------------------------------------------
# lab.fn_supersede_event against each write another client may make to the
# corrected event or its files meanwhile. Whichever comes second waits for the
# first. A write that comes first is carried to the correction; one that comes
# second is refused, or (a record that consumes a file) stands beside it.
# ---------------------------------------------------------------------------
ns = "cs" + tag
s.execute("INSERT INTO lab.tag_namespace (namespace, mutability, cardinality, applies_to) "
          "VALUES (%s, 'mutable', 'multi', ARRAY['event', 'artifact'])", (ns,))
correct = "SELECT lab.fn_supersede_event(%s::uuid, '{\"notes\": \"corrected\"}')::text"
add_file = ("INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, "
            "checksum) VALUES (%s, %s, %s, %s) RETURNING artifact_id::text")
n_files = iter(range(10 ** 6))


def new_file(event_id):
    """The parameters of ADD_FILE for a file no other row describes."""
    name = "%s-%d" % (tag, next(n_files))
    return (event_id, root, "cs/%s.dat" % name, hashlib.sha256(name.encode()).hexdigest())


def produced(event_id):
    """The place of each active file of an event."""
    return {r[0] for r in s.execute("SELECT relative_path FROM lab.artifact_active "
                                    "WHERE produced_by_event_id = %s", (event_id,))}


def analysis_record(consumed, output):
    """A record that consumes an artifact and names, as its output, a file (new_file)."""
    return (json.dumps({
        "event_id": str(uuid.uuid4()), "event_type": "analysis", "subject_id": subject,
        "occurred_at": "2026-11-14T09:30:00-05:00", "inputs": [{"artifact_id": consumed}],
        "outputs": [{"storage_root_id": output[1], "relative_path": output[2],
                     "checksum": output[3]}]}), uuid.uuid4().hex)


def move_to(artifact_id, place):
    return (json.dumps({"artifact_id": artifact_id, "storage_root_id": root, "relative_path": place,
                        "occurred_at": "2026-11-14T09:30:00-05:00"}),)


for what, statement in (("a late edge", edge), ("a tag", "SELECT lab.fn_tag('event', %s, %s)"),
                        ("a tag of a file", "SELECT lab.fn_tag('artifact', %s, %s)"),
                        ("a new file", add_file), ("a record that consumes a file", rec),
                        ("a move of a file", "SELECT lab.fn_record_artifact_move(%s::jsonb)")):
    for correction_first in (True, False):
        event = weighing()
        own = [new_file(event), new_file(event)]
        ids = [one(add_file, f) for f in own]
        late = new_file(event)
        params = {"a late edge": (event, copies[0]), "a tag": (event, ns + ":t"),
                  "a tag of a file": (ids[1], ns + ":t"), "a new file": late,
                  "a record that consumes a file": analysis_record(ids[0], own[1]),
                  "a move of a file": move_to(ids[0], late[2])}[what]
        name = "%s %s a correction" % (what, "after" if correction_first else "before")
        order = [(correct, (event,)), (statement, params)]
        if not correction_first:
            order.reverse()
        held = first.execute(*order[0]).fetchone() if order[0][0] != edge else first.execute(*order[0])
        second = Second(*order[1])
        second.waits(name)
        first.commit()
        second.finish()
        answer = json.loads((held if correction_first else second.result or ["null"])[0])
        check(answer is not None, "%s: the correction was refused: %s" % (name, second.error))
        new = answer["event_id"]
        if what == "a record that consumes a file":
            check(second.error is None, "%s: refused: %s" % (name, second.error))
        elif correction_first:
            refused(second, "no active artifact with id " + ids[0] if what == "a move of a file"
                    else "was corrected by ", name)
        carried = {
            "a late edge": "SELECT EXISTS (SELECT 1 FROM lab.event_input WHERE event_id = %(new)s)",
            "a tag": "SELECT EXISTS (SELECT 1 FROM lab.tag_current WHERE event_id = %(new)s)",
            "a tag of a file": "SELECT EXISTS (SELECT 1 FROM lab.tag_current c JOIN lab.artifact a "
                               "USING (artifact_id) WHERE a.produced_by_event_id = %(new)s)",
        }.get(what)
        if carried is not None:
            check(one(carried, {"new": new}) is not correction_first,
                  "%s: it is%s on the correction" % (name, "" if correction_first else " not"))
        more = {late[2]} if what in ("a new file", "a move of a file") and not correction_first else set()
        check(produced(new) == {f[2] for f in own} | more and produced(event) == set(),
              "%s: the files of the correction are %r, those left on the corrected event %r"
              % (name, produced(new), produced(event)))

# Many writers at once on a few events: none waits for another in a circle,
# and nothing that was accepted is left on a version that was replaced.
events = [weighing() for _ in range(3)]
for e in events:
    for _ in range(4):
        s.execute(add_file, new_file(e))
deadlocks, unexpected, done = [], [], Counter()
stop_at = time.monotonic() + 6.0


def writer(seed):
    rng = random.Random(seed)
    conn = connect(autocommit=True)

    def files(event_id):
        return [r[0] for r in conn.execute("SELECT artifact_id::text FROM lab.artifact_active "
                                           "WHERE produced_by_event_id = %s", (event_id,))]
    while time.monotonic() < stop_at:
        event_id = conn.execute("SELECT lab.fn_event_current(%s)::text",
                                (rng.choice(events),)).fetchone()[0]
        mine = rng.sample(own_files, 2) if (own_files := files(event_id))[1:] else None
        if mine is None:
            continue
        what, sql, params = rng.choice([
            ("correct", correct, (event_id,)), ("correct", correct, (event_id,)),
            ("correct a file", "SELECT lab.fn_supersede_artifact(%s::uuid, '{\"format\": \"x\"}')",
             (mine[0],)),
            ("tag", "SELECT lab.fn_tag('event', %s, %s)", (event_id, ns + ":r%d" % rng.randrange(10 ** 6))),
            ("tag a file", "SELECT lab.fn_tag('artifact', %s, %s)",
             (mine[0], ns + ":r%d" % rng.randrange(10 ** 6))),
            ("edge", edge, (event_id, rng.choice(copies))), ("file", add_file, new_file(event_id)),
            ("record", rec, analysis_record(mine[0], new_file(event_id))),
            ("move", "SELECT lab.fn_record_artifact_move(%s::jsonb)",
             move_to(mine[0], new_file(event_id)[2])),
            ("retract", retract, ("artifact", mine[1]))])
        try:
            conn.execute(sql, params)
            done[what] += 1
        except psycopg.errors.DeadlockDetected as exc:
            deadlocks.append((what, str(exc)))
        except psycopg.Error as exc:
            if exc.sqlstate not in ("23505", "23514", "P0001", "CLB06"):
                unexpected.append((what, exc.sqlstate, str(exc)))
    conn.close()


writers = [threading.Thread(target=writer, args=(k,), daemon=True) for k in range(6)]
for w in writers:
    w.start()
for w in writers:
    w.join(WAIT_S * 6)
    check(not w.is_alive(), "a writer never finished")
check(not deadlocks, "writers of one event waited for each other in a circle: %r" % deadlocks[:2])
check(not unexpected, "a writer failed: %r" % unexpected[:2])
check(all(done[w] for w in ("correct", "correct a file", "tag", "tag a file", "edge", "file", "record",
                            "move")), "a kind of write never succeeded: %r" % done)
left = s.execute("SELECT check_name, detail FROM lab.fn_check_integrity() WHERE check_name IN "
                 "('artifact_producer_superseded', 'tag_not_carried_forward', "
                 "'input_not_carried_forward', 'duplicate_active_path', 'tag_cardinality_violation') "
                 "AND (detail LIKE %s OR subject IN (SELECT v::text FROM unnest(%s::uuid[]) e, "
                 "LATERAL lab.fn_event_versions(e) v))", ("%cs/" + tag + "%", events)).fetchall()
check(not left, "something accepted was left on a replaced version: %r" % left[:3])
for e in events:
    lost = s.execute(
        "SELECT 1 FROM lab.fn_event_versions(%s) v JOIN lab.event_input i ON i.event_id = v "
        "WHERE NOT EXISTS (SELECT 1 FROM lab.event_input n WHERE n.artifact_id = i.artifact_id "
        "AND n.event_id = lab.fn_event_current(%s)) UNION ALL "
        "SELECT 1 FROM lab.fn_event_versions(%s) v JOIN lab.tag_current c ON c.event_id = v "
        "WHERE NOT EXISTS (SELECT 1 FROM lab.tag_current n WHERE n.tag = c.tag "
        "AND n.event_id = lab.fn_event_current(%s))", (e, e, e, e)).fetchall()
    check(not lost, "an edge or a tag of an earlier version is not on the version in force")

# ---------------------------------------------------------------------------
# Where the colony is entered (lab.colony_entry): a change of the switch and a
# member's colony write happen one after the other, in either order. The
# member is a throw-away login, since the owner is never refused.
# ---------------------------------------------------------------------------
member = "cq_member_" + tag
s.execute("CREATE ROLE %s LOGIN" % member)


def drop_member():
    c = connect(autocommit=True)
    c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE pid <> pg_backend_pid() "
              "AND datname = current_database()")
    c.execute("DROP OWNED BY %s" % member)
    c.execute("DROP ROLE %s" % member)
    c.close()


atexit.register(drop_member)
s.execute("GRANT USAGE ON SCHEMA lab TO " + member)
s.execute("GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA lab TO " + member)
s.execute("GRANT USAGE ON ALL SEQUENCES IN SCHEMA lab TO " + member)
FLIP = "UPDATE lab.colony_entry SET entered_in = %s"
ADD_LITTER = "INSERT INTO lab.litter (litter_id) VALUES (%s)"


def as_member(conn):
    conn.execute("SET SESSION AUTHORIZATION " + member)
    conn.commit()
    return conn


def second_member(sql, params=()):
    w = Second(sql, params)
    as_member(w.conn)
    return w


owner, colony = connect(), as_member(connect())
owner.execute(FLIP, ("master_log",))
second = second_member(ADD_LITTER, ("cq-1 " + tag,))
second.waits("a change to 'master_log', then a member's litter")
owner.commit()
second.finish()
check(second.error is not None and second.error.sqlstate == "CLB11"
      and str(second.error).startswith("colony records are entered in the master log until "
                                       "cut-over: litter cq-1 "),
      "a change to 'master_log', then a member's litter: %r" % second.error)
owner.execute(FLIP, ("database",))
second = second_member(ADD_LITTER, ("cq-2 " + tag,))
second.waits("a change to 'database', then a member's litter")
owner.commit()
check(second.finish().error is None, "a litter after the change to 'database': %r" % second.error)
colony.execute(ADD_LITTER, ("cq-3 " + tag,))
second = Second(FLIP, ("master_log",))
second.waits("a member's litter, then a change to 'master_log'")
check(one("SELECT entered_in FROM lab.colony_entry") == "database",
      "the switch changed while a colony write was not committed")
colony.commit()
check(second.finish().error is None, "the change after a member's litter: %r" % second.error)
check(one("SELECT string_agg(litter_id, ',' ORDER BY litter_id) FROM lab.litter WHERE litter_id LIKE %s",
          ("cq-_ " + tag,)) == "cq-2 %s,cq-3 %s" % (tag, tag),
      "the litters are not the two the switch let through")

# Two members' writes are not held up by each other, and a circle through a
# change that is only waiting is none: the first writer holds the switch's
# lock, the change waits for it, the second writer holds an event's lock and
# queues behind the change, and the first asks for the event.
s.execute(FLIP, ("database",))
animals = ["CQC%d-%s" % (k, tag) for k in range(4)]
for a in animals:
    s.execute("INSERT INTO lab.subject (subject_id, project_id) VALUES (%s, %s)", (a, project))
s.execute("INSERT INTO lab.protocol (code) VALUES (%s), (%s)", ("cq-a " + tag, "cq-b " + tag))


def endpoint(subject_id):
    return one("WITH e AS (INSERT INTO lab.event (event_type, subject_id, occurred_at) "
               "VALUES ('endpoint', %s, now()) RETURNING event_id) SELECT event_id::text FROM e",
               (subject_id,))


ends = [endpoint(a) for a in animals]
for e in ends:
    s.execute("INSERT INTO lab.endpoint_event (event_id) VALUES (%s)", (e,))
CORRECT = "SELECT lab.fn_supersede_event(lab.fn_event_current(%s), '{\"notes\": \"x\"}', '{}')::text"
colony.execute(ADD_LITTER, ("cq-4 " + tag,))
flip = Second(FLIP, ("master_log",))
flip.waits("the change of a circle")
second = second_member(CORRECT, (ends[0],))
second.waits("the second writer of a circle")
first_error = None
try:
    colony.execute(CORRECT, (ends[0],))
    colony.commit()
except psycopg.Error as exc:            # the event was corrected meanwhile, by the second
    first_error = exc
    colony.rollback()
second.finish()
check([e.sqlstate for e in (first_error, second.error) if e is not None] in (["23505"], ["CLB11"]),
      "a circle through a waiting change: the first writer got %r, the second %r"
      % (first_error, second.error))
check(flip.finish().error is None, "the change of a circle: %r" % flip.error)
check(one("SELECT count(*) FROM lab.fn_event_versions(%s)", (ends[0],)) == 2,
      "the event of a circle was not corrected once")

# Many members at once while the switch goes back and forth: no circle, and
# whatever was accepted was accepted while the database had the colony.
deadlocks, unexpected, done = [], [], Counter()
stop_at = time.monotonic() + 6.0


def colony_writer(seed):
    rng = random.Random(seed)
    conn = as_member(connect())
    while time.monotonic() < stop_at:
        k = rng.randrange(len(animals))
        a = animals[k]
        what, sql, params = rng.choice([
            ("litter", ADD_LITTER, ("cq-s %d %s" % (rng.randrange(10 ** 9), tag),)),
            ("subject", "UPDATE lab.subject SET notes = %s WHERE subject_id = %s",
             (str(rng.random()), a)),
            ("correct", CORRECT, (ends[k],)),
            ("assign", "SELECT lab.fn_assign_protocol(%s, %s)", (a, rng.choice(("cq-a ", "cq-b ")) + tag)),
            ("withdraw", "SELECT lab.fn_withdraw_protocol_assignment(assignment_id, 'x') "
                         "FROM lab.protocol_assignment_current WHERE subject_id = %s", (a,)),
            ("marking", "SELECT lab.fn_set_variable('subject', %s, 'marking', p_text => %s)",
             (a, str(rng.random())))])
        try:
            wrote = conn.execute(sql, params).rowcount > 0   # a withdrawal may find none
            state = conn.execute("SELECT entered_in FROM lab.colony_entry").fetchone()[0]
            conn.commit()
            done[what] += wrote
            if wrote and state != "database":
                unexpected.append((what, "accepted while the switch says " + state))
        except psycopg.errors.DeadlockDetected as exc:
            conn.rollback()
            deadlocks.append((what, str(exc)))
        except psycopg.Error as exc:
            conn.rollback()
            if exc.sqlstate == "CLB11":
                done["refused"] += 1
            elif exc.sqlstate not in ("23505", "P0001"):
                unexpected.append((what, exc.sqlstate, str(exc)))
    conn.close()


writers = [threading.Thread(target=colony_writer, args=(k,), daemon=True) for k in range(5)]
for w in writers:
    w.start()
flips = 0
while time.monotonic() < stop_at:
    owner.execute(FLIP, (("database", "master_log")[flips % 2],))
    owner.commit()
    flips += 1
    time.sleep(0.03)
for w in writers:
    w.join(WAIT_S * 6)
    check(not w.is_alive(), "a colony writer never finished")
check(not deadlocks, "colony writers and the switch waited in a circle: %r" % deadlocks[:2])
check(not unexpected, "a colony writer failed: %r" % unexpected[:2])
check(flips > 10 and all(done[w] for w in ("litter", "subject", "correct", "assign", "withdraw",
                                           "marking", "refused")),
      "a kind of colony write never succeeded, or none was refused: %d changes, %r" % (flips, done))
s.execute(FLIP, ("database",))
owner.close()
colony.close()

# ---------------------------------------------------------------------------
# A locked project (lab.project_lock): a lock waits for the writes to the
# project that are not committed, a write that comes while a lock is being set
# waits for it and is refused, and a subject that moves takes its writes along.
# ---------------------------------------------------------------------------
LOCK, UNLOCK = "SELECT lab.fn_lock_project(%s)", "SELECT lab.fn_unlock_project(%s)"
shut, open_ = [one("INSERT INTO lab.project (name) VALUES (%s) RETURNING project_id::text", (n + tag,))
               for n in ("lock ", "stays open ")]
pl_animal = "PLA-" + tag
s.execute("INSERT INTO lab.subject (subject_id, project_id) VALUES (%s, %s)", (pl_animal, shut))
WEIGH = ("WITH e AS (INSERT INTO lab.event (event_type, subject_id, occurred_at) "
         "VALUES ('endpoint', %s, now()) RETURNING event_id) SELECT event_id::text FROM e")
MOVE = "UPDATE lab.subject SET project_id = %s WHERE subject_id = %s"


def is_locked(project_id):
    return one("SELECT EXISTS (SELECT 1 FROM lab.project_locked WHERE project_id = %s)", (project_id,))


def locked_out(second, what):
    check(second.error is not None and second.error.sqlstate == "CLB13"
          and str(second.error).startswith("the project is locked, nothing in it can be changed: lock "),
          "%s: %r" % (what, second.error))


first.execute(WEIGH, (pl_animal,))
s.execute(WEIGH, (pl_animal,))                  # two writers do not hold each other up
second = Second(LOCK, (shut,))
second.waits("a write to a project, then its lock")
check(not is_locked(shut), "a project was locked while a write to it was not committed")
first.commit()
check(second.finish().error is None and is_locked(shut), "the lock after a write: %r" % second.error)

first.execute(UNLOCK, (shut,))
second = Second(WEIGH, (pl_animal,))
second.waits("an unlock, then a write")
first.commit()
check(second.finish().error is None, "a write that waited for the unlock: %r" % second.error)

first.execute(LOCK, (shut,))
second = Second(WEIGH, (pl_animal,))
second.waits("a lock, then a write")
first.commit()
locked_out(second.finish(), "a write that waited for the lock")
second = Second(LOCK, (shut,))
second.start()
refused(second.finish(), "is locked already", "a second lock")
s.execute(UNLOCK, (shut,))

first.execute(LOCK, (shut,))                    # two at once: one lock, not two
second = Second(LOCK, (shut,))
second.waits("two locks at once")
first.commit()
refused(second.finish(), "is locked already", "two locks at once")
s.execute(UNLOCK, (shut,))

# A write that waited while its subject moved is judged by the project the
# subject is in now, whose lock came first.
s.execute(MOVE, (open_, pl_animal))
first.execute(MOVE, (shut, pl_animal))
second = Second(WEIGH, (pl_animal,))
second.waits("a subject moves, then a write about it")
first.execute(LOCK, (shut,))
first.commit()
locked_out(second.finish(), "a write about a subject that moved into a locked project")
s.execute(UNLOCK, (shut,))
# ... and a move waits for the writes about the subject.
first.execute(WEIGH, (pl_animal,))
second = Second(MOVE, (open_, pl_animal))
second.waits("a write about a subject, then its move")
first.commit()
check(second.finish().error is None, "a move after a write: %r" % second.error)

# Many writers while the lock comes and goes: no circle, and no row was written
# between a lock and its unlock (both times are taken under the lock).
s.execute(MOVE, (shut, pl_animal))
pl_events = [one(WEIGH, (pl_animal,)) for _ in range(3)]
for e in pl_events:
    s.execute("INSERT INTO lab.endpoint_event (event_id) VALUES (%s)", (e,))
deadlocks, unexpected, done = [], [], Counter()
stop_at = time.monotonic() + 4.0


def project_writer(seed):
    rng = random.Random(seed)
    conn = connect()
    while time.monotonic() < stop_at:
        what, sql, params = rng.choice([
            ("event", WEIGH, (pl_animal,)),
            ("subject", "UPDATE lab.subject SET notes = %s WHERE subject_id = %s",
             (str(rng.random()), pl_animal)),
            ("project", "UPDATE lab.project SET description = %s WHERE project_id = %s",
             (str(rng.random()), shut)),
            ("correct", CORRECT, (rng.choice(pl_events),)),
            ("value", "SELECT lab.fn_set_variable('subject', %s, 'marking', p_text => %s)",
             (pl_animal, str(rng.random())))])
        try:
            conn.execute(sql, params)
            if one("SELECT EXISTS (SELECT 1 FROM lab.project_locked WHERE project_id = %s)", (shut,)):
                unexpected.append((what, "written while the project is locked"))
            conn.commit()
            done[what] += 1
        except psycopg.errors.DeadlockDetected as exc:
            conn.rollback()
            deadlocks.append((what, str(exc)))
        except psycopg.Error as exc:
            conn.rollback()
            if exc.sqlstate == "CLB13":
                done["refused"] += 1
            elif exc.sqlstate != "23505":
                unexpected.append((what, exc.sqlstate, str(exc)))
    conn.close()


writers = [threading.Thread(target=project_writer, args=(k,), daemon=True) for k in range(4)]
for w in writers:
    w.start()
flips = 0
while time.monotonic() < stop_at:
    first.execute((LOCK, UNLOCK)[flips % 2], (shut,))
    first.commit()
    flips += 1
    time.sleep(0.03)
for w in writers:
    w.join(WAIT_S * 6)
    check(not w.is_alive(), "a writer to a locked project never finished")
check(not deadlocks, "writers and a project's lock waited in a circle: %r" % deadlocks[:2])
check(not unexpected, "a writer to a project failed: %r" % unexpected[:2])
check(flips > 10 and all(done[w] for w in ("event", "subject", "project", "correct", "value", "refused")),
      "a kind of write never succeeded, or none was refused: %d changes, %r" % (flips, done))
check(one("SELECT bool_and(op = CASE n %% 2 WHEN 1 THEN 'lock' ELSE 'unlock' END) FROM (SELECT op, "
          "row_number() OVER (ORDER BY lock_id) AS n FROM lab.project_lock WHERE project_id = %s) x",
          (shut,)),
      "a lock and an unlock do not alternate")
if is_locked(shut):
    s.execute(UNLOCK, (shut,))

# ---------------------------------------------------------------------------
# A rule decided under a lock cannot be decided on a snapshot taken before
# the lock: a write in a REPEATABLE READ or SERIALIZABLE transaction is
# refused, never let through unchecked. (Before this was refused, the second
# writer below put a second value into an immutable single-valued namespace.)
# ---------------------------------------------------------------------------
for level in (psycopg.IsolationLevel.REPEATABLE_READ, psycopg.IsolationLevel.SERIALIZABLE):
    ns = "ci" + level.name[:2].lower() + tag
    s.execute("INSERT INTO lab.tag_namespace (namespace, mutability, cardinality, applies_to) "
              "VALUES (%s, 'immutable', 'single', ARRAY['project'])", (ns,))
    s.execute("SELECT lab.fn_register_tag(%s), lab.fn_register_tag(%s)", (ns + ":a", ns + ":b"))
    late = connect()
    late.isolation_level = level
    late.execute("SELECT 1")                    # the snapshot is taken here
    s.execute("SELECT lab.fn_tag('project', %s, %s)", (project, ns + ":a"))
    for what, sql, params in (
            ("a tag", "SELECT lab.fn_tag('project', %s, %s)", (project, ns + ":b")),
            ("a value", "SELECT lab.fn_set_variable('project', %s, %s, 9)",
             (project, "cq order " + tag)),
            ("an input edge", edge, (weighing(), copies[0])),
            ("a retraction", retract, ("event", weighing())),
            ("a colony record", ADD_LITTER, ("cq-r " + tag,)),
            ("a lock", LOCK, (project,)),
            ("a change of a project", "UPDATE lab.project SET description = 'x' WHERE project_id = %s",
             (project,)),
            ("a correction", correct, (weighing(),))):
        try:
            late.execute(sql, params)
        except psycopg.Error as exc:
            check(exc.sqlstate == "0A000" and "cannot be checked in a" in str(exc),
                  "%s in a %s transaction was refused for another reason: %s"
                  % (what, level.name, exc))
            late.rollback()
            late.execute("SELECT 1")
        else:
            fail("%s was written in a %s transaction" % (what, level.name))
    late.close()
    check(one("SELECT array_agg(tag ORDER BY tag)::text FROM lab.tag_current "
              "WHERE entity_kind = 'project' AND entity_id = %s AND namespace = %s",
              (project, ns)) == "{%s:a}" % ns,
          "an immutable single-valued namespace got a second value in a %s transaction"
          % level.name)

# ---------------------------------------------------------------------------
# A form changed while it is in use: two publishers, a move against an entry
# being recorded, and a retirement of a variable against a publication and
# against a move.
# ---------------------------------------------------------------------------
fform, fvar, fvar2 = "cq changing " + tag, "cq fv a " + tag, "cq fv b " + tag


def fields(*names):
    return ('{"format": 1, "sections": [{"fields": [%s]}]}'
            % ", ".join('{"widget": "text", "variable": "%s"}' % n for n in names))


publish = "SELECT version_number FROM lab.fn_publish_form(%s, %s, p_expect_version => %s)"
s.execute(publish, (fform, fields(fvar), 0))
subject = "CQFV-" + tag
s.execute("INSERT INTO lab.subject (subject_id, project_id) VALUES (%s, %s)", (subject, project))
sf = one("SELECT lab.fn_add_subject_form(%s, %s)::text", (subject, fform))
first.execute(publish, (fform, fields(fvar, "cq fv ann " + tag), 1))
second = Second(publish, (fform, fields(fvar, "cq fv ben " + tag), 1))
second.waits("two publishers of one template")
first.commit()
refused(second.finish(), "has version 2 by now", "two publishers of one template")
check(second.error.sqlstate == "CLB12"
      and one("SELECT count(*) FROM lab.form_version WHERE form_name = %s", (fform,)) == 2
      and one("SELECT count(*) FROM lab.variable WHERE name = %s", ("cq fv ben " + tag,)) == 0,
      "the second publisher undid the first")

version_of = "SELECT form_version FROM lab.observation_event WHERE event_id = %s"
move = "UPDATE lab.subject_form SET form_version = %s WHERE subject_form_id = %s"
entry = str(uuid.uuid4())
first.execute(new_entry, (entry, sf, '{"%s": "x"}' % fvar))
second = Second(move, (2, sf))
second.waits("an entry, then a move of its form")
first.commit()
check(second.finish().error is None and one(version_of, (entry,)) == 1,
      "an entry recorded before a move is not on the version it was checked on: %r" % second.error)
entry = str(uuid.uuid4())
first.execute(move, (1, sf))
second = Second(new_entry, (entry, sf, '{"%s": "x"}' % ("cq fv ann " + tag)))
second.waits("a move, then an entry on the form")
first.commit()
refused(second.finish(), "is not a field of form %s version 1" % fform,
        "an entry judged on the version before the move")

retire = "UPDATE lab.variable SET retired_at = now() WHERE name = %s"
s.execute("SELECT lab.fn_define_variable(%s, 'text', p_applies_to => ARRAY['event'])", (fvar2,))
first.execute(retire, (fvar2,))
second = Second(publish, (fform, fields(fvar, fvar2), 2))
second.waits("a retirement, then a publication that binds the variable")
first.commit()
refused(second.finish(), "variable %s is retired" % fvar2,
        "a retirement, then a publication that binds the variable")
s.execute("UPDATE lab.variable SET retired_at = NULL WHERE name = %s", (fvar2,))
# published first: nobody is on that version yet, so the retirement passes, and
# then no subject form comes onto it
first.execute(publish, (fform, fields(fvar, fvar2), 2))
second = Second(retire, (fvar2,))
second.waits("a publication that binds the variable, then its retirement")
first.commit()
check(second.finish().error is None, "the retirement failed: %r" % second.error)
second = Second(move, (3, sf))
second.start()
refused(second.finish(), "stores a field under a retired variable (%s)" % fvar2,
        "a move onto a version with a retired variable")
s.execute("UPDATE lab.variable SET retired_at = NULL WHERE name = %s", (fvar2,))
first.execute(move, (3, sf))
second = Second(retire, (fvar2,))
second.waits("a move onto a version, then the retirement of its variable")
first.commit()
refused(second.finish(), "1 subject form uses it (version 3)",
        "a move onto a version, then the retirement of its variable")
s.execute(move, (1, sf))
first.execute(retire, (fvar2,))
second = Second(move, (3, sf))
second.waits("a retirement, then a move onto a version with the variable")
first.commit()
refused(second.finish(), "stores a field under a retired variable",
        "a retirement, then a move onto a version with the variable")

first.close()

print("check_schema_concurrency: OK")

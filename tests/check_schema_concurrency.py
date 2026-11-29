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
import sys
import threading
import time
import uuid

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
first.close()

print("check_schema_concurrency: OK")

#!/usr/bin/env python3
"""Check that web/live/lab_data.sql emits the JSON the dashboard reads.

Two passes, both exiting non-zero on the first problem:

1. Through the live server's own data path (server.fetch_payload: lab_data.sql
   plus the integrity summary of lab_integrity.sql, spliced in as
   ``integrity``, the System status panel's ``status``, lab_status.sql and
   the task status files, and ``links``), against whatever rows the database
   holds: every collection is present, and every row of every collection
   has exactly the keys the page uses, with timestamps in the form it parses.
2. Through ``psql``, against a known fixture inserted and rolled back in the
   same transaction as the export, so the result does not depend on what the
   database happens to contain (an empty table makes pass 1 vacuous). The
   fixture has a corrected event, a corrected artifact with a verification,
   a provenance edge, a tag, variables set, updated and unset (numbers whose
   exact text matters among them), detail rows with numbers and jsonb whose
   exact text matters, a retraction, a form whose template marks a body-weight
   field and a NAS directory whose search failed, and the values that come
   back are compared, as text, with the ones that went in (every project's
   badge with lab.project_badge's svg as stored); the integrity
   summary is compared with lab.fn_check_integrity() run in the same
   transaction. The status pass reads a status folder written here, with a
   good, a failed, a malformed and a foreign file and the other tasks absent.
   Nothing is left behind. It needs ``psql`` on PATH and a role that may
   insert; ``--no-fixture`` skips it.

Before them, without a database, the server's own summary caches are checked
(check_summary_caches: an expired reading of the status files or of the
database status is never served, an integrity summary only up to its stated
age while its refresh runs, and what a failure leaves) and how psql's output
is cut into rows (check_psql_lines; with ``psql`` also a payload holding
U+2028, U+2029 and U+0085 through server._fetch_via_psql).

    PGDATABASE=lab_test python tests/check_lab_data.py
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "web", "live"))
sys.path.append(os.path.join(HERE, "..", "tools"))
import server  # noqa: E402

# The keys of one row of each collection. This is the contract between
# lab_data.sql and web/lab-dashboard.html: a key renamed or dropped in the SQL
# does not make the page fail, it makes it show something else (no
# `supersedes` and every corrected row counts as current; no `size_bytes` and
# every total is zero), so the comparison is exact in both directions.
ROW_KEYS = {
    "people": {"person_id", "full_name", "email", "role", "is_active"},
    "probes": {"probe_id", "manufacturer", "model", "n_channels", "description"},
    "pipelines": {"pipeline_id", "name", "description", "repo_url"},
    "storageRoots": {"root_id", "name", "description"},
    "species": {"code", "common_name"},
    "projects": {"project_id", "name", "description", "started_on", "is_active",
                 "created_by"},
    "projectMembers": {"project_id", "person_id", "role"},
    "projectBadges": {"project_id", "design_no", "svg"},
    "projectLocks": {"project_id", "note", "locked_at", "locked_by", "locked_login"},
    "projectArtifacts": {"project_artifact_id", "project_id", "title", "kind",
                         "content_type", "uri", "storage_root_id", "relative_path",
                         "description", "created_at", "created_by"},
    "subjects": {"subject_id", "project_id", "species_code", "sex", "strain",
                 "genotype", "source", "date_of_birth", "notes", "created_at",
                 "created_by"},
    "sessions": {"session_id", "subject_id", "label", "storage_root_id",
                 "relative_path", "started_at", "ended_at", "rig", "notes",
                 "created_by"},
    "events": {"event_id", "event_type", "subject_id", "session_id", "occurred_at",
               "recorded_at", "recorded_by", "recorded_login", "supersedes", "notes",
               "detail"},
    "artifacts": {"artifact_id", "produced_by_event_id", "storage_root_id",
                  "relative_path", "checksum", "checksum_algo", "size_bytes", "role",
                  "format", "subject_id", "session_id", "supersedes", "created_at",
                  "created_by", "created_login", "verification"},
    "eventInputs": {"event_id", "artifact_id", "role"},
    "eventTypeMeta": {"code", "label"},
    "tagNamespaces": {"namespace", "description", "mutability", "cardinality",
                      "open_vocabulary", "applies_to", "created_at", "created_by"},
    "tags": {"tag", "namespace", "value", "description", "retired_at", "created_at",
             "created_by"},
    "tagAssignments": {"assignment_id", "entity_kind", "entity_id", "tag", "op", "note",
                       "applied_at", "applied_by", "applied_login"},
    "variables": {"name", "label", "description", "units", "value_type", "applies_to",
                  "retired_at", "created_at", "created_by"},
    "variableValues": {"value_id", "entity_kind", "entity_id", "variable", "op", "value",
                       "value_type", "note", "set_at", "set_by", "set_login"},
    "retractions": {"retraction_id", "entity_kind", "entity_id", "reason", "retracted_at",
                    "retracted_by", "retracted_login"},
    "dispositions": {"disposition_id", "artifact_id", "disposition", "successor_artifact_id",
                     "occurred_at", "recorded_at", "recorded_by", "recorded_login", "note"},
    "subjectForms": {"subject_form_id", "subject_id", "project_id", "form_name", "form_label",
                     "form_version", "notes", "retired_at", "created_at", "created_by"},
    "bodyWeightFields": {"form_name", "form_version", "variable"},
    "breederPairs": {"pair_code", "dam_subject_id", "sire_subject_id", "arrived_on",
                     "retired_on", "notes", "created_at", "created_by"},
    "litters": {"litter_id", "pair_code", "litter_number", "born_on", "n_pups",
                "scheduled_wean_on", "claimed_by", "notes", "created_at", "created_by"},
    "protocols": {"code", "title", "description", "approved_on", "expires_on", "is_expired",
                  "created_at", "created_by"},
    "protocolLimits": {"protocol_code", "species_code", "approved_n", "note", "created_at",
                       "created_by"},
    "protocolAssignments": {"assignment_id", "subject_id", "protocol_code", "assigned_on",
                            "note", "attributes", "assigned_at", "assigned_by",
                            "assigned_login", "is_current", "is_withdrawn", "withdrawal_id",
                            "withdrawal_reason", "withdrawn_at", "withdrawn_by",
                            "withdrawn_login"},
    "protocolUsage": {"protocol_code", "species_code", "approved_n", "n_ever_assigned",
                      "n_current_alive", "n_remaining", "limit_note"},
}
ARRAYS = tuple(ROW_KEYS) + ("roleMeta",)
VERIFICATION_KEYS = {"status", "verified_at", "verified_artifact_id"}
INTEGRITY_KEYS = {"computed_at", "example_limit", "checks"}
CHECK_KEYS = {"severity", "check_name", "count", "examples"}
# The System status panel (server.py status_json, lab_status.sql, read_task_status)
DB_STATUS_KEYS = {"computed_at", "cluster", "archive", "scan_directories"}
ARCHIVE_KEYS = {"mode", "timeout", "archived_count", "last_archived_wal", "last_archived_time",
                "failed_count", "last_failed_wal", "last_failed_time", "stats_reset"}
SCAN_KEYS = {"scan_directory_id", "storage_root", "relative_path", "layout", "rig", "mode",
             "scan_interval_min", "last_run_id", "last_run_command", "last_run_started_at",
             "last_run_outcome", "last_run_finished_at", "last_run_message",
             "last_ok_finished_at", "due_at", "is_due", "is_overdue", "is_running",
             "n_pending", "n_held"}
SCAN_TIMES = ("last_run_started_at", "last_run_finished_at", "last_ok_finished_at", "due_at")
TASKS_KEYS = {"configured", "read_at", "problem", "expected", "files", "details"}
TASK_FILE_KEYS = {"task", "file", "expected", "problem", "status", "modified_at"}
TASK_DETAIL_KEYS = {"task", "file", "problem", "detail"}
LINK_KEYS = {"kind", "label", "href", "description"}
TS_STATUS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}\+00:00$")
ENTITY_KINDS = ("event", "artifact", "subject", "session", "project")

# collection -> {timestamp key: may it be null}
TIMESTAMPS = {
    "projectArtifacts": {"created_at": False},
    "subjects": {"created_at": False},
    "sessions": {"started_at": True, "ended_at": True},
    "events": {"occurred_at": False, "recorded_at": False},
    "artifacts": {"created_at": False},
    "tagNamespaces": {"created_at": False},
    "tags": {"retired_at": True, "created_at": False},
    "tagAssignments": {"applied_at": False},
    "variables": {"retired_at": True, "created_at": False},
    "variableValues": {"set_at": False},
    "retractions": {"retracted_at": False},
    "dispositions": {"occurred_at": False, "recorded_at": False},
    "subjectForms": {"retired_at": True, "created_at": False},
    "breederPairs": {"created_at": False},
    "litters": {"created_at": False},
    "protocols": {"created_at": False},
    "protocolLimits": {"created_at": False},
    "protocolAssignments": {"assigned_at": False, "withdrawn_at": True},
}
# The colony's dates: 'YYYY-MM-DD' text, the date as stored, or null.
DAY = re.compile(r"^\d{4,}-\d{2}-\d{2}$")
DATES = {
    "breederPairs": ("arrived_on", "retired_on"),
    "litters": ("born_on", "scheduled_wean_on"),
    "protocols": ("approved_on", "expires_on"),
    "protocolAssignments": ("assigned_on",),
}
# UTC ISO-8601 with a literal Z, the one form the page compares as text.
TS = re.compile(r"^\d{4,}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{6})?Z$")
# These two order rows in the page, so they must keep their microseconds.
TS_MICRO = re.compile(r"^\d{4,}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$")
MICROSECOND_KEYS = {("events", "occurred_at"), ("tagAssignments", "applied_at")}
# The jsonb columns of the detail tables: each arrives as its JSON text.
DETAIL_JSON_KEYS = {"hardware_config", "parameters", "environment"}


def fail(msg):
    sys.exit("check_lab_data: " + msg)


def check_shape(data, source):
    """The checks that hold for any database contents."""
    def bad(msg):
        fail("[%s] %s" % (source, msg))

    expected = set(ARRAYS) | {"NOW", "integrity", "status", "links", "colonyEntry",
                               "help_url"}
    if set(data) != expected:
        bad("keys differ: missing %s, extra %s"
            % (sorted(expected - set(data)), sorted(set(data) - expected)))
    for key in ARRAYS:
        if not isinstance(data[key], list):
            bad("%s is not an array" % key)
    if isinstance(data["NOW"], bool) or not isinstance(data["NOW"], (int, float)):
        bad("NOW is not a number")
    if not all(isinstance(r, str) for r in data["roleMeta"]):
        bad("roleMeta is not an array of strings")

    for name, keys in ROW_KEYS.items():
        for i, row in enumerate(data[name]):
            if not isinstance(row, dict):
                bad("%s[%d] is not an object" % (name, i))
            if set(row) != keys:
                bad("%s[%d] keys differ: missing %s, extra %s"
                    % (name, i, sorted(keys - set(row)), sorted(set(row) - keys)))
            for ts_key, nullable in TIMESTAMPS.get(name, {}).items():
                value = row[ts_key]
                if value is None and nullable:
                    continue
                pattern = TS_MICRO if (name, ts_key) in MICROSECOND_KEYS else TS
                if not isinstance(value, str) or not pattern.match(value):
                    bad("%s[%d].%s is %r, not a UTC ISO-8601 '...Z' timestamp%s"
                        % (name, i, ts_key, value,
                           " with microseconds" if pattern is TS_MICRO else ""))

    for e in data["events"]:
        if not isinstance(e["detail"], dict):
            bad("event %s has no detail object" % e["event_id"])
        # Every number of a detail row arrives as the text the database
        # stores, and every jsonb column as its JSON text: the browser would
        # read a JSON number as a double (70.10 as 70.1).
        for k, v in e["detail"].items():
            if isinstance(v, (int, float, dict, list)) and not isinstance(v, bool):
                bad("event %s detail.%s is %r, a JSON %s, not the stored text"
                    % (e["event_id"], k, v, type(v).__name__))
            if k in DETAIL_JSON_KEYS and v is not None:
                if not isinstance(v, str) or not isinstance(json.loads(v), dict):
                    bad("event %s detail.%s is %r, not the JSON text of an object"
                        % (e["event_id"], k, v))
        if e["supersedes"] is not None and not isinstance(e["supersedes"], str):
            bad("event %s supersedes is not an id" % e["event_id"])
    for a in data["artifacts"]:
        size = a["size_bytes"]
        if size is not None and (isinstance(size, bool) or not isinstance(size, int)):
            bad("artifact %s size_bytes is %r, not an integer" % (a["artifact_id"], size))
        if a["supersedes"] is not None and not isinstance(a["supersedes"], str):
            bad("artifact %s supersedes is not an id" % a["artifact_id"])
        v = a["verification"]
        if not isinstance(v, dict) or set(v) != VERIFICATION_KEYS:
            bad("artifact %s verification is %r" % (a["artifact_id"], v))
        if v["status"] not in ("ok", "missing", "mismatch", "unverified"):
            bad("artifact %s verification status is %r" % (a["artifact_id"], v["status"]))
        if (v["status"] == "unverified") != (v["verified_at"] is None):
            bad("artifact %s: status %r with verified_at %r"
                % (a["artifact_id"], v["status"], v["verified_at"]))
        if v["verified_at"] is not None and not TS.match(str(v["verified_at"])):
            bad("artifact %s verified_at is not UTC ISO-8601" % a["artifact_id"])
    for n in data["tagNamespaces"]:
        if not isinstance(n["applies_to"], list):
            bad("tag namespace %s applies_to is not an array" % n["namespace"])
    for r in data["tagAssignments"]:
        if isinstance(r["assignment_id"], bool) or not isinstance(r["assignment_id"], int):
            bad("tag assignment %r has no integer assignment_id" % r["assignment_id"])
        if not isinstance(r["entity_id"], str) or r["op"] not in ("add", "remove"):
            bad("tag assignment %s has no entity_id or a bad op" % r["assignment_id"])
        if not isinstance(r["tag"], str) or ":" not in r["tag"]:
            bad("tag assignment %s tag is %r" % (r["assignment_id"], r["tag"]))

    for v in data["variables"]:
        if v["value_type"] not in ("number", "text"):
            bad("variable %r value_type is %r" % (v["name"], v["value_type"]))
        if not isinstance(v["applies_to"], list):
            bad("variable %r applies_to is not an array" % v["name"])
    names = {v["name"] for v in data["variables"]}
    last_id = 0
    for r in data["variableValues"]:
        vid = r["value_id"]
        if isinstance(vid, bool) or not isinstance(vid, int) or vid <= last_id:
            bad("variable value %r: value_id is not an integer in ascending order" % vid)
        last_id = vid
        if r["entity_kind"] not in ENTITY_KINDS or not isinstance(r["entity_id"], str):
            bad("variable value %s has a bad entity" % vid)
        if r["variable"] not in names:
            bad("variable value %s names an unknown variable %r" % (vid, r["variable"]))
        if r["op"] == "set":
            # the value travels as the text the database stored, never a JSON number
            if not isinstance(r["value"], str) or r["value"] == "":
                bad("variable value %s: a 'set' row's value is %r, not text" % (vid, r["value"]))
        elif r["op"] == "unset":
            if r["value"] is not None:
                bad("variable value %s: an 'unset' row carries %r" % (vid, r["value"]))
        else:
            bad("variable value %s op is %r" % (vid, r["op"]))
        if r["value_type"] not in ("number", "text"):
            bad("variable value %s value_type is %r" % (vid, r["value_type"]))
    for r in data["retractions"]:
        if r["entity_kind"] not in ("event", "artifact") or not isinstance(r["entity_id"], str):
            bad("retraction %r has a bad entity" % r["retraction_id"])
        if not isinstance(r["reason"], str) or not r["reason"].strip():
            bad("retraction %r has no reason" % r["retraction_id"])
    artifact_ids = {a["artifact_id"] for a in data["artifacts"]}
    for r in data["dispositions"]:
        did = r["disposition_id"]
        if r["disposition"] not in ("replaced", "moved", "deleted", "restored"):
            bad("disposition %r is %r" % (did, r["disposition"]))
        if r["artifact_id"] not in artifact_ids:
            bad("disposition %r names an artifact not in the export" % did)
        succ = r["successor_artifact_id"]
        if succ is not None and succ not in artifact_ids:
            bad("disposition %r names a successor not in the export" % did)
        if (r["disposition"] == "moved") != (succ is not None) and r["disposition"] != "replaced":
            bad("disposition %r: a move names its successor, a deletion or restore none" % did)

    # every form entry names a subject form that is in the export, of the same
    # template and subject: the pages read an entry's project from it
    forms = {r["subject_form_id"]: r for r in data["subjectForms"]}
    project_ids = {p["project_id"] for p in data["projects"]}

    # a badge belongs to one project in the export; its picture is SVG text
    badge_projects = [b["project_id"] for b in data["projectBadges"]]
    if len(set(badge_projects)) != len(badge_projects):
        bad("a project has more than one badge")
    seen_designs = set()
    for b in data["projectBadges"]:
        if b["project_id"] not in project_ids:
            bad("badge of %r names a project not in the export" % b["project_id"])
        n = b["design_no"]
        if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= 276479:
            bad("badge of %s has design_no %r" % (b["project_id"], n))
        if n in seen_designs:
            bad("badge of %s has design_no %r, another project's" % (b["project_id"], n))
        seen_designs.add(n)
        if not isinstance(b["svg"], str) or not b["svg"].startswith("<svg ") \
                or not b["svg"].endswith("</svg>"):
            bad("badge of %s is not SVG text" % b["project_id"])
    # a locked project is listed once, and only while it is locked
    locked = [r["project_id"] for r in data["projectLocks"]]
    if len(set(locked)) != len(locked) or not set(locked) <= project_ids:
        bad("projectLocks names a project twice, or one not in the export")
    subject_ids = {s["subject_id"] for s in data["subjects"]}
    for r in data["subjectForms"]:
        v = r["form_version"]
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            bad("subject form %s form_version is %r" % (r["subject_form_id"], v))
        if r["project_id"] not in project_ids or r["subject_id"] not in subject_ids:
            bad("subject form %s names a project or subject not in the export"
                % r["subject_form_id"])
        if not isinstance(r["form_label"], str) or not r["form_label"].strip():
            bad("subject form %s has no form_label" % r["subject_form_id"])
    for e in data["events"]:
        if e["event_type"] != "observation":
            continue
        sf = forms.get(e["detail"].get("subject_form_id"))
        if sf is None or sf["form_name"] != e["detail"].get("form_name") \
                or sf["subject_id"] != e["subject_id"]:
            bad("form entry %s names subject form %r, which is not in subjectForms "
                "with its template and subject" % (e["event_id"], e["detail"].get("subject_form_id")))

    integ = data["integrity"]
    if not isinstance(integ, dict):
        bad("integrity is %r, not an object" % (integ,))
    if "error" in integ:
        bad("integrity summary unavailable: %s" % integ["error"])
    if set(integ) != INTEGRITY_KEYS:
        bad("integrity keys differ: %s" % sorted(integ))
    if not TS.match(str(integ["computed_at"])):
        bad("integrity.computed_at is %r" % integ["computed_at"])
    limit = integ["example_limit"]
    checks = integ["checks"]
    if not isinstance(checks, list):
        bad("integrity.checks is not an array")
    order = [(0 if c.get("severity") == "error" else 1, c.get("check_name")) for c in checks]
    if order != sorted(order):
        bad("integrity checks are not errors first, then by name")
    for c in checks:
        if set(c) != CHECK_KEYS:
            bad("integrity check keys differ: %s" % sorted(c))
        if c["severity"] not in ("error", "warning"):
            bad("check %s severity is %r" % (c["check_name"], c["severity"]))
        if isinstance(c["count"], bool) or not isinstance(c["count"], int) or c["count"] < 1:
            bad("check %s count is %r" % (c["check_name"], c["count"]))
        ex = c["examples"]
        if not isinstance(ex, list) or len(ex) != min(c["count"], limit):
            bad("check %s: %d examples for %d rows (limit %r)"
                % (c["check_name"], len(ex) if isinstance(ex, list) else -1, c["count"], limit))
        if any(not isinstance(x, dict) or set(x) != {"subject", "detail"} for x in ex):
            bad("check %s examples are not {subject, detail} objects" % c["check_name"])

    # body-weight fields: each names a defined variable, at most one per version
    seen = set()
    for r in data["bodyWeightFields"]:
        v = r["form_version"]
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            bad("body-weight field of %r has form_version %r" % (r["form_name"], v))
        if not isinstance(r["form_name"], str) or r["variable"] not in names:
            bad("body-weight field %r names no defined variable" % (r,))
        if (r["form_name"], v) in seen:
            bad("form %r version %r has more than one body-weight field" % (r["form_name"], v))
        seen.add((r["form_name"], v))

    # the colony: dates as text, whole numbers as numbers, the states as booleans
    for name, keys in DATES.items():
        for row in data[name]:
            for k in keys:
                if row[k] is not None and not (isinstance(row[k], str) and DAY.match(row[k])):
                    bad("%s %r: %s is %r, not a 'YYYY-MM-DD' date" % (name, row, k, row[k]))
    whole = (("litters", "litter_number"), ("litters", "n_pups"),
             ("protocolLimits", "approved_n"), ("protocolUsage", "approved_n"),
             ("protocolUsage", "n_ever_assigned"), ("protocolUsage", "n_current_alive"),
             ("protocolUsage", "n_remaining"), ("protocolAssignments", "assignment_id"))
    for name, k in whole:
        for row in data[name]:
            v = row[k]
            if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
                bad("%s: %s is %r, not a whole number" % (name, k, v))
    for row in data["protocols"]:
        if row["is_expired"] is not None and not isinstance(row["is_expired"], bool):
            bad("protocol %s is_expired is %r" % (row["code"], row["is_expired"]))
        if (row["is_expired"] is None) != (row["expires_on"] is None):
            bad("protocol %s: is_expired %r with expires_on %r"
                % (row["code"], row["is_expired"], row["expires_on"]))
    ids = [r["assignment_id"] for r in data["protocolAssignments"]]
    if ids != sorted(ids) or len(set(ids)) != len(ids):
        bad("protocolAssignments are not in assignment_id order")
    current = [r["subject_id"] for r in data["protocolAssignments"] if r["is_current"]]
    if len(set(current)) != len(current):
        bad("a subject has more than one current protocol assignment")
    for r in data["protocolAssignments"]:
        if r["is_withdrawn"] and (r["is_current"] or not r["withdrawal_reason"]):
            bad("assignment %s is withdrawn but current, or has no reason" % r["assignment_id"])
        if not isinstance(r["attributes"], str) or not isinstance(json.loads(r["attributes"]), dict):
            bad("assignment %s attributes is %r, not the JSON text of an object"
                % (r["assignment_id"], r["attributes"]))

    if data["colonyEntry"] not in ("database", "master_log"):
        bad("colonyEntry is %r" % (data["colonyEntry"],))

    check_status(data["status"], bad)
    if data["help_url"] != server.DEFAULT_HELP_URL:
        bad("help_url is %r, not the default" % data["help_url"])
    # --help-url: an https address, a relative path or nothing
    for url in ("", "https://help.example/wiki", "help", "/docs/wiki", "../wiki"):
        if server.help_url_problem(url) is not None:
            bad("--help-url %r was refused" % url)
    for url in ("http://help.example/wiki", "javascript:alert(1)", "file:///C:/wiki", "//help.example/wiki",
                "https://", "https:wiki", "https:///wiki", "https://help.example/w?x=1",
                "https://help.example/w#a", " help", "a b", 'https://help.example/"'):
        if server.help_url_problem(url) is None:
            bad("--help-url %r was accepted" % url)
    links = data["links"]
    if not isinstance(links, list):
        bad("links is not an array")
    for x in links:
        if not isinstance(x, dict) or set(x) != LINK_KEYS:
            bad("link %r has other keys than %s" % (x, sorted(LINK_KEYS)))
        if server.link_problem(x["href"]) or not str(x["label"]).strip():
            bad("link %r is not one the page can show" % (x,))


def check_status(status, bad):
    """The status object: its database part from lab_status.sql and its
    tasks part from read_task_status."""
    if not isinstance(status, dict) or set(status) != {"database", "tasks"}:
        bad("status is %r, not {database, tasks}" % (status,))
    db = status["database"]
    if not isinstance(db, dict):
        bad("status.database is not an object")
    if "error" in db:
        bad("database status unavailable: %s" % db["error"])
    if set(db) != DB_STATUS_KEYS:
        bad("status.database keys differ: %s" % sorted(db))
    if not TS.match(str(db["computed_at"])):
        bad("status.database.computed_at is %r" % db["computed_at"])
    c = db["cluster"]
    if not isinstance(c, dict) or set(c) != {"server_version", "data_checksums"} \
            or c["data_checksums"] not in ("on", "off") or not isinstance(c["server_version"], str):
        bad("status.database.cluster is %r" % (c,))
    a = db["archive"]
    if not isinstance(a, dict) or set(a) != ARCHIVE_KEYS:
        bad("status.database.archive is %r" % (a,))
    if a["mode"] not in ("off", "on", "always") or not isinstance(a["timeout"], str):
        bad("archive mode / timeout is %r / %r" % (a["mode"], a["timeout"]))
    for k in ("archived_count", "failed_count"):
        if isinstance(a[k], bool) or not isinstance(a[k], int) or a[k] < 0:
            bad("archive %s is %r" % (k, a[k]))
    for k in ("last_archived_time", "last_failed_time", "stats_reset"):
        if a[k] is not None and not TS.match(a[k]):
            bad("archive %s is %r" % (k, a[k]))
    if not isinstance(db["scan_directories"], list):
        bad("status.database.scan_directories is not an array")
    for r in db["scan_directories"]:
        if not isinstance(r, dict) or set(r) != SCAN_KEYS:
            bad("scan directory keys differ: missing %s, extra %s"
                % (sorted(SCAN_KEYS - set(r)), sorted(set(r) - SCAN_KEYS)))
        for k in SCAN_TIMES:
            if r[k] is not None and not TS.match(r[k]):
                bad("scan directory %s %s is %r" % (r["scan_directory_id"], k, r[k]))
        for k in ("is_due", "is_overdue", "is_running"):
            if not isinstance(r[k], bool):
                bad("scan directory %s %s is %r" % (r["scan_directory_id"], k, r[k]))
        if r["mode"] not in ("off", "report", "register"):
            bad("scan directory %s mode is %r" % (r["scan_directory_id"], r["mode"]))
        if r["last_run_outcome"] not in (None, "ok", "partial", "failed", "unreachable"):
            bad("scan directory %s outcome is %r" % (r["scan_directory_id"], r["last_run_outcome"]))

    t = status["tasks"]
    if not isinstance(t, dict) or set(t) != TASKS_KEYS:
        bad("status.tasks is %r" % (t,))
    if t["expected"] != list(server.STATUS_TASKS):
        bad("status.tasks.expected is %r" % (t["expected"],))
    if not t["configured"]:
        if t["files"] or t["details"] or t["read_at"] is not None:
            bad("an unconfigured status folder lists files or a read time")
        return
    if not TS_STATUS.match(str(t["read_at"])):
        bad("status.tasks.read_at is %r" % (t["read_at"],))
    files = t["files"]
    if [f["task"] for f in files[:len(t["expected"])]] != t["expected"]:
        bad("the expected tasks are not listed first, in order: %r" % [f.get("task") for f in files])
    for f in files:
        if not isinstance(f, dict) or set(f) != TASK_FILE_KEYS:
            bad("status file entry %r has other keys" % (f,))
        if (f["problem"] is None) == (f["status"] is None):
            bad("status file %s has both or neither of a problem and a status" % f["file"])
        if f["status"] is not None:
            if server.status_problems(f["status"], f["task"]):
                bad("status file %s is passed on although %s" % (
                    f["file"], server.status_problems(f["status"], f["task"])))
    for d in t["details"]:
        if not isinstance(d, dict) or set(d) != TASK_DETAIL_KEYS:
            bad("detail file entry %r has other keys" % (d,))
        if (d["problem"] is None) == (d["detail"] is None):
            bad("detail file %s has both or neither of a problem and a detail" % d["file"])
        if d["detail"] is not None and server.detail_problems(d["detail"], d["task"]):
            bad("detail file %s is passed on although %s" % (
                d["file"], server.detail_problems(d["detail"], d["task"])))
        if d["file"].endswith(".json") and any(f["file"] == d["file"] for f in files):
            bad("the detail file %s is listed as a status file" % d["file"])


# --------------------------------------------------------------------------
# Pass 2: a known fixture, inserted and rolled back around the export.
# --------------------------------------------------------------------------
FX_SUBJECT = "CHECK-LAB-DATA-FIXTURE"
FX_PATH = "check_lab_data/s1/raw.dat"
FX_OCCURRED = "2020-01-02T03:04:05.123456Z"
FX_SIZE = 12345
FX_OBS1 = "0bbe0000-0000-4000-8000-000000000001"
FX_OBS2 = "0bbe0000-0000-4000-8000-000000000002"
FIXTURE = r"""
DO $fx$
DECLARE
    proj uuid; root smallint; sess uuid;
    e1 uuid; e2 uuid; a1 uuid; a2 uuid; a3 uuid; an uuid;
    scan integer; run bigint;
BEGIN
    INSERT INTO lab.project (name) VALUES ('check_lab_data ' || gen_random_uuid())
        RETURNING project_id INTO proj;
    INSERT INTO lab.storage_root (name) VALUES ('check_lab_data-' || gen_random_uuid())
        RETURNING root_id INTO root;
    INSERT INTO lab.subject (subject_id, project_id) VALUES ('%(subject)s', proj);
    INSERT INTO lab.session (subject_id, label, storage_root_id, relative_path)
        VALUES ('%(subject)s', 's1', root, 'check_lab_data/s1') RETURNING session_id INTO sess;
    -- a recording, its file, and one integrity check of that file
    INSERT INTO lab.event (event_type, session_id, occurred_at)
        VALUES ('recording', sess, '%(occurred)s') RETURNING event_id INTO e1;
    INSERT INTO lab.recording_event (event_id, sample_rate_hz, n_channels, duration_s,
                                     hardware_config)
        VALUES (e1, 30000, 64, 3600.50, '{"serial": 12345678901234567890, "gain": 1.50}');
    INSERT INTO lab.artifact (produced_by_event_id, session_id, storage_root_id,
                              relative_path, checksum, size_bytes, role)
        VALUES (e1, sess, root, '%(path)s', repeat('ab', 32), %(size)d, 'raw')
        RETURNING artifact_id INTO a1;
    INSERT INTO lab.artifact_verification (artifact_id, status) VALUES (a1, 'ok');
    -- the event corrected, and its file re-pointed at the correction
    INSERT INTO lab.event (event_type, session_id, occurred_at, supersedes)
        VALUES ('recording', sess, '%(occurred)s', e1) RETURNING event_id INTO e2;
    INSERT INTO lab.recording_event (event_id, sample_rate_hz) VALUES (e2, 24414.0625);
    INSERT INTO lab.artifact (produced_by_event_id, session_id, storage_root_id,
                              relative_path, checksum, size_bytes, role, supersedes)
        VALUES (e2, sess, root, '%(path)s', repeat('ab', 32), %(size)d, 'raw', a1)
        RETURNING artifact_id INTO a2;
    -- an analysis that consumed the file, and a tag on it
    INSERT INTO lab.event (event_type, occurred_at)
        VALUES ('analysis', '2020-01-03T00:00:00Z') RETURNING event_id INTO an;
    INSERT INTO lab.analysis_event (event_id, status, parameters)
        VALUES (an, 'succeeded', '{"thr": 1.50, "seed": 12345678901234567890, "win": [0.10, -2]}');
    INSERT INTO lab.event_input (event_id, artifact_id, role) VALUES (an, a2, 'raw');
    PERFORM lab.fn_tag('artifact', a2::text, 'stage:raw');
    -- the analysis's output, later removed by a clean-up
    INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path, checksum)
        VALUES (an, root, 'check_lab_data/s1/spikes.npy', repeat('cd', 32))
        RETURNING artifact_id INTO a3;
    INSERT INTO lab.artifact_disposition (artifact_id, disposition, occurred_at, note)
        VALUES (a3, 'deleted', '2020-01-04T00:00:00Z', 'check_lab_data deletion');
    -- variables: a number whose text matters, updated; a text value, unset;
    -- a number too long for a double
    PERFORM lab.fn_set_variable('session', sess::text, 'check_lab_data depth', 1200,
                                p_units => 'um', p_label => 'CLD depth');
    PERFORM lab.fn_set_variable('session', sess::text, 'check_lab_data depth', 1350.50,
                                p_note => 'remeasured');
    PERFORM lab.fn_set_variable('subject', '%(subject)s', 'check_lab_data housing', p_text => 'pair');
    PERFORM lab.fn_unset_variable('subject', '%(subject)s', 'check_lab_data housing');
    PERFORM lab.fn_set_variable('artifact', a2::text, 'check_lab_data gain',
                                12345678901234567890.123456789);
    -- the analysis withdrawn
    PERFORM lab.fn_retract('event', an, 'check_lab_data retraction');
    -- a weight and a surgery whose numbers do not survive a double
    INSERT INTO lab.event (event_type, subject_id, occurred_at)
        VALUES ('husbandry', '%(subject)s', '2020-01-03T00:00:00Z') RETURNING event_id INTO e1;
    INSERT INTO lab.husbandry_event (event_id, measure, weight_g, water_ml)
        VALUES (e1, 'weight', 70.10, 0);
    INSERT INTO lab.event (event_type, subject_id, occurred_at)
        VALUES ('surgery', '%(subject)s', '2020-01-01T00:00:00Z') RETURNING event_id INTO e1;
    INSERT INTO lab.surgery_event (event_id, stereotax_ap_mm, stereotax_ml_mm, stereotax_dv_mm)
        VALUES (e1, -1.50, 0.1234567890123456789, 12345678901234567890.5);
    -- a form entry (an observation event), then its correction; the template
    -- marks a body-weight field, which these entries leave empty
    PERFORM lab.fn_publish_form('check_lab_data form',
        '{"format": 1, "sections": [{"fields": [
            {"widget": "number", "variable": "cld obs depth", "units": "um"},
            {"widget": "text", "variable": "cld obs side"}]},
            {"fields": [{"widget": "number", "variable": "cld obs weight", "units": "g",
                         "body_weight": true}]}]}');
    PERFORM lab.fn_record_observation(
        '%(obs1)s', lab.fn_add_subject_form('%(subject)s', 'check_lab_data form'),
        '2020-01-05T10:00:00Z', 'day 5',
        '{"cld obs depth": "0.000100", "cld obs side": "left"}', 'a note');
    PERFORM lab.fn_record_observation(
        '%(obs2)s', lab.fn_add_subject_form('%(subject)s', 'check_lab_data form'),
        '2020-01-05T10:00:00Z', 'day 5',
        '{"cld obs depth": "1350.50", "cld obs side": "left"}', 'a note',
        p_supersedes => '%(obs1)s');
    -- the colony: a retired pair (whose dam is the fixture subject) and its
    -- litter; a protocol that has expired and one in force, with an approved
    -- number; the subject assigned to the first, moved to the second, and a
    -- wrong third assignment withdrawn
    UPDATE lab.colony_entry SET entered_in = 'master_log';
    INSERT INTO lab.breeder_pair (pair_code, dam_subject_id, arrived_on, retired_on, notes)
        VALUES ('CLD-PAIR', '%(subject)s', '2019-01-02', '2020-02-03', 'check_lab_data pair');
    INSERT INTO lab.litter (litter_id, pair_code, litter_number, born_on, n_pups,
                            scheduled_wean_on)
        VALUES ('CLD-LITTER', 'CLD-PAIR', 2, '2019-06-07', 0, '2019-07-01');
    INSERT INTO lab.protocol (code, title, approved_on, expires_on)
        VALUES ('CLD-OLD', 'check_lab_data old', '2010-01-01', '2011-01-01'),
               ('CLD-NEW', NULL, NULL, '2199-12-31');
    INSERT INTO lab.protocol_species_limit (protocol_code, species_code, approved_n, note)
        VALUES ('CLD-NEW', 'meriones_unguiculatus', 3, 'check_lab_data letter');
    UPDATE lab.subject SET species_code = 'meriones_unguiculatus'
        WHERE subject_id = '%(subject)s';
    PERFORM lab.fn_assign_protocol('%(subject)s', 'CLD-OLD',
        p_attributes => '{"import": {"n": 1.50}}');
    PERFORM lab.fn_assign_protocol('%(subject)s', 'CLD-NEW', DATE '2020-01-02', 'moved');
    PERFORM lab.fn_withdraw_protocol_assignment(
        lab.fn_assign_protocol('%(subject)s', 'CLD-OLD', DATE '2020-01-03'), 'check_lab_data wrong');
    -- a NAS directory to search, whose one search (by hand) failed
    INSERT INTO lab.scan_directory (storage_root_id, relative_path, layout, time_zone,
                                    scan_interval_min, mode)
        VALUES (root, 'check_lab_data/scan', 'epsych', 'UTC', 60, 'report')
        RETURNING scan_directory_id INTO scan;
    INSERT INTO lab.scan_run (scan_directory_id, command, mode) VALUES (scan, 'run', 'report')
        RETURNING scan_run_id INTO run;
    INSERT INTO lab.scan_run_result (scan_run_id, outcome, message)
        VALUES (run, 'failed', 'check_lab_data: a folder could not be listed');
    -- the project locked, unlocked and locked again; another one's lock removed
    PERFORM lab.fn_lock_project(proj, 'check_lab_data first');
    PERFORM lab.fn_unlock_project(proj);
    PERFORM lab.fn_lock_project(proj, 'check_lab_data "locked"');
    INSERT INTO lab.project (name) VALUES ('check_lab_data open ' || gen_random_uuid())
        RETURNING project_id INTO proj;
    PERFORM lab.fn_lock_project(proj, 'check_lab_data open');
    PERFORM lab.fn_unlock_project(proj);
END
$fx$;
""" % {"subject": FX_SUBJECT, "path": FX_PATH, "occurred": FX_OCCURRED, "size": FX_SIZE,
       "obs1": FX_OBS1, "obs2": FX_OBS2}


def export_with_fixture():
    env = dict(os.environ)
    env.setdefault("PGDATABASE", "lab")
    env["PGTZ"] = server.SESSION_TIME_ZONE
    env["PGCLIENTENCODING"] = "UTF8"
    # The export, the integrity summary, the database status,
    # fn_check_integrity's own counts and the badges as stored, all in the
    # fixture's transaction: five lines of output.
    script = ("BEGIN;\n" + FIXTURE + server.SQL.rstrip() + "\n"
              + server.INTEGRITY_SQL.rstrip() + "\n"
              + server.STATUS_SQL.rstrip() + "\n"
              + "SELECT coalesce(json_object_agg(severity || '/' || check_name, n), '{}'::json)"
              " FROM (SELECT severity, check_name, count(*) AS n"
              " FROM lab.fn_check_integrity() GROUP BY 1, 2) c;\n"
              + "SELECT coalesce(json_object_agg(project_id, svg), '{}'::json)"
              " FROM lab.project_badge;\n"
              + "ROLLBACK;\n")
    proc = subprocess.run(["psql", "-tAXq", "-v", "ON_ERROR_STOP=1"], input=script,
                          capture_output=True, text=True, encoding="utf-8", env=env)
    if proc.returncode != 0:
        fail("[fixture] psql failed: " + (proc.stderr.strip() or "no message"))
    lines = server.psql_lines(proc.stdout)
    if len(lines) < 5:
        fail("[fixture] psql returned %d rows, expected 5" % len(lines))
    with tempfile.TemporaryDirectory() as folder:
        write_status_folder(folder)
        tasks = json.dumps(server.read_task_status(folder))
    links = json.dumps(server.tool_links("forms/", [("Wiki", "https://example.edu/wiki")]))
    data = json.loads(server.merge_payload(lines[-5], lines[-4],
                                           server.status_json(lines[-3], tasks), links))
    return data, json.loads(lines[-2]), json.loads(lines[-1])


def check_expected_tasks(bad):
    """The tasks the dashboard expects are those tools/task_status.py knows,
    or those server.py is given with --expect."""
    import task_status
    if list(server.STATUS_TASKS) != list(task_status.DEFAULT_STALE_HOURS):
        bad("the dashboard expects %s, tools/task_status.py knows %s"
            % (server.STATUS_TASKS, list(task_status.DEFAULT_STALE_HOURS)))
    with tempfile.TemporaryDirectory() as folder:
        write_status_folder(folder)
        command = [sys.executable, server.__file__, "--status-dir", folder]
        proc = subprocess.run(command + ["--expect", "backup", "nas_search", "--expect",
                                         "integrity_check", "--dump"],
                              capture_output=True, text=True, encoding="utf-8")
        if proc.returncode != 0:
            bad("--dump with --expect failed: %s" % proc.stderr.strip())
            return
        t = json.loads(proc.stdout)["status"]["tasks"]
        if t["expected"] != ["backup", "nas_search", "integrity_check"]:
            bad("with --expect the tasks expected are %r" % t["expected"])
        got = [(f["task"], f["expected"], f["problem"] == "no file") for f in t["files"][:3]]
        if got != [("backup", True, False), ("nas_search", True, True),
                   ("integrity_check", True, True)]:
            bad("with --expect the first files are %r" % got)
        # a file that is there for a task not expected is still shown
        others = {f["task"]: f["expected"] for f in t["files"][3:]}
        if others.get("verify_artifacts") is not False or "wal_check" not in others:
            bad("with --expect the other files are %r" % others)
        proc = subprocess.run(command + ["--expect", "../backup", "--dump"],
                              capture_output=True, text=True, encoding="utf-8")
        if proc.returncode != 2 or "task name" not in proc.stderr:
            bad("--expect ../backup gave exit %d: %s" % (proc.returncode, proc.stderr.strip()))


FX_TASK_TIME = "2020-01-06T03:04:05.123456+00:00"


def fx_status(task, **changes):
    obj = {"format": server.STATUS_FORMAT, "task": task, "host": "check-host",
           "started_at": "2020-01-06T03:00:00.000001+00:00", "finished_at": FX_TASK_TIME,
           "exit_code": 0, "ok": True, "summary": "check_lab_data <b>as written</b>",
           "stale_after_hours": 26}
    obj.update(changes)
    return obj


def fx_detail(task):
    return {"format": server.DETAIL_FORMAT, "task": task, "host": "check-host",
            "started_at": "2020-01-06T03:00:00.000001+00:00", "written_at": FX_TASK_TIME,
            "facts": {"set": "lab_20200106_030000", "dump_bytes": 123456789012, "copy_to": None,
                      "read_back": True, "sets": [{"set": "<b>as written</b>", "dump_bytes": 1}]}}


def write_status_folder(folder):
    """A good file, a failed one, a malformed one, one of another format, one
    the dashboard does not expect, one that is not JSON; the rest absent."""
    files = {
        "backup.json": json.dumps(fx_status("backup")),
        "verify_artifacts.json": json.dumps(fx_status("verify_artifacts", exit_code=1, ok=False)),
        "base_backup.json": json.dumps(fx_status("base_backup", ok=False)),
        "wal_check.json": json.dumps(fx_status("wal_check", format="caraslabdb-task-status/2")),
        "extra_task.json": json.dumps(fx_status("extra_task")),
        "forms_csv_rebuild.json": '{"format": "caraslabdb-task-status/1",',
        "notes.txt": "not a status file",
        # detail files: one as the tools write it, one with a fraction, one of
        # another task; none is a status file
        "backup.detail.json": json.dumps(fx_detail("backup")),
        "base_backup.detail.json": '{"format": "caraslabdb-task-detail/1", "task": "base_backup", '
                                   '"host": "h", "started_at": "%s", "written_at": "%s", '
                                   '"facts": {"gb": 3.4}}' % (FX_TASK_TIME, FX_TASK_TIME),
        "wal_check.detail.json": json.dumps(fx_detail("backup")),
    }
    for name, text in files.items():
        with open(os.path.join(folder, name), "w", encoding="utf-8") as fh:
            fh.write(text)


def check_fixture(data, integrity_counts, stored_badges):
    def bad(msg):
        fail("[fixture] " + msg)

    if not any(s["subject_id"] == FX_SUBJECT for s in data["subjects"]):
        bad("the fixture subject is not in subjects")
    # every badge, the fixture project's among them, is the text stored
    fx_project = next(s["project_id"] for s in data["subjects"] if s["subject_id"] == FX_SUBJECT)
    exported = {b["project_id"]: b["svg"] for b in data["projectBadges"]}
    if fx_project not in exported or exported != stored_badges:
        bad("projectBadges is not lab.project_badge's svg as stored")
    # the lock in force, with its note; a removed lock is not in the export
    locks = [r for r in data["projectLocks"] if (r["note"] or "").startswith("check_lab_data")]
    if [(r["project_id"], r["note"]) for r in locks] != [(fx_project, 'check_lab_data "locked"')] \
            or not locks[0]["locked_login"] \
            or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", locks[0]["locked_at"]):
        bad("projectLocks is %r" % locks)
    sessions = [s for s in data["sessions"] if s["subject_id"] == FX_SUBJECT]
    if len(sessions) != 1:
        bad("expected 1 fixture session, found %d" % len(sessions))

    recs = [e for e in data["events"]
            if e["subject_id"] == FX_SUBJECT and e["event_type"] == "recording"]
    if len(recs) != 2 or any(e["event_type"] != "recording" for e in recs):
        bad("expected the 2 fixture recording events, found %d" % len(recs))
    new = [e for e in recs if e["supersedes"] is not None]
    old = [e for e in recs if e["supersedes"] is None]
    if len(new) != 1 or len(old) != 1 or new[0]["supersedes"] != old[0]["event_id"]:
        bad("the correction's supersedes link is not exported: %r"
            % [e["supersedes"] for e in recs])
    for e in recs:
        if e["occurred_at"] != FX_OCCURRED:
            bad("occurred_at came back as %r, sent %r" % (e["occurred_at"], FX_OCCURRED))
        if e["session_id"] != sessions[0]["session_id"]:
            bad("event %s lost its session" % e["event_id"])
    # a detail row's numbers and jsonb come back as the exact text stored
    rates = sorted(e["detail"].get("sample_rate_hz") for e in recs)
    if rates != ["24414.0625", "30000"]:
        bad("detail.sample_rate_hz came back as %r" % rates)
    d = old[0]["detail"]
    got = (d["n_channels"], d["duration_s"], d["hardware_config"])
    if got != ("64", "3600.50", '{"gain": 1.50, "serial": 12345678901234567890}'):
        bad("the first recording's n_channels, duration_s, hardware_config came back as %r"
            % (got,))
    if new[0]["detail"]["hardware_config"] is not None:
        bad("a NULL hardware_config came back as %r" % (new[0]["detail"]["hardware_config"],))
    by_type = {e["event_type"]: e["detail"] for e in data["events"]
               if e["subject_id"] == FX_SUBJECT and e["event_type"] in ("husbandry", "surgery")}
    h = by_type.get("husbandry", {})
    if (h.get("weight_g"), h.get("water_ml")) != ("70.10", "0"):
        bad("detail weight_g, water_ml came back as %r, sent 70.10, 0"
            % ((h.get("weight_g"), h.get("water_ml")),))
    s = by_type.get("surgery", {})
    got = (s.get("stereotax_ap_mm"), s.get("stereotax_ml_mm"), s.get("stereotax_dv_mm"))
    if got != ("-1.50", "0.1234567890123456789", "12345678901234567890.5"):
        bad("detail stereotax_*_mm came back as %r" % (got,))

    arts = [a for a in data["artifacts"] if a["relative_path"] == FX_PATH]
    if len(arts) != 2:
        bad("expected the 2 fixture artifact rows, found %d" % len(arts))
    a_new = [a for a in arts if a["supersedes"] is not None]
    a_old = [a for a in arts if a["supersedes"] is None]
    if len(a_new) != 1 or len(a_old) != 1 or a_new[0]["supersedes"] != a_old[0]["artifact_id"]:
        bad("the artifact correction's supersedes link is not exported")
    if a_new[0]["produced_by_event_id"] != new[0]["event_id"]:
        bad("the corrected artifact does not point at the corrected event")
    for a in arts:
        if a["size_bytes"] != FX_SIZE:
            bad("size_bytes came back as %r, sent %d" % (a["size_bytes"], FX_SIZE))
        if a["checksum"] != "ab" * 32 or a["checksum_algo"] != "sha256":
            bad("checksum came back as %s:%s" % (a["checksum_algo"], a["checksum"]))
        # the check was recorded against the first row; the correction
        # describes the same file and must report the same check
        v = a["verification"]
        if v["status"] != "ok" or v["verified_artifact_id"] != a_old[0]["artifact_id"]:
            bad("artifact %s verification is %r; expected the file's 'ok' check, "
                "recorded against %s" % (a["artifact_id"], v, a_old[0]["artifact_id"]))

    edges = [i for i in data["eventInputs"] if i["artifact_id"] == a_new[0]["artifact_id"]]
    if len(edges) != 1 or edges[0]["role"] != "raw":
        bad("the fixture's provenance edge is not exported: %r" % edges)
    consumer = [e for e in data["events"] if e["event_id"] == edges[0]["event_id"]]
    if len(consumer) != 1 or consumer[0]["event_type"] != "analysis" \
            or consumer[0]["detail"].get("status") != "succeeded":
        bad("the consuming analysis event is not exported with its detail row")
    params = consumer[0]["detail"].get("parameters")
    if params != '{"thr": 1.50, "win": [0.10, -2], "seed": 12345678901234567890}':
        bad("detail.parameters came back as %r" % (params,))
    if consumer[0]["detail"].get("environment") is not None:
        bad("a NULL environment came back as %r" % (consumer[0]["detail"].get("environment"),))

    tags = [r for r in data["tagAssignments"]
            if r["entity_kind"] == "artifact" and r["entity_id"] == a_new[0]["artifact_id"]]
    if [(r["tag"], r["op"]) for r in tags] != [("stage:raw", "add")]:
        bad("the fixture's tag assignment came back as %r" % tags)
    # the login the database stamped: the fixture's, like its artifact's
    elif tags[0]["applied_login"] is None or tags[0]["applied_login"] != a_new[0]["created_login"]:
        bad("the fixture's tag assignment applied_login is %r, its artifact's created_login %r"
            % (tags[0]["applied_login"], a_new[0]["created_login"]))

    # variables: the log in order, each value as the exact text stored
    defs = {v["name"]: v for v in data["variables"]}
    depth = defs.get("check_lab_data depth")
    if not depth or (depth["label"], depth["units"], depth["value_type"]) != ("CLD depth", "um", "number"):
        bad("the fixture's variable definition came back as %r" % depth)
    if not isinstance(depth["applies_to"], list) or "session" not in depth["applies_to"]:
        bad("variable applies_to came back as %r" % depth["applies_to"])
    mine = [(r["entity_kind"], r["entity_id"], r["variable"], r["op"], r["value"], r["note"])
            for r in data["variableValues"] if r["variable"].startswith("check_lab_data ")]
    want = [("session", sessions[0]["session_id"], "check_lab_data depth", "set", "1200", None),
            ("session", sessions[0]["session_id"], "check_lab_data depth", "set", "1350.50", "remeasured"),
            ("subject", FX_SUBJECT, "check_lab_data housing", "set", "pair", None),
            ("subject", FX_SUBJECT, "check_lab_data housing", "unset", None, None),
            ("artifact", a_new[0]["artifact_id"], "check_lab_data gain", "set",
             "12345678901234567890.123456789", None)]
    if mine != want:
        bad("the fixture's variable log came back as %r" % mine)

    # the retraction
    rets = [r for r in data["retractions"] if r["entity_id"] == consumer[0]["event_id"]]
    if [(r["entity_kind"], r["reason"]) for r in rets] != [("event", "check_lab_data retraction")]:
        bad("the fixture's retraction came back as %r" % rets)

    # the disposition, on the analysis's output
    out = [a for a in data["artifacts"] if a["relative_path"] == "check_lab_data/s1/spikes.npy"]
    if len(out) != 1 or out[0]["produced_by_event_id"] != consumer[0]["event_id"]:
        bad("the analysis's output is not exported: %r" % out)
    disp = [(d["disposition"], d["successor_artifact_id"], d["occurred_at"], d["note"])
            for d in data["dispositions"] if d["artifact_id"] == out[0]["artifact_id"]]
    if disp != [("deleted", None, "2020-01-04T00:00:00Z", "check_lab_data deletion")]:
        bad("the fixture's disposition came back as %r" % disp)

    # the form entry and its correction: the detail row, and the values as
    # the exact text stored, the unchanged one carried forward
    obs = {e["event_id"]: e for e in data["events"] if e["event_type"] == "observation"
           and e["subject_id"] == FX_SUBJECT}
    if set(obs) != {FX_OBS1, FX_OBS2} or obs[FX_OBS2]["supersedes"] != FX_OBS1:
        bad("the fixture's form entries came back as %r" % sorted(obs))
    for e in obs.values():
        d = e["detail"]
        if set(d) != {"subject_form_id", "form_name", "form_version", "session_label"} \
                or (d["form_name"], d["form_version"], d["session_label"]) \
                != ("check_lab_data form", "1", "day 5"):
            bad("form entry %s detail came back as %r" % (e["event_id"], d))
    # the subject form both entries were made on: the subject's own project
    proj = [s["project_id"] for s in data["subjects"] if s["subject_id"] == FX_SUBJECT][0]
    sfs = [(r["subject_id"], r["project_id"], r["form_name"], r["form_label"], r["form_version"],
            r["retired_at"]) for r in data["subjectForms"] if r["subject_id"] == FX_SUBJECT]
    if sfs != [(FX_SUBJECT, proj, "check_lab_data form", "check_lab_data form", 1, None)]:
        bad("the fixture's subject form came back as %r" % sfs)
    sf_id = [r["subject_form_id"] for r in data["subjectForms"] if r["subject_id"] == FX_SUBJECT][0]
    if any(e["detail"]["subject_form_id"] != sf_id for e in obs.values()):
        bad("the fixture's form entries do not name its subject form")
    got_obs = [(r["entity_id"], r["variable"], r["op"], r["value"])
               for r in data["variableValues"]
               if r["entity_kind"] == "event" and r["entity_id"] in obs]
    want_obs = [(FX_OBS1, "cld obs depth", "set", "0.000100"),
                (FX_OBS1, "cld obs side", "set", "left"),
                (FX_OBS1, "entry note", "set", "a note"),
                (FX_OBS2, "cld obs depth", "set", "0.000100"),
                (FX_OBS2, "cld obs side", "set", "left"),
                (FX_OBS2, "entry note", "set", "a note"),
                (FX_OBS2, "cld obs depth", "set", "1350.50")]
    if got_obs != want_obs:
        bad("the form entries' values came back as %r" % got_obs)

    # the body-weight field of the fixture's template, by its version
    bw = [(r["form_name"], r["form_version"], r["variable"]) for r in data["bodyWeightFields"]
          if r["form_name"] == "check_lab_data form"]
    if bw != [("check_lab_data form", 1, "cld obs weight")]:
        bad("the fixture's body-weight field came back as %r" % bw)
    units = {v["name"]: v["units"] for v in data["variables"]}.get("cld obs weight")
    if units != "g":
        bad("the body-weight field's variable has units %r, not g" % units)

    # the NAS directory and its failed search, as lab.scan_directory_status has it
    scans = [r for r in data["status"]["database"]["scan_directories"]
             if r["relative_path"] == "check_lab_data/scan"]
    if len(scans) != 1:
        bad("the fixture's scan directory came back %d times" % len(scans))
    r = scans[0]
    got = (r["mode"], r["layout"], r["last_run_command"], r["last_run_outcome"],
           r["last_run_message"], r["is_running"], r["last_ok_finished_at"], r["n_held"])
    if got != ("report", "epsych", "run", "failed", "check_lab_data: a folder could not be listed",
               False, None, 0):
        bad("the fixture's scan directory came back as %r" % (got,))
    a = data["status"]["database"]["archive"]
    mode = subprocess.run(["psql", "-tAXq", "-c", "SHOW archive_mode"], capture_output=True,
                          text=True).stdout.strip()
    if a["mode"] != mode:
        bad("archive mode came back as %r; SHOW archive_mode says %r" % (a["mode"], mode))

    # the status files: every expected task, then the others by name, each
    # with what is wrong with it or the object as written
    t = data["status"]["tasks"]
    by_file = {f["file"]: f for f in t["files"]}
    if [f["file"] for f in t["files"]] != [x + ".json" for x in server.STATUS_TASKS] + [
            "extra_task.json"]:
        bad("the status files listed are %r" % [f["file"] for f in t["files"]])
    if by_file["backup.json"]["status"] != fx_status("backup"):
        bad("backup.json came back as %r" % (by_file["backup.json"],))
    v = by_file["verify_artifacts.json"]
    if v["problem"] is not None or (v["status"]["exit_code"], v["status"]["ok"]) != (1, False):
        bad("the failed task came back as %r" % (v,))
    problems = {name: by_file[name]["problem"] for name in
                ("base_backup.json", "wal_check.json", "forms_csv_rebuild.json",
                 "backup_check.json", "schema_drift.json")}
    want = {"base_backup.json": "ok is false but exit_code is 0",
            "wal_check.json": 'the file is of another format, "caraslabdb-task-status/2" '
                              '(this dashboard reads caraslabdb-task-status/1)',
            "backup_check.json": "no file", "schema_drift.json": "no file"}
    for name, text in want.items():
        if problems[name] != text:
            bad("%s: problem %r, expected %r" % (name, problems[name], text))
    if not str(problems["forms_csv_rebuild.json"]).startswith("the file is not valid JSON"):
        bad("a file that is not JSON came back as %r" % problems["forms_csv_rebuild.json"])
    if by_file["extra_task.json"]["expected"] or by_file["extra_task.json"]["problem"]:
        bad("the unexpected task's file came back as %r" % (by_file["extra_task.json"],))
    # the detail files: as written when they keep their contract, else why not
    details = {d["file"]: d for d in t["details"]}
    if list(details) != ["backup.detail.json", "base_backup.detail.json", "wal_check.detail.json"]:
        bad("the detail files listed are %r" % list(details))
    if details["backup.detail.json"] != {"task": "backup", "file": "backup.detail.json",
                                         "problem": None, "detail": fx_detail("backup")}:
        bad("backup.detail.json came back as %r" % (details["backup.detail.json"],))
    if "fraction" not in str(details["base_backup.detail.json"]["problem"]) \
            or details["base_backup.detail.json"]["detail"] is not None:
        bad("a detail file with a fraction came back as %r" % (details["base_backup.detail.json"],))
    if "task is \"backup\", not \"wal_check\"" not in str(details["wal_check.detail.json"]["problem"]):
        bad("a detail file of another task came back as %r" % (details["wal_check.detail.json"],))
    check_expected_tasks(bad)
    if [x["href"] for x in data["links"]] != ["forms/", "https://example.edu/wiki"]:
        bad("the links came back as %r" % data["links"])

    # the colony, as stored (and, from the fixture, entered in the master log)
    if data["colonyEntry"] != "master_log":
        bad("the fixture's lab.colony_entry came back as %r" % (data["colonyEntry"],))
    pairs = [(r["pair_code"], r["dam_subject_id"], r["sire_subject_id"], r["arrived_on"],
              r["retired_on"], r["notes"]) for r in data["breederPairs"] if r["pair_code"] == "CLD-PAIR"]
    if pairs != [("CLD-PAIR", FX_SUBJECT, None, "2019-01-02", "2020-02-03", "check_lab_data pair")]:
        bad("the fixture's breeder pair came back as %r" % pairs)
    lit = [(r["pair_code"], r["litter_number"], r["born_on"], r["n_pups"], r["scheduled_wean_on"])
           for r in data["litters"] if r["litter_id"] == "CLD-LITTER"]
    if lit != [("CLD-PAIR", 2, "2019-06-07", 0, "2019-07-01")]:
        bad("the fixture's litter came back as %r" % lit)
    prot = {r["code"]: (r["title"], r["approved_on"], r["expires_on"], r["is_expired"])
            for r in data["protocols"] if r["code"].startswith("CLD-")}
    if prot != {"CLD-OLD": ("check_lab_data old", "2010-01-01", "2011-01-01", True),
                "CLD-NEW": (None, None, "2199-12-31", False)}:
        bad("the fixture's protocols came back as %r" % prot)
    lim = [(r["protocol_code"], r["species_code"], r["approved_n"], r["note"])
           for r in data["protocolLimits"] if r["protocol_code"].startswith("CLD-")]
    if lim != [("CLD-NEW", "meriones_unguiculatus", 3, "check_lab_data letter")]:
        bad("the fixture's approved numbers came back as %r" % lim)
    asg = [(r["protocol_code"], r["assigned_on"], r["note"], json.loads(r["attributes"]),
            r["is_current"], r["is_withdrawn"], r["withdrawal_reason"])
           for r in data["protocolAssignments"] if r["subject_id"] == FX_SUBJECT]
    if asg != [("CLD-OLD", None, None, {"import": {"n": 1.50}}, False, False, None),
               ("CLD-NEW", "2020-01-02", "moved", {}, True, False, None),
               ("CLD-OLD", "2020-01-03", None, {}, False, True, "check_lab_data wrong")]:
        bad("the fixture's protocol assignments came back as %r" % asg)
    attrs = [r["attributes"] for r in data["protocolAssignments"]
             if r["subject_id"] == FX_SUBJECT][0]
    if attrs != '{"import": {"n": 1.50}}':
        bad("assignment attributes came back as %r, not the JSON text stored" % attrs)
    use = sorted((r["protocol_code"], r["species_code"], r["approved_n"], r["n_ever_assigned"],
                  r["n_current_alive"], r["n_remaining"], r["limit_note"])
                 for r in data["protocolUsage"] if r["protocol_code"].startswith("CLD-"))
    if use != [("CLD-NEW", "meriones_unguiculatus", 3, 1, 1, 2, "check_lab_data letter"),
               ("CLD-OLD", "meriones_unguiculatus", None, 1, 0, None, None)]:
        bad("the fixture's protocol usage came back as %r" % use)

    # the integrity summary agrees with lab.fn_check_integrity() itself
    got = {"%s/%s" % (c["severity"], c["check_name"]): c["count"]
           for c in data["integrity"]["checks"]}
    if got != integrity_counts:
        bad("integrity summary %r differs from lab.fn_check_integrity() %r"
            % (got, integrity_counts))


# --------------------------------------------------------------------------
# The server's summary caches and its reading of psql's output: no database.
# --------------------------------------------------------------------------
class _Source:
    """A compute() for a _SummaryCache: counts its calls, returns what it is
    told to, raises when told to, and can be held until released."""

    def __init__(self):
        self.calls = 0
        self.value = "v1"
        self.fail = False
        self.hold = None

    def __call__(self):
        self.calls += 1
        if self.hold is not None:
            self.hold.wait(30)
        if self.fail:
            raise RuntimeError("check_lab_data: a refresh that fails (expected in the output)")
        return self.value


def _settle(cache):
    """Wait until the cache's refresh, if one runs, has finished."""
    for _ in range(600):
        with cache.lock:
            if cache.job is None:
                return
        time.sleep(0.01)
    fail("[caches] a refresh did not finish")


def _age(cache, seconds):
    """Make the cache's text SECONDS old, as if nobody had asked meanwhile."""
    with cache.lock:
        cache.at = time.monotonic() - seconds


def check_summary_caches():
    def bad(msg):
        fail("[caches] " + msg)

    # 1. What is cheap to read (max_age = ttl): an expired text is read again
    #    before the answer, however old it is.
    src = _Source()
    cheap = server._SummaryCache("check cheap", src, 300.0, 30.0, "UNAVAILABLE")
    if cheap.get(5) != "v1" or src.calls != 1:
        bad("the first get() did not wait for the first reading")
    if cheap.get(5) != "v1" or src.calls != 1:
        bad("a fresh text was read again")
    src.value = "v2"
    _age(cheap, 3 * 86400.0)
    got = cheap.get(5)
    if got != "v2":
        bad("a reading three days old was served (%r) instead of being read again" % got)
    _settle(cheap)
    _age(cheap, 301.0)
    src.value = "v3"
    got = cheap.get(5)
    if got != "v3":
        bad("a reading just past its cache time was served (%r)" % got)
    # ... and when it cannot be read again, the old one is not passed off as
    # the state now: the fixed text, and no new attempt for RETRY seconds.
    _settle(cheap)
    _age(cheap, 3 * 86400.0)
    src.fail = True
    calls = src.calls
    got = cheap.get(5)
    if got != "UNAVAILABLE":
        bad("after a failed reading an expired text was served (%r)" % got)
    _settle(cheap)
    if cheap.get(5) != "UNAVAILABLE" or src.calls != calls + 1:
        bad("a failed reading was tried again inside its retry time (%d calls, expected %d)"
            % (src.calls, calls + 1))
    with cheap.lock:
        cheap.failed_at = time.monotonic() - 31.0
    src.fail = False
    src.value = "v4"
    if cheap.get(5) != "v4":
        bad("a reading was not tried again once its retry time had passed")

    # 2. What is expensive (max_age > ttl): past its cache time the old text
    #    is served while the refresh runs, but never past max_age.
    src = _Source()
    dear = server._SummaryCache("check dear", src, 300.0, 30.0, "UNAVAILABLE",
                                max_age=3600.0)
    if dear.get(5) != "v1":
        bad("the first get() of the bounded cache did not wait")
    src.value = "v2"
    src.hold = threading.Event()
    _age(dear, 400.0)
    began = time.monotonic()
    got = dear.get(5)
    if got != "v1" or time.monotonic() - began > 2.0:
        bad("a text 400 s old was not served at once while its refresh ran (%r)" % got)
    src.hold.set()
    _settle(dear)
    src.hold = None
    if dear.get(5) != "v2" or src.calls != 2:
        bad("the refresh started in the background did not replace the text")
    src.value = "v3"
    src.hold = threading.Event()
    _age(dear, 3601.0)
    if dear.get(0) != "UNAVAILABLE":
        bad("a text older than max_age was served by a get() that does not wait")
    threading.Timer(0.3, src.hold.set).start()
    got = dear.get(10)
    if got != "v3":
        bad("a text older than max_age was served (%r) instead of the refresh's" % got)
    _settle(dear)
    src.hold = None
    # A failed refresh: the old text while it is inside max_age, the fixed
    # text once it is not.
    src.fail = True
    _age(dear, 400.0)
    if dear.get(5) != "v3":
        bad("a text inside max_age was not served when its refresh failed")
    _settle(dear)
    with dear.lock:
        dear.failed_at = None
    _age(dear, 3601.0)
    if dear.get(5) != "UNAVAILABLE":
        bad("a text older than max_age was served after its refresh failed")
    _settle(dear)

    # 3. The server's own three, as it sets them up.
    for cache, what in ((server._task_status, "the task status files"),
                        (server._db_status, "the database status")):
        if cache.max_age != cache.ttl:
            bad("%s may be served %g s old, past its cache time of %g s"
                % (what, cache.max_age, cache.ttl))
    if (server._integrity.max_age != server.INTEGRITY_MAX_AGE_SECONDS
            or not server._integrity.ttl < server._integrity.max_age <= 3600.0):
        bad("the integrity summary's oldest served age is %g s" % server._integrity.max_age)
    # The status files through the server's own cache: a file that changes
    # while nobody asks is read again by the next request.
    was = server.STATUS_DIR
    cache = server._task_status
    with tempfile.TemporaryDirectory() as folder:
        server.STATUS_DIR = folder
        try:
            def write(code):
                obj = fx_status("backup", exit_code=code, ok=code == 0,
                                summary="ok" if code == 0 else "pg_dump failed")
                with open(os.path.join(folder, "backup.json"), "w", encoding="utf-8",
                          newline="\n") as fh:
                    json.dump(obj, fh)

            def backup_code():
                files = json.loads(cache.get(10))["files"]
                return [f["status"]["exit_code"] for f in files if f["file"] == "backup.json"]

            write(0)
            with cache.lock:
                cache.at = cache.raw = cache.failed_at = None
            if backup_code() != [0]:
                bad("the status folder was not read: %r" % cache.get(10))
            write(1)                # Saturday's backup fails; nobody looks
            if backup_code() != [0]:
                bad("the status files were read again inside their cache time")
            _age(cache, 2 * 86400.0)
            if backup_code() != [1]:
                bad("Monday's first load shows the backup as it was before it failed")
        finally:
            _settle(cache)
            server.STATUS_DIR = was
            with cache.lock:
                cache.at = cache.raw = cache.failed_at = None


# A JSON row as PostgreSQL prints it: these three are line ends to
# str.splitlines() and plain characters to JSON and to PostgreSQL.
SEPARATORS = "\u2028\u2029\u0085"
SEPARATOR_SQL = ("SELECT json_build_object('note', 'before' || chr(8232) || 'line' || chr(8233)"
                 " || 'para' || chr(133) || 'after', 'n', 1);")


def check_psql_lines():
    def bad(msg):
        fail("[psql output] " + msg)

    row = json.dumps({"note": "before\u2028line\u2029para\u0085after \x0b\x0c\x1c\x1d\x1e",
                      "n": 1}, ensure_ascii=False)
    for name, out in (("LF", "BEGIN\n" + row + "\n\n"),
                      ("CR LF", row + "\r\n\r\n"),
                      ("no end", row)):
        got = server.psql_lines(out)
        if got[-1:] != [row]:
            bad("%s: the row came back as %r" % (name, got))
    if server.psql_lines("a\r\n \t\r\nb \n\n") != ["a", "b"]:
        bad("blank lines or line ends were kept: %r" % server.psql_lines("a\r\n \t\r\nb \n\n"))
    if server.psql_lines("") != [] or server.psql_lines("\n\r\n") != []:
        bad("an empty output has rows")
    if shutil.which("psql") is None:
        return False
    got = server._fetch_via_psql(SEPARATOR_SQL)
    try:
        note = json.loads(got)["note"]
    except (ValueError, KeyError, TypeError):
        bad("a payload holding U+2028, U+2029 and U+0085 was cut: %r" % got)
    if note != "before\u2028line\u2029para\u0085after":
        bad("the payload's note came back as %r" % note)
    return True


def main():
    # The refreshes made to fail there are logged by the server with their
    # tracebacks, as they should be; they are kept out of this check's output.
    log = io.StringIO()
    stderr, sys.stderr = sys.stderr, log
    try:
        check_summary_caches()
    finally:
        sys.stderr = stderr
    if log.getvalue().count("check cheap failed:") != 1 or "Traceback" not in log.getvalue():
        fail("[caches] a failed refresh was not logged once with its cause:\n" + log.getvalue())
    check_psql_lines()
    data = json.loads(server.fetch_payload())
    check_shape(data, "database")
    summary = ("%d events, %d artifacts, %d tag assignments, %d variable values, %d checks, "
               "%d scan directories" % (
                   len(data["events"]), len(data["artifacts"]), len(data["tagAssignments"]),
                   len(data["variableValues"]), len(data["integrity"]["checks"]),
                   len(data["status"]["database"]["scan_directories"])))
    if "--no-fixture" in sys.argv[1:]:
        print("check_lab_data: OK (%s; fixture pass skipped)" % summary)
        return
    if shutil.which("psql") is None:
        fail("psql is not on PATH, so the fixture pass cannot run "
             "(--no-fixture checks only the rows already in the database)")
    fixture, integrity_counts, stored_badges = export_with_fixture()
    check_shape(fixture, "fixture")
    check_fixture(fixture, integrity_counts, stored_badges)
    print("check_lab_data: OK (%s; fixture round trip verified)" % summary)


if __name__ == "__main__":
    main()

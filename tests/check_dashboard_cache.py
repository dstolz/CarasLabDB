#!/usr/bin/env python3
"""Check that web/live/server.py keeps the export only while nothing changed.

The server's own request path (server.cached_payload) is run against a real
database, with the 5 s floor set to 0, and how often lab_data.sql ran is
counted by wrapping server.fetch_lab_data:

* loads with no change in between run it once, NOW still moving on;
* a commit of each kind (an insert, lab.fn_tag, an update of a subject,
  lab.fn_set_variable, lab.fn_retract, a transaction that was open during the
  previous export, a commit in another database) runs it again, and the change
  is in the answer;
* the age limit, the lab's date and the server's start time each run it again;
* a failed export or a failed change test is answered with a failure, never
  with the export from before, and is not kept;
* concurrent loads share one export;
* an answer is the same payload plain and gzipped, over HTTP too.

The server reads as a login of its own that only inherits lab_ro, over
PGHOST (127.0.0.1 when unset), which the check creates and drops. The check
itself connects from the PG* environment as a superuser and COMMITS rows, so
give it a scratch database with schema.sql and grants.sql:

    PGDATABASE=lab_test python tests/check_dashboard_cache.py
"""
import gzip
import json
import os
import secrets
import shutil
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import psycopg
from psycopg import sql

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "web", "live"))
import server  # noqa: E402

real_fetch = server.fetch_lab_data
exports = []          # one entry per run of lab_data.sql
keys = []             # what each change test found
fail_on = set()       # SQL texts that fail now
overrides = {}        # members of the change test's answer to replace


def fail(msg):
    print("check_dashboard_cache: FAILED: " + msg, file=sys.stderr)
    sys.exit(1)


def check(ok, msg):
    if not ok:
        fail(msg)


def counting_fetch(query):
    if query in fail_on:
        raise RuntimeError("failure made by the check")
    if query == server.SQL:
        exports.append(1)
    out = real_fetch(query)
    if query == server.TOKEN_SQL:
        token = json.loads(out)
        token.update(overrides)
        keys.append((token["started"], token["snapshot"], token["lab_date"]))
        out = json.dumps(token)
    return out


def load():
    payload = server.cached_payload()
    raw = payload.raw()
    check(gzip.decompress(payload.gz()) == raw, "the gzipped answer is not the plain one")
    return json.loads(raw)


def unchanged_loads():
    """Two loads between which the change test saw nothing new (the cluster
    can be committing on its own: autovacuum, or other databases' users), and
    how often lab_data.sql ran for the second."""
    for _ in range(100):
        first = load()
        count = len(exports)
        second = load()
        if keys[-2] == keys[-1]:
            return first, second, len(exports) - count
    fail("the database never stayed unchanged between two loads")


def changed(what, make, seen):
    """A commit by MAKE() is in the next answer."""
    before = load()
    check(not seen(before), "%s: seen before it was made" % what)
    count = len(exports)
    make()
    after = load()
    check(len(exports) == count + 1, "%s: the export was not run again" % what)
    check(seen(after), "%s: not in the answer" % what)


def main():
    server.CACHE_SECONDS = 0.0
    server.ERROR_RETRY_SECONDS = 0.0
    server.fetch_lab_data = counting_fetch

    admin = psycopg.connect(autocommit=True)
    tail = secrets.token_hex(6)
    database = admin.info.dbname
    role, password = "%s_dashcache_%s" % (database[:30], tail), secrets.token_hex(16)
    admin.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE lab_ro").format(
        sql.Identifier(role), sql.Literal(password)))
    saved = dict(os.environ)
    try:
        os.environ.update(PGUSER=role, PGPASSWORD=password, PGDATABASE=database)
        os.environ.setdefault("PGHOST", "127.0.0.1")
        check(json.loads(server._fetch_via_psycopg("SELECT to_json(current_user)::text;"))
              == role, "the server is not reading as the lab_ro login")
        run_checks(admin, tail)
    finally:
        os.environ.clear()
        os.environ.update(saved)
        admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
        admin.close()
    print("check_dashboard_cache: OK")


def run_checks(admin, tail):
    def one(query, *args):
        return admin.execute(query, args).fetchone()[0]

    name = "dashcache " + tail
    subject = "SUBJ-ID-" + str(int(tail, 16) % 10**9)

    # -- nothing changed: one export -------------------------------------
    first, second, ran = unchanged_loads()
    check(ran == 0, "the export ran again with nothing changed")
    check(second["NOW"] >= first["NOW"] and "integrity" in second and "status" in second
          and "links" in second and "help_url" in second, "a reused export lost a part")
    fresh = json.loads(server.fetch_lab_data(server.SQL))
    check({k: v for k, v in second.items() if k not in ("NOW", "integrity", "status", "links", "help_url")}
          == {k: v for k, v in fresh.items() if k != "NOW"},
          "a reused export differs from a fresh one")
    stamp = second["NOW"]
    admin.execute("SELECT pg_sleep(0.01)")
    check(load()["NOW"] > stamp, "NOW did not move on")
    # the psql fallback reads the same change test
    if shutil.which("psql"):
        check(set(json.loads(server._fetch_via_psql(server.TOKEN_SQL)))
              == {"started", "snapshot", "lab_date", "now"}, "the change test through psql")

    # -- every kind of commit ---------------------------------------------
    def project(data):
        return next((p for p in data["projects"] if p["name"] == name), None)

    changed("an insert",
            lambda: admin.execute("INSERT INTO lab.project (name) VALUES (%s)", (name,)),
            lambda d: project(d) is not None)
    admin.execute("INSERT INTO lab.subject (subject_id, project_id) "
                  "SELECT %s, project_id FROM lab.project WHERE name = %s", (subject, name))
    changed("fn_tag",
            lambda: one("SELECT lab.fn_tag('subject', %s, %s)", subject, "topic:dash" + tail),
            lambda d: any(t["entity_id"] == subject for t in d["tagAssignments"]))
    changed("an update of a subject",
            lambda: admin.execute("UPDATE lab.subject SET notes = %s WHERE subject_id = %s",
                                  (tail, subject)),
            lambda d: any(s["notes"] == tail for s in d["subjects"]))
    changed("fn_set_variable",
            lambda: one("SELECT lab.fn_set_variable('subject', %s, %s, 1.50)",
                        subject, "dashcache " + tail),
            lambda d: any(v["entity_id"] == subject and v["value"] == "1.50"
                          for v in d["variableValues"]))
    event = one("INSERT INTO lab.event (event_type, occurred_at) VALUES ('analysis', now()) "
                "RETURNING event_id")
    admin.execute("INSERT INTO lab.analysis_event (event_id, status) VALUES (%s, 'succeeded')",
                  (event,))
    changed("fn_retract",
            lambda: one("SELECT lab.fn_retract('event', %s, %s)", event, tail),
            lambda d: any(r["reason"] == tail for r in d["retractions"]))

    # a transaction open while an export ran, committed afterwards
    other = psycopg.connect(dbname=admin.info.dbname, user=admin.info.user,
                            host=admin.info.host, port=admin.info.port,
                            password=admin.info.password)
    try:
        def open_insert():
            other.execute("INSERT INTO lab.project (name) VALUES (%s)", (name + " open",))

        def present(d):
            return any(p["name"] == name + " open" for p in d["projects"])

        open_insert()
        changed("a commit of a transaction open during the export", other.commit, present)
    finally:
        other.close()

    # a commit elsewhere in the cluster costs an export (the key says so)
    load()
    count = len(exports)
    with psycopg.connect(dbname="postgres", user=admin.info.user, host=admin.info.host,
                         port=admin.info.port, password=admin.info.password) as elsewhere:
        elsewhere.execute("SELECT pg_current_xact_id()")
    load()
    check(len(exports) == count + 1, "a commit in another database: no new export")

    # -- what time does ----------------------------------------------------
    real_clock, age = server._clock, [0.0]
    server._clock = lambda: real_clock() + age[0]
    try:
        unchanged_loads()
        count = len(exports)
        age[0] = server.EXPORT_MAX_AGE_SECONDS + 1
        load()
        check(len(exports) == count + 1, "an export older than the age limit was used")
    finally:
        server._clock = real_clock
    for member, value in (("lab_date", "2999-01-01"), ("started", "another start")):
        load()
        count = len(exports)
        overrides[member] = value
        load()
        check(len(exports) == count + 1, "a new %s: the export was not run again" % member)
        overrides.clear()

    # -- failures ----------------------------------------------------------
    for what, query in (("the export", server.SQL), ("the change test", server.TOKEN_SQL)):
        load()
        admin.execute("UPDATE lab.subject SET notes = %s WHERE subject_id = %s",
                      (what, subject))
        fail_on.add(query)
        try:
            for _ in range(2):
                try:
                    server.cached_payload()
                    fail("%s failed and an answer was given" % what)
                except server.ExportFailed:
                    pass
        finally:
            fail_on.clear()
        check(any(s["notes"] == what for s in load()["subjects"]),
              "%s failed: the next load does not show the database" % what)

    # -- concurrent loads --------------------------------------------------
    admin.execute("UPDATE lab.subject SET notes = 'many' WHERE subject_id = %s", (subject,))
    count, seen, gate = len(exports), [], threading.Event()

    def slow_fetch(query):
        if query == server.SQL:
            gate.wait(5)
        return counting_fetch(query)

    server.fetch_lab_data = slow_fetch
    threads = [threading.Thread(target=lambda: seen.append(server.cached_payload().raw()))
               for _ in range(6)]
    for t in threads:
        t.start()
    threading.Timer(0.5, gate.set).start()
    for t in threads:
        t.join(30)
    server.fetch_lab_data = counting_fetch
    check(len(seen) == 6 and len(set(seen)) == 1 and len(exports) == count + 1,
          "six loads at once did not share one export")

    # -- over HTTP ---------------------------------------------------------
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        url = "http://127.0.0.1:%d/api/data" % httpd.server_address[1]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for encoding in ("identity", "gzip", "gzip"):
            request = urllib.request.Request(url, headers={"Accept-Encoding": encoding})
            with opener.open(request, timeout=60) as response:
                body = response.read()
                check(int(response.headers["Content-Length"]) == len(body), "Content-Length")
                check(response.headers["Cache-Control"] == "no-store", "Cache-Control")
                if encoding == "gzip":
                    body = gzip.decompress(body)
            check(project(json.loads(body)) is not None, "the HTTP answer lacks the data")
    finally:
        httpd.shutdown()
        httpd.server_close()


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""End-to-end check of web/forms/server.py against a scratch database.

Run as a superuser (it creates three throw-away logins, and sets and resets
the database's default time zone) against a database
that has schema.sql and grants.sql applied and that this check may write to
(it commits rows; use a throw-away database):

    createdb lab_forms
    psql -X -q -d lab_forms -f design_docs/schema.sql -f design_docs/grants.sql
    PGDATABASE=lab_forms python tests/check_forms_server.py

Starts the server in this process on a free port with a temporary CSV root
and drives its HTTP API as a browser would: sign-in (its refusals, and a connection
closed without a reason), the request checks, publishing templates, putting them to use for a subject
in two projects, entries, a replay and a conflicting replay, a correction, a
note change and a withdrawal. After each change it compares the subject's
CSV with the file expected from the database, byte for byte, and it checks
what happens when the file is locked (as Excel locks it) and when someone
has edited it. It reads the plot's series (one field over the sessions
of a subject, the other subjects on the template, the mean) and compares
them with the entries it made. Last come the tags: a template's own, given
to every entry; the tags chosen for an entry, which must exist already; and
changing an entry's tags. Then the subject's baseline weight: its refusals,
a new value, a resend, a value cleared elsewhere and a retired variable.
Last, the latest weight on record that the subject's card compares with the
baseline: husbandry weights and the field a template marks as the body
weight. Along the way: a request that names another login than its
session's (two members at one browser), two exports of one subject at once
and --rebuild-csv beside the server, the CSV's default time zone, a
statement that times out (the member stays signed in) and a lost
connection, and the list of entries when there are more than it shows.
Last, text that a spreadsheet would run as a formula. Also what the page
needs while the server cannot be reached: the service worker (forms-sw.js,
its headers and the hashes the server writes into it) and the session every
answer states (login, seconds left: the idle limit, the maximum); an entry
made on another version of the template than its subject form's; and the
status file --rebuild-csv --status-dir leaves (caraslabdb-task-status/1),
on success, failure, an exception and a usage error. Exits non-zero on the
first problem.
"""
import csv
import decimal
import hashlib
import http.cookiejar
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
FORMS = os.path.join(HERE, "..", "web", "forms")
sys.path.insert(0, FORMS)

import psycopg  # noqa: E402
import psycopg.sql  # noqa: E402

import csv_export  # noqa: E402
import server  # noqa: E402

TZ = "America/New_York"


def fail(msg):
    sys.exit("check_forms_server: " + msg)


def check(ok, msg):
    if not ok:
        fail(msg)


tag = uuid.uuid4().hex[:8]
member, reader = "fc_member_" + tag, "fc_reader_" + tag
member2 = "fc_member2_" + tag
password = "pw-" + uuid.uuid4().hex
admin = psycopg.connect(autocommit=True)
admin.execute("SET TimeZone = '%s'" % TZ)


def sql(q, params=()):
    cur = admin.execute(q, params)
    return cur.fetchall() if cur.description else None


# --------------------------------------------------------------------------
# Fixtures: two projects, a subject, its weight, baseline and a tag; a member
# login mapped to a person, and a read-only login.
# --------------------------------------------------------------------------
sql("CREATE ROLE %s LOGIN PASSWORD '%s' IN ROLE lab_rw" % (member, password))
sql("CREATE ROLE %s LOGIN PASSWORD '%s' IN ROLE lab_ro" % (reader, password))
sql("CREATE ROLE %s LOGIN PASSWORD '%s' IN ROLE lab_rw" % (member2, password))
person = sql("INSERT INTO lab.person (full_name, db_login) VALUES (%s, %s) RETURNING person_id",
             ("Forms Checker " + tag, member))[0][0]
p1 = sql("INSERT INTO lab.project (name, description) VALUES (%s, 'first') RETURNING project_id",
         ("Forms check " + tag,))[0][0]
p2 = sql("INSERT INTO lab.project (name) VALUES (%s) RETURNING project_id",
         ("Forms/check: other " + tag,))[0][0]
subject = "FC-" + tag
sql("INSERT INTO lab.subject (subject_id, project_id, species_code, sex, strain, date_of_birth) "
    "VALUES (%s, %s, 'meriones_unguiculatus', 'F', 'wild type', '2026-01-02')", (subject, p1))
ev = sql("INSERT INTO lab.event (event_type, subject_id, occurred_at) "
         "VALUES ('husbandry', %s, '2026-11-13 08:00-05') RETURNING event_id", (subject,))[0][0]
sql("INSERT INTO lab.husbandry_event (event_id, measure, weight_g) VALUES (%s, 'weight', 61.5)",
    (ev,))
sql("SELECT lab.fn_set_variable('subject', %s, 'baseline weight', 70.0, p_units => 'g')",
    (subject,))
sql("SELECT lab.fn_tag('subject', %s, 'topic:forms_check')", (subject,))

csv_root = tempfile.mkdtemp(prefix="forms-check-")


# What api/session says to a browser with no session: where the page's help
# links lead is in it, so the sign-in has them.
signed_out = {"signed_in": False, "help_url": "https://github.com/dstolz/CarasLabDB/wiki"}

# --help-url: an https address, a relative path or nothing; anything else is refused.
for good in ("", "https://help.example/wiki", "https://help.example:8443/a/wiki/", "help", "/docs/wiki", "../wiki"):
    check(server.help_url_problem(good) is None, "--help-url %r was refused" % good)
for bad in ("http://help.example/wiki", "javascript:alert(1)", "file:///C:/wiki", "//help.example/wiki", "https://",
            "https:wiki", "https:///wiki", "https://help.example/w?x=1", "https://help.example/w#a", " help", "a b",
            'https://help.example/"', "https://h\\evil"):
    check(server.help_url_problem(bad) is not None, "--help-url %r was accepted" % bad)


def start(secure):
    app = server.App(csv_root, [], secure, 30.0, 12.0, TZ)
    httpd = server.make_server(app, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return app, httpd, "http://127.0.0.1:%d" % httpd.server_address[1]


app, httpd, base = start(False)
jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
# The login the "page" shows, which every POST names (X-CarasLab-Login).
signed_in_as = None


def call(method, path, body=None, headers=None, raw=None, client=opener, origin=None,
         login=None):
    """(status, decoded JSON or text, response headers). LOGIN is the login
    the request names (default: signed_in_as; "" names none)."""
    h = {"X-CarasLab-Forms": "1", "Origin": origin or base, "Content-Type": "application/json"}
    who = signed_in_as if login is None else login
    if who:
        h["X-CarasLab-Login"] = urllib.request.quote(who, safe="")
    if headers is not None:
        h = headers
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    req = urllib.request.Request(base + path, data=data, method=method, headers=h)
    try:
        with client.open(req, timeout=30) as resp:
            status, text, hdrs = resp.status, resp.read().decode("utf-8"), resp.headers
    except urllib.error.HTTPError as exc:
        status, text, hdrs = exc.code, exc.read().decode("utf-8"), exc.headers
    try:
        return status, json.loads(text), hdrs
    except ValueError:
        return status, text, hdrs


def ok(method, path, body=None):
    status, out, _ = call(method, path, body)
    check(status == 200, "%s %s answered %s: %r" % (method, path, status, out))
    return out


# --------------------------------------------------------------------------
# The page, sign-in and the request checks.
# --------------------------------------------------------------------------
status, page, hdrs = call("GET", "/", headers={})
check(status == 200 and "<title>" in page, "GET / did not serve the page")
check("default-src 'self'" in hdrs.get("Content-Security-Policy", "")
      and hdrs.get("X-Frame-Options") == "DENY", "the page lacks its security headers")
status, _, _ = call("GET", "/server.py", headers={})
check(status == 404, "a source file is served")
status, out, _ = call("GET", "/api/forms", headers={})
check(status == 401 and out.get("signed_out"), "an API read without a session is not 401")

status, out, _ = call("POST", "/api/login", {"login": member, "password": "wrong"})
check(status == 401, "a wrong password is not refused with 401: %s %r" % (status, out))


class Dropper:
    """Stands between the forms server and PostgreSQL and closes the first
    DROP connections of LOGIN with no answer, as a refused login can end on
    Windows; the others go through. SEEN counts LOGIN's connections."""

    def __init__(self, login):
        self.start, self.drop, self.seen = b"user\0" + login.encode() + b"\0", 0, 0
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self.run, daemon=True).start()

    # what the App uses as psycopg: every connection goes through this one
    def __getattr__(self, name):
        return getattr(psycopg, name)

    def connect(self, **params):
        return psycopg.connect(host="127.0.0.1", port=self.port, sslmode="disable", gssencmode="disable", **params)

    def run(self):
        while True:
            threading.Thread(target=self.relay, args=(self.sock.accept()[0],), daemon=True).start()

    def relay(self, client):
        first = client.recv(65536)
        if self.start in first:
            self.seen += 1
            if self.seen <= self.drop:
                client.close()
                return
        host, port = admin.info.host, admin.info.port
        if host.startswith("/"):
            db = socket.socket(socket.AF_UNIX)
            db.connect("%s/.s.PGSQL.%d" % (host, port))
        else:
            db = socket.create_connection((host, port))
        db.sendall(first)

        def copy(a, b):
            try:
                for chunk in iter(lambda: a.recv(65536), b""):
                    b.sendall(chunk)
                b.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        threading.Thread(target=copy, args=(db, client), daemon=True).start()
        copy(client, db)


# A connection closed without a reason is tried once more, and the second
# answer is the one told: never more tries, and one failed sign-in counted.
dropper = Dropper(member2)
app.psycopg = dropper
other = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
for drop, typed, want, seen, failures in ((0, "wrong", 401, 1, 1), (1, "wrong", 401, 2, 2), (9, "wrong", 503, 2, 2),
                                          (9, password, 503, 2, 2), (1, password, 200, 2, 0), (0, password, 200, 1, 0)):
    dropper.drop, dropper.seen = drop, 0
    status, out, _ = call("POST", "/api/login", {"login": member2, "password": typed}, client=other)
    what = "%d connections closed, %s password: " % (drop, "wrong" if typed == "wrong" else "right")
    check(status == want, what + "%s %r, not %s" % (status, out, want))
    check(dropper.seen == seen, what + "%d connections, not %d" % (dropper.seen, seen))
    check(app.sessions._failures.get(member2, (0,))[0] == failures, what + "the failures counted are %r" % app.sessions._failures)
status, out, _ = call("POST", "/api/logout", {}, client=other, login=member2)
check(status == 200, "the second member cannot sign out: %s %r" % (status, out))
app.psycopg = psycopg
status, out, _ = call("POST", "/api/login", {"login": member, "password": ""})
check(status == 400, "an empty password is not refused")
status, out, _ = call("POST", "/api/login", {"login": reader, "password": password})
check(status == 403 and "lab_rw" in out["error"], "a read-only login may sign in: %r" % out)
status, out, hdrs = call("POST", "/api/login", {"login": member, "password": password},
                         headers={"Content-Type": "application/json", "Origin": base})
check(status == 403, "a POST without X-CarasLab-Forms is accepted")
status, out, hdrs = call("POST", "/api/login", {"login": member, "password": password},
                         origin="https://elsewhere.example")
check(status == 403, "a POST from another origin is accepted")
status, out, hdrs = call("POST", "/api/login", {"login": member, "password": password})
check(status == 200 and out["login"] == member and str(out["person_id"]) == str(person),
      "the member cannot sign in: %s %r" % (status, out))
signed_in_as = member
cookie = hdrs.get("Set-Cookie", "")
check("HttpOnly" in cookie and "SameSite=Strict" in cookie and "Path=/" in cookie,
      "the session cookie lacks its flags: %s" % cookie)
check(password not in json.dumps(out), "the password is echoed")
status, out, _ = call("POST", "/api/login", raw=b'{"login": "x", "password": 1.5}')
check(status == 400 and "send values as text" in out["error"],
      "a JSON number with a fraction is not refused")
# A negative Content-Length is refused, not read as "until the client stops".
with socket.create_connection(httpd.server_address[:2], timeout=30) as sock:
    sock.sendall(b"POST /api/login HTTP/1.1\r\nHost: %s\r\nX-CarasLab-Forms: 1\r\n"
                 b"Content-Type: application/json\r\nContent-Length: -1\r\n"
                 b"Connection: close\r\n\r\n" % base[len("http://"):].encode()
                 + json.dumps({"login": member, "password": password}).encode())
    sock.shutdown(socket.SHUT_WR)
    reply = b""
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            break
        reply += chunk
check(reply.split(b"\r\n", 1)[0].split()[1:2] == [b"400"],
      "a negative Content-Length is not refused with 400: %r" % reply[:200])


# Signing in again ends the session the browser's cookie named: its
# connection is closed (not left open until its idle limit), but not under a
# request of it that is still running, which ends normally. A sign-in that
# fails leaves the session alone.
def jar_token(cookies):
    return next(c.value for c in cookies if c.name == app.cookie_name)


def member_backends():
    return sql("SELECT count(*) FROM pg_stat_activity WHERE usename = %s", (member,))[0][0]


def until(cond, seconds=10.0):
    end = time.monotonic() + seconds
    while not cond() and time.monotonic() < end:
        time.sleep(0.05)
    return cond()


check(member_backends() == 1, "one sign-in left %d connections" % member_backends())
old_token = jar_token(jar)
old_session = app.sessions.peek(old_token)
old_jar = http.cookiejar.CookieJar()
old_jar.set_cookie(next(c for c in jar if c.name == app.cookie_name))
old_client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(old_jar))
real_rows, in_read, release_read = app.rows, threading.Event(), threading.Event()


def held_rows(conn, q, params=()):
    if q is server.SQL_FORMS and conn is old_session.conn:
        in_read.set()
        release_read.wait(30)
    return real_rows(conn, q, params)


held = {}
app.rows = held_rows
try:
    reader_thread = threading.Thread(
        target=lambda: held.update(r=call("GET", "/api/forms", client=old_client)),
        name="old-session-read")
    reader_thread.start()
    check(in_read.wait(30), "the old session's read did not start")
    status, out, _ = call("POST", "/api/login", {"login": member, "password": "wrong"})
    check(status == 401 and app.sessions.peek(old_token) is old_session,
          "a failed sign-in ended the session: %s %r" % (status, out))
    status, out, _ = call("POST", "/api/login", {"login": reader, "password": password})
    check(status == 403 and app.sessions.peek(old_token) is old_session,
          "a refused sign-in ended the session: %s %r" % (status, out))
    status, out, _ = call("POST", "/api/login", {"login": member, "password": password})
    check(status == 200 and jar_token(jar) != old_token,
          "signing in again failed: %s %r" % (status, out))
    check(app.sessions.peek(old_token) is None and old_session.ended
          and not old_session.conn.closed,
          "the old session lives on, or its connection was closed under its running request")
finally:
    release_read.set()
    reader_thread.join(60)
    app.rows = real_rows
status, out, _ = held["r"]
check(status == 200 and "forms" in out, "the old session's running request failed: %s %r"
      % (status, out))
check(until(lambda: old_session.conn.closed and member_backends() == 1),
      "signing in again left %d connections of the login" % member_backends())
status, out, _ = call("GET", "/api/forms", client=old_client)
check(status == 401 and out.get("signed_out"), "the replaced session's cookie is accepted: %s %r"
      % (status, out))
status, out, _ = call("GET", "/api/session")
check(out.get("signed_in") and out.get("login") == member, "the new session is not signed in: %r"
      % out)

# Failed sign-ins pause a login, but only a burst of them: once the pause has
# passed since the last failure, the count starts again, so one wrong
# password per pause does not keep the member out. Old counts are dropped.
clock = [1000.0]
fstore = server.SessionStore(60.0, 3600.0)
fstore.clock = lambda: clock[0]
LIMIT, PAUSE = server.FAILED_LOGIN_LIMIT, server.FAILED_LOGIN_PAUSE
for _ in range(LIMIT):
    check(fstore.check_failures("fx"), "a sign-in was refused before the limit")
    fstore.record_failure("fx", True)
    clock[0] += 1.0
check(not fstore.check_failures("fx"), "the limit of failed sign-ins does not pause the login")
clock[0] += PAUSE
for i in range(2 * LIMIT):     # a trickle: one failure per pause
    check(fstore.check_failures("fx"), "after the pause, a sign-in is refused (%d)" % i)
    fstore.record_failure("fx", True)
    clock[0] += 1.0
    check(fstore.check_failures("fx"), "one failure after the pause paused the login again")
    clock[0] += PAUSE
for _ in range(LIMIT):          # a burst after the pause pauses it again
    fstore.record_failure("fx", True)
check(not fstore.check_failures("fx"), "a new burst of failures does not pause the login")
fstore.record_failure("fy", True)
clock[0] += PAUSE
fstore.record_failure("fz", True)
check(set(fstore._failures) == {"fz"}, "old failure counts are kept: %r" % fstore._failures)
fstore.record_failure("fz", False)
check(fstore._failures == {}, "a sign-in does not clear its failures")

# --------------------------------------------------------------------------
# What the page needs while the server cannot be reached: every answer
# states the browser's session (login, seconds left), and the service worker
# is served with the SHA-256 of each file it keeps.
# --------------------------------------------------------------------------
SLOGIN, SLEFT = server.SESSION_LOGIN_HEADER, server.SESSION_EXPIRES_HEADER
check(hdrs.get(SLOGIN) == member and 1790 <= int(hdrs.get(SLEFT, "-1")) <= 1800,
      "the sign-in does not state the session: %s %s" % (hdrs.get(SLOGIN), hdrs.get(SLEFT)))
status, out, hdrs = call("GET", "/api/session")
check(status == 200 and out["signed_in"] and out["idle_minutes"] == 30.0
      and out["max_hours"] == 12.0 and 1790 <= out["expires_in"] <= 1800
      and hdrs.get(SLOGIN) == member and 1790 <= int(hdrs[SLEFT]) <= 1800,
      "api/session does not say how the session ends: %r %s" % (out, dict(hdrs)))
anon = urllib.request.build_opener()
status, out, hdrs = call("GET", "/api/session", client=anon)
check(status == 200 and out == signed_out and SLOGIN not in hdrs and SLEFT not in hdrs,
      "an answer without a session states one: %r %s" % (out, dict(hdrs)))
status, out, hdrs = call("GET", "/api/forms", client=anon)
check(status == 401 and SLOGIN not in hdrs, "a 401 without a session states one")


def body_of(path):
    req = urllib.request.Request(base + path)
    with opener.open(req, timeout=30) as resp:      # with the session's cookie
        return resp.status, resp.read(), resp.headers


for path in ("/", "/forms.js", "/forms.css", "/forms-sw.js"):
    status, _, hdrs = body_of(path)
    check(status == 200 and "Set-Cookie" not in hdrs and SLOGIN not in hdrs
          and hdrs.get("Cache-Control") == "no-cache",
          "%s carries a cookie or a session, or may be cached: %s" % (path, dict(hdrs)))
status, sw, hdrs = body_of("/forms-sw.js")
csp = hdrs.get("Content-Security-Policy", "")
check(hdrs.get("Content-Type") == "text/javascript; charset=utf-8"
      and hdrs.get("X-Content-Type-Options") == "nosniff"
      and "worker-src 'self'" in csp and "script-src 'self'" in csp and "connect-src 'self'" in csp,
      "the service worker lacks its headers: %s" % dict(hdrs))
check("worker-src 'self'" in body_of("/")[2].get("Content-Security-Policy", ""),
      "the page's CSP does not allow its worker")


def worker_manifest(text):
    head = b"const MANIFEST = "
    check(text.count(head) == 1 and server.WORKER_MANIFEST_SLOT not in text,
          "the worker is served without its manifest written in")
    rest = text.split(head, 1)[1]
    # The line ends in ";\n" or, in a checkout with CRLF endings, ";\r\n";
    # the manifest's JSON (hex digests) has no ";" of its own.
    m = re.match(rb"(\{[^;]*\});\r?\n", rest)
    check(m is not None, "the worker's manifest line is not as written: %r" % rest[:200])
    return json.loads(m.group(1).decode("ascii"))


manifest = worker_manifest(sw)
check(set(manifest["files"]) == {"./", "forms.js", "forms.css"}
      and all(manifest["files"][k] == hashlib.sha256(body_of(p)[1]).hexdigest()
              for k, p in (("./", "/"), ("forms.js", "/forms.js"), ("forms.css", "/forms.css")))
      and manifest["files"]["./"] == hashlib.sha256(body_of("/forms.html")[1]).hexdigest(),
      "the worker's manifest is not the hashes of the files served: %r" % manifest)
check(worker_manifest(body_of("/forms-sw.js")[1]) == manifest, "the worker's version is not stable")
# A changed file changes the worker (so the browser installs it again).
copy_dir = tempfile.mkdtemp(prefix="forms-check-sw-")
for name in ("forms.html", "forms.js", "forms.css", "forms-sw.js"):
    shutil.copy(os.path.join(FORMS, name), copy_dir)
real_here, server.HERE = server.HERE, copy_dir
try:
    check(worker_manifest(body_of("/forms-sw.js")[1]) == manifest, "a copy of the files differs")
    with open(os.path.join(copy_dir, "forms.css"), "ab") as fh:
        fh.write(b"\n/* changed */\n")
    changed = worker_manifest(body_of("/forms-sw.js")[1])
    with open(os.path.join(copy_dir, "forms-sw.js"), "ab") as fh:
        fh.write(b"\n// changed\n")
    changed2 = worker_manifest(body_of("/forms-sw.js")[1])
finally:
    server.HERE = real_here
    shutil.rmtree(copy_dir, ignore_errors=True)
check(changed["version"] != manifest["version"]
      and changed["files"]["forms.css"] != manifest["files"]["forms.css"]
      and changed["files"]["forms.js"] == manifest["files"]["forms.js"]
      and changed2["version"] != changed["version"],
      "a changed file does not change the worker's version: %r %r" % (manifest, changed))

# The session's end is the earlier of its idle limit and its maximum, and a
# request that is not an API call does not count as a use.
short_app = server.App(None, [], False, 0.05, 12.0)          # idle 3 s
short_httpd = server.make_server(short_app, "127.0.0.1", 0)
threading.Thread(target=short_httpd.serve_forever, daemon=True).start()
short_base = "http://127.0.0.1:%d" % short_httpd.server_address[1]
short = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def short_call(method, path, body=None):
    req = urllib.request.Request(short_base + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"X-CarasLab-Forms": "1", "Origin": short_base,
                                          "Content-Type": "application/json",
                                          "X-CarasLab-Login": member})
    try:
        with short.open(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read()), resp.headers
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read()), exc.headers


try:
    status, out, hdrs = short_call("POST", "/api/login", {"login": member, "password": password})
    check(status == 200 and out["expires_in"] <= 3 and int(hdrs[SLEFT]) <= 3,
          "the idle limit is not the end stated: %r" % out)
    time.sleep(1.5)
    status, _, hdrs = short_call("GET", "/nothing-here")
    check(status == 404 and hdrs.get(SLOGIN) == member and int(hdrs[SLEFT]) <= 1,
          "a request that is no API call counted as a use: %s" % dict(hdrs))
    status, out, hdrs = short_call("GET", "/api/session")
    check(out["signed_in"] and out["expires_in"] >= 2, "a use did not restart the idle time: %r" % out)
    time.sleep(3.5)
    status, out, hdrs = short_call("GET", "/api/session")
    check(out == signed_out and SLOGIN not in hdrs,
          "an idle session lives on, or is still stated: %r %s" % (out, dict(hdrs)))
    max_app = server.App(None, [], False, 30.0, 0.005)          # at most 18 s
    short_app.sessions = max_app.sessions
    status, out, hdrs = short_call("POST", "/api/login", {"login": member, "password": password})
    check(status == 200 and out["expires_in"] <= 18 and out["max_hours"] == 0.005
          and int(hdrs[SLEFT]) <= 18, "the maximum age is not the end stated: %r" % out)
finally:
    short_httpd.shutdown()
    for s in list(short_app.sessions._sessions.values()):
        s.close()

# The Secure variant, as deployed behind HTTPS.
_, httpd2, base2 = start(True)
req = urllib.request.Request(base2 + "/api/login", method="POST",
                             data=json.dumps({"login": member, "password": password}).encode(),
                             headers={"X-CarasLab-Forms": "1", "Content-Type": "application/json"})
with urllib.request.urlopen(req, timeout=30) as resp:
    secure_cookie = resp.headers.get("Set-Cookie", "")
check(secure_cookie.startswith("__Host-caraslab-forms=") and "Secure" in secure_cookie,
      "the deployed cookie is not a Secure __Host- cookie: %s" % secure_cookie)
httpd2.shutdown()

# --------------------------------------------------------------------------
# Templates and subject forms.
# --------------------------------------------------------------------------
depth, side, ok_var, remark = ("fc depth " + tag, "fc side " + tag, "fc ok " + tag,
                               "fc remark " + tag)
form1 = "fc daily " + tag
definition = {"format": 1,
              "header": [{"item": "species"}, {"item": "latest_weight"},
                         {"variable": "baseline weight", "source": "subject"},
                         {"variable": depth, "source": "previous_entry"}],
              "sections": [{"title": "Recording", "fields": [
                  {"widget": "number", "variable": depth, "label": "Probe depth", "units": "um",
                   "required": True, "min": "0", "max": "6000", "show_previous": True},
                  {"widget": "choice", "variable": side,
                   "options": [{"value": "L", "label": "Left"}, {"value": "R", "label": "Right"}]},
                  {"widget": "yesno", "variable": ok_var, "required": True},
                  {"widget": "longtext", "variable": remark}]}]}
out = ok("POST", "/api/form/validate", {"definition": {"format": 1, "sections": []}})
check(out["problems"] and "at least one section" in out["problems"][0]["problem"],
      "validate does not report problems: %r" % out)
out = ok("POST", "/api/form/validate", {"definition": definition})
check(out["problems"] == [], "the template has problems: %r" % out)
out = ok("POST", "/api/form/publish", {"name": form1, "label": "FC daily", "definition": definition,
                                       "note": "first", "expect_version": 0})
check(out == {"name": form1, "version": 1, "is_new": True, "label_changed": False,
              "description_changed": False, "on_older_versions": 0}, "publish answered %r" % out)
out = ok("POST", "/api/form/publish", {"name": form1, "definition": definition, "expect_version": 1})
check(out["version"] == 1 and out["is_new"] is False, "a republish made a new version")
status, out, _ = call("POST", "/api/form/publish", {"name": form1, "definition": {"format": 1},
                                                    "expect_version": 1})
check(status == 422, "an invalid template is not refused with 422: %s %r" % (status, out))
form2 = "fc second " + tag
ok("POST", "/api/form/publish", {"name": form2, "expect_version": 0, "definition": {"format": 1, "sections": [
    {"fields": [{"widget": "text", "variable": side.replace("side", "booth")},
                {"widget": "number", "variable": depth, "units": "um"}]}]}})
forms = {f["name"]: f for f in ok("GET", "/api/forms")["forms"]}
check(forms[form1]["latest_version"] == 1 and forms[form1]["label"] == "FC daily",
      "the template list is wrong: %r" % forms.get(form1))
out = ok("GET", "/api/form?name=" + urllib.request.quote(form1))
check(out["version"] == 1 and out["definition"] == definition
      and out["variables"][depth]["units"] == "um",
      "the template does not come back as published: %r" % out)

found = ok("GET", "/api/subjects?q=" + subject)["subjects"]
check([s["subject_id"] for s in found] == [subject], "subject search: %r" % found)
sf1 = ok("POST", "/api/subject-form/add", {"subject_id": subject, "form_name": form1})
sf1 = sf1["subject_form_id"]
check(ok("POST", "/api/subject-form/add",
         {"subject_id": subject, "form_name": form1})["subject_form_id"] == sf1,
      "adding a template twice made a second subject form")
sf2 = ok("POST", "/api/subject-form/add", {"subject_id": subject, "form_name": form2})
sf2 = sf2["subject_form_id"]
sf3 = ok("POST", "/api/subject-form/add", {"subject_id": subject, "form_name": form1,
                                           "project_id": str(p2)})["subject_form_id"]
listed = ok("GET", "/api/subject?subject=" + subject)["subject_forms"]
check(sorted(str(f["subject_form_id"]) for f in listed) == sorted([sf1, sf2, sf3]),
      "the subject's forms are not listed: %r" % listed)

ctx = ok("GET", "/api/context?subject_form=" + sf1)
check(ctx["subject"]["species"] == "Mongolian gerbil" and ctx["subject"]["sex"] == "F"
      and ctx["subject"]["latest_weight_g"] == "61.5"
      and ctx["subject_variables"]["baseline weight"]["value"] == "70.0"
      and ctx["subject_variables"]["baseline weight"]["value_type"] == "number"
      and ctx["subject_tags"] == ["topic:forms_check"]
      and ctx["previous_entry"] is None and ctx["form"]["version"] == 1,
      "the subject context is wrong: %r" % {k: ctx[k] for k in ("subject", "subject_variables")})

# Each project's badge travels as the text the database stores, for the
# subject's own project and for the project of every subject form.
badges = dict(sql("SELECT project_id::text, svg FROM lab.project_badge "
                  "WHERE project_id IN (%s, %s)", (p1, p2)))
check(len(badges) == 2 and all(v.startswith("<svg ") for v in badges.values()),
      "the two projects have no badges: %r" % badges)
subject_json = ok("GET", "/api/subject?subject=" + subject)
check(subject_json["subject"]["project_badge"] == badges[str(subject_json["subject"]["project_id"])]
      and all(f["project_badge"] == badges[str(f["project_id"])] for f in subject_json["subject_forms"])
      and {str(f["project_id"]) for f in subject_json["subject_forms"]} == {str(p1), str(p2)},
      "api/subject does not give each project's badge as stored")
check(ctx["subject_form"]["project_badge"] == badges[str(ctx["subject_form"]["project_id"])]
      and ctx["subject"]["project_badge"] == badges[str(ctx["subject"]["project_id"])]
      and ok("GET", "/api/context?subject_form=" + sf3)["subject_form"]["project_badge"]
          == badges[str(p2)],
      "api/context does not give the project's badge as stored")

# --------------------------------------------------------------------------
# Entries and the CSV.
# --------------------------------------------------------------------------
def expected_csv(project_id):
    """The CSV built independently from the database (as the superuser)."""
    pname = sql("SELECT name FROM lab.project WHERE project_id = %s", (project_id,))[0][0]
    cols = sql("SELECT variable, units FROM lab.fn_subject_project_columns(%s, %s) "
               "ORDER BY column_no", (subject, project_id))
    rows = sql("""SELECT oa.entry_id, oa.event_id, oa.form_name, oa.form_version, oa.session_label,
                         oa.occurred_at, oa.recorded_at, p.full_name, oa.recorded_login,
                         oa.supersedes IS NOT NULL, oa.note, oa.field_values::text, oa.tags
                  FROM lab.observation_active oa LEFT JOIN lab.person p ON p.person_id = oa.recorded_by
                  WHERE oa.subject_id = %s AND oa.project_id = %s
                  ORDER BY oa.occurred_at, oa.entry_id""", (subject, project_id))
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(list(csv_export.META_COLUMNS) + [v if not u else "%s (%s)" % (v, u) for v, u in cols])
    for r in rows:
        vals = json.loads(r[11])
        w.writerow([str(r[0]), str(r[1]), subject, pname, r[2], str(r[3]), r[4],
                    r[5].isoformat(), r[6].isoformat(), r[7] or "", r[8] or "",
                    "yes" if r[9] else "no", r[10] or "",
                    "; ".join(t[4:] if t.startswith("tag:") else t for t in r[12])]
                   + [vals.get(v, "") for v, _ in cols])
    rel = "%s/%s.csv" % (csv_export.sanitize_component(pname), csv_export.sanitize_component(subject))
    return rel, b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")


def check_csv(project_id, what, timeout=15):
    """The project's CSV is what the database says. The server writes it
    after it has answered (a background writer), so it is waited for."""
    rel, want = expected_csv(project_id)
    path = os.path.join(csv_root, *rel.split("/"))
    end = time.monotonic() + timeout
    got = None
    while got != want and time.monotonic() < end:
        time.sleep(0.02 if got is None else 0.1)
        try:
            with open(path, "rb") as fh:
                got = fh.read()
        except OSError:      # not there yet; on Windows, being replaced
            pass
    check(got is not None, "%s: %s was not written" % (what, rel))
    check(got == want, "%s: %s differs from the database:\n%s\n--- expected ---\n%s"
          % (what, rel, got.decode("utf-8", "replace"), want.decode("utf-8")))
    return rel, got


def wait_for(fn, what, timeout=15):
    end = time.monotonic() + timeout
    while not fn() and time.monotonic() < end:
        time.sleep(0.02)
    check(fn(), what)


e1, e2, e3, e4 = (str(uuid.uuid4()) for _ in range(4))
entry1 = {"event_id": e1, "subject_form_id": sf1, "occurred_at": "2026-11-14T14:30:00.000Z",
          "session_label": "2026-11-14 09:30",
          "values": {depth: "1350.50", side: "L", ok_var: "yes", remark: "two\nlines, \"quoted\""},
          "note": "Bright and alert.", "entered_at": "2026-11-14T14:31:00.000Z"}
out = ok("POST", "/api/entry/submit", entry1)
check(out["outcome"] == "inserted" and out["csv"]["status"] == "queued",
      "the entry was not stored and its CSV queued: %r" % out)
rel1, _ = check_csv(p1, "after the first entry")
check(rel1 == "Forms check %s/%s.csv" % (tag, subject), "unexpected CSV path %s" % rel1)
check(sql("SELECT recorded_login, recorded_by, attributes->>'client', attributes->>'entered_at' "
          "FROM lab.event WHERE event_id = %s", (e1,))[0]
      == (member, person, "caraslabdb-forms", "2026-11-14T14:31:00.000Z"),
      "the entry does not carry the member's login and person")
check(sql("SELECT value_num::text FROM lab.variable_value WHERE event_id = %s AND variable = %s",
          (e1, depth))[0][0] == "1350.50", "the number was not stored as typed")


def note_id(event_id):
    """The newest row of the entry's note (what a change of it must name), or None."""
    return sql("SELECT max(value_id) FROM lab.variable_value WHERE event_id = %s "
               "AND variable = 'entry note'", (event_id,))[0][0]


def note_log(event_id):
    """Every row of the entry's note, oldest first: (op, text, login)."""
    return sql("SELECT op, value_text, set_login FROM lab.variable_value WHERE event_id = %s "
               "AND variable = 'entry note' ORDER BY value_id", (event_id,))


def stored(event_id):
    return bool(sql("SELECT 1 FROM lab.event WHERE event_id = %s", (event_id,)))


# Every POST names the login the page shows. One that names none, or another
# login than its session's, is refused and does nothing; the session stays
# (in a browser it is another tab's).
lone = dict(entry1, event_id=str(uuid.uuid4()), session_label="not as " + tag)
for who, what in (("", "no login"), (member2, "another login")):
    status, out, hdrs = call("POST", "/api/entry/submit", lone, login=who)
    check(status == 401 and out.get("signed_out") and "Set-Cookie" not in hdrs,
          "a write naming %s is not refused with 401: %s %r" % (what, status, out))
check(not stored(lone["event_id"]), "a write naming another login was stored")
check(ok("GET", "/api/session")["login"] == member, "a refused write ended the session")
# Two members at one browser: B signs in (the browser's one cookie is now
# B's) while A's page is still open. What A's page sends, naming A, is
# refused, and nothing is recorded under B; B's own page works.
status, out, _ = call("POST", "/api/login", {"login": member2, "password": password})
check(status == 200 and out["login"] == member2, "the second member cannot sign in: %r" % out)
status, out, hdrs = call("POST", "/api/entry/submit", lone, login=member)
check(status == 401 and out.get("signed_out") and "another login" in out["error"]
      and not stored(lone["event_id"]),
      "a write from the first member's page was made as the second: %s %r" % (status, out))
# ...and the answer states the browser's session as it is: the second's, so
# that the first member's page does not take it for its own.
check(hdrs.get(SLOGIN) == member2, "the refusal does not state the browser's session: %s"
      % dict(hdrs))
status, out, _ = call("POST", "/api/entry/check", {"form_name": form1, "form_version": 1,
                                                   "values": {depth: "1", ok_var: "yes"}},
                      login=member2)
check(status == 200 and out["problems"] == [], "the second member's own page is refused: %r" % out)
status, out, _ = call("POST", "/api/login", {"login": member, "password": password})
check(status == 200 and out["login"] == member, "the member cannot sign in again: %r" % out)

# The same entry again (a replay after a lost reply) is "existing"; changed, a conflict.
out = ok("POST", "/api/entry/submit", entry1)
check(out["outcome"] == "existing", "a replay is not 'existing': %r" % out)
status, out, _ = call("POST", "/api/entry/submit", dict(entry1, values={depth: "1351", ok_var: "yes"}))
check(status == 409 and out["code"] == "CLB01", "a changed replay is not a 409 conflict: %r" % out)
status, out, _ = call("POST", "/api/entry/submit",
                      dict(entry1, event_id=str(uuid.uuid4()), values={depth: 1350, ok_var: "yes"}))
check(status == 422 and any("must be sent as text" in p["problem"] for p in out["problems"]),
      "a JSON number value is not refused: %s %r" % (status, out))
status, out, _ = call("POST", "/api/entry/submit",
                      dict(entry1, event_id=str(uuid.uuid4()), values={depth: "1.35e3", ok_var: ""}))
check(status == 422 and {p["field"] for p in out["problems"]} == {depth, ok_var},
      "bad values are not reported field by field: %r" % out)
status, out, _ = call("POST", "/api/entry/submit",
                      dict(entry1, event_id=str(uuid.uuid4()), occurred_at="2026-11-14T09:30"))
check(status == 400 and "UTC offset" in out["error"], "an unzoned time is accepted")
# A date alone would be midnight in the session's zone; seven decimals of a
# second would be rounded to six.
for when in ("2026-11-24", "2026-11-14T14:30:00.1234567Z"):
    eid = str(uuid.uuid4())
    status, out, _ = call("POST", "/api/entry/submit", dict(entry1, event_id=eid, occurred_at=when))
    check(status == 400 and "UTC offset" in out["error"] and not stored(eid),
          "the session time %r is accepted: %s %r" % (when, status, out))
status, out, _ = call("POST", "/api/entry/check",
                      {"form_name": form1, "form_version": 1, "values": {depth: "-1"}})
check(status == 200 and {p["field"] for p in out["problems"]} == {depth, ok_var},
      "entry/check: %r" % out)

# A second entry, the first corrected, the note changed, the second withdrawn.
ok("POST", "/api/entry/submit", {"event_id": e2, "subject_form_id": sf1,
                                 "occurred_at": "2026-11-15T14:30:00Z", "session_label": "day 2",
                                 "values": {depth: "1400", ok_var: "no"}})
check_csv(p1, "after the second entry")
out = ok("POST", "/api/entry/submit", dict(entry1, event_id=e3, supersedes=e1,
                                           expect_note_value_id=note_id(e1), values={depth: "1375", ok_var: "yes", remark: ""}))
check(out["outcome"] == "inserted", "the correction failed: %r" % out)
rel1, got = check_csv(p1, "after the correction")
rows = list(csv.DictReader(io.StringIO(got.decode("utf-8-sig"))))
check([(r["Entry ID"], r["Event ID"], r["Corrected"]) for r in rows]
      == [(e1, e3, "yes"), (e2, e2, "no")], "the corrected row is not the current version")
out = ok("POST", "/api/entry/note", {"event_id": e3, "note": "Bright; ate well.",
                                     "expect_value_id": note_id(e3)})
check(out["outcome"] == "set" and out["csv"]["status"] == "queued"
      and out["note_value_id"] == note_id(e3), "note change: %r" % out)
check_csv(p1, "after the note change")
out = ok("POST", "/api/entry/note", {"event_id": e3, "note": "Bright; ate well.",
                                     "expect_value_id": note_id(e3)})
check(out["outcome"] == "unchanged", "the same note again wrote something")
hist = ok("GET", "/api/note-history?event_id=" + e1)["history"]
check([h["value_text"] for h in hist] == ["Bright and alert.", "Bright; ate well."],
      "the note history is wrong: %r" % hist)
# (whatever note it names: that the entry was corrected is the reason given)
for named in (note_id(e1), None, 1):
    status, out, _ = call("POST", "/api/entry/note", {"event_id": e1, "note": "late",
                                                      "expect_value_id": named})
    check(status == 422 and "corrected" in out["error"],
          "the note of a corrected entry changed: %s %r" % (status, out))
ok("POST", "/api/entry/withdraw", {"event_id": e2, "reason": "entered on the wrong subject"})
rel1, got = check_csv(p1, "after the withdrawal")
check(e2 not in got.decode("utf-8"), "the withdrawn entry is still in the CSV")
entries = ok("GET", "/api/entries?subject_form=" + sf1)["entries"]
check([str(e["event_id"]) for e in entries] == [e3] and entries[0]["note"] == "Bright; ate well.",
      "the entry list is wrong: %r" % entries)

# A second template in the same project shares the subject's CSV; the other
# project has its own (with a project name that has to be made file-safe).
ok("POST", "/api/entry/submit", {"event_id": e4, "subject_form_id": sf2,
                                 "occurred_at": "2026-11-16T14:30:00Z", "session_label": "day 3",
                                 "values": {side.replace("side", "booth"): "B2", depth: "1500"}})
rel1, got = check_csv(p1, "after an entry on the second template")
header = got.decode("utf-8-sig").splitlines()[0]
check(header.endswith(",%s (um),%s,%s,%s,%s" % (depth, side, ok_var, remark,
                                                side.replace("side", "booth"))),
      "the shared CSV's columns are not the union, in order: %s" % header)
ok("POST", "/api/entry/submit", {"event_id": str(uuid.uuid4()), "subject_form_id": sf3,
                                 "occurred_at": "2026-11-16T15:30:00Z", "session_label": "p2",
                                 "values": {depth: "10", ok_var: "yes"}})
rel2, _ = check_csv(p2, "the second project's CSV")
check(rel2.startswith("Forms_check_ other %s~" % tag), "unsafe project name not sanitised: %s" % rel2)

# --------------------------------------------------------------------------
# A locked file (Excel), an edited file, the rebuild.
# --------------------------------------------------------------------------
real_write = csv_export._atomic_write


def locked(path, data):
    if path.endswith(".csv"):
        raise PermissionError(13, "The process cannot access the file")
    return real_write(path, data)


csv_export._atomic_write = locked
try:
    out = ok("POST", "/api/entry/note", {"event_id": e3, "note": "While the file was open.",
                                         "expect_value_id": note_id(e3)})
    check(out["outcome"] == "set" and out["csv"]["status"] == "queued",
          "a locked CSV did not leave the change stored and the file queued: %r" % out)
    wait_for(lambda: app.csv_problem(subject, p1), "the locked file is not reported")
    check((subject, str(p1)) in app.pending_csv(), "the locked file is not queued for a retry")
    # the page learns of it: in the form's context, and with the next change
    seen = ok("GET", "/api/context?subject_form=" + sf1)["csv"]
    check(seen and seen["status"] == "pending" and "could not be written" in seen["message"],
          "api/context does not say that the CSV file could not be written: %r" % seen)
    out = ok("POST", "/api/entry/note", {"event_id": e3, "note": "While the file was open, 2.",
                                         "expect_value_id": note_id(e3)})
    check(out["csv"]["status"] == "pending" and "could not be written" in out["csv"]["message"],
          "a change after a failed CSV write does not say so: %r" % out)
finally:
    csv_export._atomic_write = real_write
app.retry_pending()
wait_for(lambda: (subject, str(p1)) not in app.pending_csv(), "the retry did not clear the queue")
check_csv(p1, "after the retry")
check(ok("GET", "/api/context?subject_form=" + sf1)["csv"] is None,
      "a CSV file that is up to date is reported")

# The CSV folder does not answer (its lock is held, as by a slow share): a
# save is answered at once, so is another request of the same member and
# another member's save, and the files are written once the lock is free.
jar3 = http.cookiejar.CookieJar()
opener3 = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar3))
status, out, _ = call("POST", "/api/login", {"login": member2, "password": password}, client=opener3)
check(status == 200, "the second member cannot sign in: %r" % out)
stalled = [str(uuid.uuid4()) for _ in range(3)]
took = []


def timed(client, who, method, path, body=None):
    t0 = time.monotonic()
    status, out, _ = call(method, path, body, client=client, login=who)
    took.append(time.monotonic() - t0)
    check(status == 200, "%s %s with the CSV folder stalled: %s %r" % (method, path, status, out))
    return out


with csv_export.root_lock(csv_root):
    held_since = time.monotonic()
    for i, (client, who) in enumerate(((opener, member), (opener3, member2), (opener, member))):
        out = timed(client, who, "POST", "/api/entry/submit", {
            "event_id": stalled[i], "subject_form_id": sf2, "session_label": "stalled %d" % i,
            "occurred_at": "2026-11-16T18:0%d:00Z" % i, "values": {depth: "15%d0" % i}})
        check(out["csv"]["status"] == "queued" and stored(stalled[i]),
              "a save with the CSV folder stalled: %r" % out)
        timed(client, who, "GET", "/api/projects")
    check(max(took) < 1.0, "a request waited for the CSV folder: %r s" % took)
    check(len([k for k in app.pending_csv() if k == (subject, str(p1))]) == 1
          and app.csv_problem(subject, p1) is None, "the queued file: %r" % app.pending_csv())
    # held long enough, it is a problem to report
    with app._csv_wake:
        app._pending[(subject, str(p1))]["since"] -= server.CSV_RETRY_SECONDS
    check("waited" in app.csv_problem(subject, p1)["message"], "a CSV file that waits is not reported")
    time.sleep(max(0.0, 3.0 - (time.monotonic() - held_since)))
rel1, got = check_csv(p1, "after the CSV folder answered again")
check(all(eid in got.decode("utf-8") for eid in stalled), "a stalled save is not in the CSV")
for eid in stalled:
    ok("POST", "/api/entry/withdraw", {"event_id": eid, "reason": "only for this check"})
check_csv(p1, "after the stalled entries were withdrawn")

# What was queued when a server stopped: the next one looks at every file
# when it starts, and writes the one that is behind.
sql("SELECT lab.fn_set_entry_note(%s::uuid, 'Written past the server.')", (e3,))
app2 = server.App(csv_root, [], False, 30.0, 12.0, TZ)
app2.catch_up_csv()
check_csv(p1, "after another server started")
app2.queue_csv(subject, p1)
app2.stop()
check(not app2.pending_csv() and not app2._csv_thread.is_alive(),
      "the CSV writer did not finish what was queued: %r" % app2.pending_csv())
# Without a login of its own the server writes no file, and says so.
app2 = server.App(csv_root, [], False, 30.0, 12.0, TZ, service_login=False)
check(app2.queue_csv(subject, p1)["status"] == "queued", "queue_csv without a login")
wait_for(lambda: app2.csv_problem(subject, p1), "a server without a login of its own says nothing")
app2.stop()

path1 = os.path.join(csv_root, *rel1.split("/"))
with open(path1, "ab") as fh:
    fh.write(b"typed in by hand\r\n")
ok("POST", "/api/entry/note", {"event_id": e3, "note": "After the hand edit.",
                               "expect_value_id": note_id(e3)})
check_csv(p1, "after a hand-edited file")
aside = [n for n in os.listdir(os.path.dirname(path1)) if ".edited-" in n]
check(len(aside) == 1, "the hand-edited file was not set aside: %r" % os.listdir(os.path.dirname(path1)))
with open(os.path.join(os.path.dirname(path1), aside[0]), "rb") as fh:
    check(fh.read().endswith(b"typed in by hand\r\n"), "the set-aside file lost the hand edit")

env = dict(os.environ)
proc = subprocess.run([sys.executable, os.path.join(FORMS, "server.py"), "--csv-root", csv_root,
                       "--csv-time-zone", TZ, "--rebuild-csv"],
                      capture_output=True, text=True, env=env)
check(proc.returncode == 0 and "unchanged" in proc.stdout and "written" not in proc.stdout,
      "--rebuild-csv rewrote up-to-date files or failed: %s%s" % (proc.stdout, proc.stderr))

# --status-dir: the rebuild leaves its status file (caraslabdb-task-status/1)
# whatever the outcome, written atomically; one it cannot write is a warning
# and changes no exit code.
status_dir = tempfile.mkdtemp(prefix="forms-check-status-")
status_file = os.path.join(status_dir, "forms_csv_rebuild.json")
STAMP = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}\+00:00"


def rebuild(*extra, environ=None, root=csv_root):
    args = [sys.executable, os.path.join(FORMS, "server.py")]
    if root is not None:
        args += ["--csv-root", root]
    return subprocess.run(args + ["--csv-time-zone", TZ, "--rebuild-csv"] + list(extra),
                          capture_output=True, text=True, env=environ or env, timeout=300)


def task_status(proc, code, what):
    check(proc.returncode == code, "%s: exit %s, not %s: %s%s"
          % (what, proc.returncode, code, proc.stdout, proc.stderr))
    with open(status_file, encoding="utf-8") as fh:
        doc = json.load(fh)
    check(list(doc) == ["format", "task", "host", "started_at", "finished_at", "exit_code", "ok",
                        "summary", "stale_after_hours"]
          and doc["format"] == "caraslabdb-task-status/1" and doc["task"] == "forms_csv_rebuild"
          and doc["host"] == socket.gethostname()
          and re.fullmatch(STAMP, doc["started_at"]) and re.fullmatch(STAMP, doc["finished_at"])
          and doc["started_at"] <= doc["finished_at"]
          and type(doc["exit_code"]) is int and doc["exit_code"] == code
          and doc["ok"] is (code == 0) and isinstance(doc["summary"], str)
          and "\n" not in doc["summary"] and 0 < len(doc["summary"]) <= 500
          and type(doc["stale_after_hours"]) is int,
          "%s: the status file is not as the contract says: %r" % (what, doc))
    check(os.listdir(status_dir) == ["forms_csv_rebuild.json"],
          "%s: the status file was not written atomically: %r" % (what, os.listdir(status_dir)))
    return doc


doc = task_status(rebuild("--status-dir", status_dir), 0, "a rebuild")
check(doc["stale_after_hours"] == 26 and "0 written" in doc["summary"]
      and "unchanged" in doc["summary"] and "renamed aside" in doc["summary"]
      and "locked" in doc["summary"], "the rebuild's summary or staleness: %r" % doc)
doc = task_status(rebuild("--status-dir", status_dir, "--status-stale-hours", "5"), 0,
                  "a rebuild with --status-stale-hours")
check(doc["stale_after_hours"] == 5, "--status-stale-hours is not written: %r" % doc)
os.remove(status_file)
for bad in ("0", "-3", "2.5", "x"):
    proc = rebuild("--status-dir", status_dir, "--status-stale-hours", bad)
    check(proc.returncode == 2 and not os.path.exists(status_file),
          "--status-stale-hours %s is accepted: %s%s" % (bad, proc.stdout, proc.stderr))
no_db = dict(env, PGHOST=os.path.join(status_dir, "no-such-socket-dir"), PGPORT="1")
doc = task_status(rebuild("--status-dir", status_dir, environ=no_db), 1, "no database")
check("cannot connect" in doc["summary"], "the failed connection's summary: %r" % doc)
a_file = os.path.join(status_dir, "..", os.path.basename(status_dir) + ".not-a-folder")
with open(a_file, "w") as fh:
    fh.write("x")
try:
    doc = task_status(rebuild("--status-dir", status_dir, root=a_file), 1, "an exception")
finally:
    os.remove(a_file)
check(doc["summary"].startswith("failed: FileExistsError"), "the exception's summary: %r" % doc)
doc = task_status(rebuild("--status-dir", status_dir, "--no-csv", root=None), 2, "a usage error")
check("command line" in doc["summary"], "the usage error's summary: %r" % doc)
proc = rebuild("--status-dir", os.path.join(status_dir, "missing"))
check(proc.returncode == 0 and "could not write the status file" in proc.stderr
      and os.listdir(status_dir) == ["forms_csv_rebuild.json"],
      "a status file that cannot be written changed the outcome: %s %s" % (proc.returncode,
                                                                          proc.stderr))
proc = subprocess.run([sys.executable, os.path.join(FORMS, "server.py"), "--csv-root", csv_root,
                       "--status-dir", status_dir], capture_output=True, text=True, timeout=60)
check(proc.returncode == 2 and "--rebuild-csv" in proc.stderr,
      "--status-dir without --rebuild-csv is accepted: %s" % proc.stderr)
shutil.rmtree(status_dir, ignore_errors=True)

# Two exports of one subject at once (two members saving): the first has
# read the database, an entry is stored, and the second export starts. The
# one that read last writes last, so the file is not left without the entry.
real_read = csv_export.read_subject_project
first_read, release_first = threading.Event(), threading.Event()


def slow_read(*args, **kwargs):
    out = real_read(*args, **kwargs)
    if threading.current_thread().name == "export-1":
        first_read.set()
        release_first.wait(30)
    return out


def export_in_thread(name, results):
    def run():
        conn = psycopg.connect(autocommit=True)
        try:
            results[name] = csv_export.export_subject(conn, csv_root, subject, p1, TZ)
        finally:
            conn.close()
    t = threading.Thread(target=run, name=name)
    t.start()
    return t


race, results = str(uuid.uuid4()), {}
csv_export.read_subject_project = slow_read
try:
    t1 = export_in_thread("export-1", results)
    check(first_read.wait(30), "the first export did not read the database")
    sql("SELECT lab.fn_record_observation(%s::uuid, %s::uuid, '2026-11-16T20:00:00Z', %s::text, "
        "%s::jsonb, NULL::text)", (race, sf2, "race " + tag, json.dumps({depth: "1600"})))
    t2 = export_in_thread("export-2", results)
    t2.join(1.5)          # without the lock, the second export is done by now
    release_first.set()
    t1.join(60)
    t2.join(60)
finally:
    csv_export.read_subject_project = real_read
    release_first.set()
check(results.get("export-1", {}).get("status") in ("written", "unchanged")
      and results.get("export-2", {}).get("status") == "written",
      "the two exports at once did not both write: %r" % results)
rel1, got = check_csv(p1, "after two exports at once")
check(race in got.decode("utf-8"), "the entry stored between two exports is not in the CSV")

# --rebuild-csv, another process, waits while the server holds the CSV root's
# lock, and then finds every file up to date.
started = sql("SELECT clock_timestamp()")[0][0]
with csv_export.root_lock(csv_root):
    proc = subprocess.Popen([sys.executable, os.path.join(FORMS, "server.py"), "--csv-root",
                             csv_root, "--csv-time-zone", TZ, "--rebuild-csv"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    for _ in range(300):    # until it is connected and has listed the subjects
        if sql("SELECT count(*) FROM pg_stat_activity WHERE application_name = "
               "'caraslabdb-forms-csv' AND backend_start > %s AND state = 'idle'",
               (started,))[0][0] or proc.poll() is not None:
            break
        time.sleep(0.1)
    time.sleep(1.0)
    waited = proc.poll() is None
out, err = proc.communicate(timeout=120)
check(waited, "--rebuild-csv did not wait for the server's lock on the CSV root: %s%s" % (out, err))
check(proc.returncode == 0 and "unchanged" in out and "written" not in out,
      "--rebuild-csv after the lock rewrote up-to-date files or failed: %s%s" % (out, err))
check(os.path.exists(os.path.join(csv_root, csv_export.LOCK_FILE))
      and csv_export.LOCK_FILE not in json.dumps(csv_export.load_manifest(csv_root)),
      "the lock file is missing, or is in the manifest")

# Without --csv-time-zone the CSV's times are in the zone the database gives
# the login (here the database's own setting), not in the UTC the server's
# sessions answer the page in.
dbname = sql("SELECT current_database()")[0][0]
tz_roots = [tempfile.mkdtemp(prefix="forms-check-tz-") for _ in range(2)]
admin.execute(psycopg.sql.SQL("ALTER DATABASE {} SET TimeZone = 'Asia/Kolkata'").format(
    psycopg.sql.Identifier(dbname)))
try:
    proc = subprocess.run([sys.executable, os.path.join(FORMS, "server.py"), "--csv-root",
                           tz_roots[0], "--rebuild-csv"], capture_output=True, text=True, env=env)
    mconn = app.connect_member(member, password)
    try:
        member_zone = mconn.execute("SHOW TimeZone").fetchone()[0]
        member_out = csv_export.export_subject(mconn, tz_roots[1], subject, p1)
    finally:
        mconn.close()
finally:
    admin.execute(psycopg.sql.SQL("ALTER DATABASE {} RESET TimeZone").format(
        psycopg.sql.Identifier(dbname)))
check(proc.returncode == 0 and member_out["status"] == "written" and member_zone == "UTC",
      "the CSV with the database's zone failed: %s%s %r %s" % (proc.stdout, proc.stderr,
                                                              member_out, member_zone))
for root in tz_roots:
    with open(os.path.join(root, *rel1.split("/")), "rb") as fh:
        rows = list(csv.DictReader(io.StringIO(fh.read().decode("utf-8-sig"))))
    check(rows and all(r["Session time"].endswith("+05:30") and r["Recorded at"].endswith("+05:30")
                       for r in rows),
          "the CSV's default zone is not the database's: %r" % [r["Session time"] for r in rows])
    shutil.rmtree(root, ignore_errors=True)

# A statement that does not finish (a lock held elsewhere, past the
# statement timeout) is refused as one to try again; the member stays
# signed in. Only a lost connection signs out.
jar2 = http.cookiejar.CookieJar()
opener2 = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar2))
before = {id(s) for s in app.sessions._sessions.values()}
saved_timeout, server.STATEMENT_TIMEOUT_MS = server.STATEMENT_TIMEOUT_MS, 1000
try:
    status, out, _ = call("POST", "/api/login", {"login": member, "password": password},
                          client=opener2)
finally:
    server.STATEMENT_TIMEOUT_MS = saved_timeout
check(status == 200, "a second sign-in failed: %r" % out)
session2 = [s for s in app.sessions._sessions.values() if id(s) not in before][0]
blocker = psycopg.connect()
try:
    blocker.execute("SELECT 1 FROM lab.subject_form WHERE subject_form_id = %s FOR UPDATE", (sf1,))
    status, out, hdrs = call("POST", "/api/subject-form/update",
                             {"subject_form_id": sf1, "retired": False}, client=opener2)
finally:
    blocker.rollback()
    blocker.close()
check(status == 503 and not out.get("signed_out") and "Set-Cookie" not in hdrs
      and out.get("code") == "57014",
      "a statement timeout is not a 503 to try again: %s %r %s" % (status, out, hdrs))
check(call("GET", "/api/session", client=opener2)[1].get("signed_in"),
      "a statement timeout signed the member out")
status, out, _ = call("POST", "/api/subject-form/update",
                      {"subject_form_id": sf1, "retired": False}, client=opener2)
check(status == 200, "the request tried again failed: %s %r" % (status, out))
sql("SELECT pg_terminate_backend(%s)", (session2.conn.info.backend_pid,))
status, out, hdrs = call("POST", "/api/subject-form/update",
                         {"subject_form_id": sf1, "retired": False}, client=opener2)
check(status == 503 and out.get("signed_out") and "Max-Age=0" in hdrs.get("Set-Cookie", ""),
      "a lost connection does not sign the member out: %s %r" % (status, out))
check(not call("GET", "/api/session", client=opener2)[1].get("signed_in"),
      "the session of a lost connection lives on")

# Sanitising names for Windows.
for raw, want in [("ok name", "ok name"), ("G-0421", "G-0421")]:
    check(csv_export.sanitize_component(raw) == want, "sanitize %r" % raw)
for raw, prefix in [("CON", "_CON~"), ("nul.txt", "_nul.txt~"), ("a/b", "a_b~"), ("end. ", "end~"),
                    ("x" * 100, "x" * 80 + "~"), ("G\u00e9rard", "G_rard~"), ("a\u00a0b", "a_b~"),
                    ("e\u0301", "e_~"), ("a\x7fb", "a_b~")]:
    got = csv_export.sanitize_component(raw)
    check(got.startswith(prefix) and len(got) == len(prefix) + 8, "sanitize %r gave %r" % (raw, got))
# No name it gives ends in a period or a space, whatever it is made from:
# Windows opens "REV-1." as "REV-1", and the database's path CHECKs refuse it.
for raw in ["REV-1.", "REV-1 ", "REV-1. .", " . ", ".", "..", "...", " ", "", "a.", "a .", ". a",
            "x" * 79 + ". " + "y" * 20, "x" * 79 + "." * 30, "." * 100 + "x", " " * 100 + "x",
            "x" * 80 + ".", "COM1" + " " * 90 + "x", "COM1.", "con .", "a\u00a0", "a\u00a0.",
            "\u3002", "a\t", "a\n.", "x" * 78 + "\u00e9. z"]:
    got = csv_export.sanitize_component(raw)
    check(got and got[-1] not in ". " and got[0] != " " and len(got) <= csv_export.MAX_COMPONENT + 9
          and all(" " <= c <= "~" and c not in '<>:"/\\|?*' for c in got)
          and not csv_export._WINDOWS_RESERVED.match(got),
          "sanitize %r gave %r, not a name Windows keeps as written" % (raw, got))
check(csv_export.sanitize_component("REV-1.") != csv_export.sanitize_component("REV-1")
      and csv_export.sanitize_component("REV-1 ") != csv_export.sanitize_component("REV-1."),
      "names that differ only in a trailing period or space sanitise to one")
check(csv_export.sanitize_component("a/b") != csv_export.sanitize_component("a\\b"),
      "two names sanitise to one")
check(csv_export.sanitize_component("\u00e9") != csv_export.sanitize_component("e\u0301"),
      "the two spellings of one accented name sanitise to one")
check(all(" " <= c <= "~" for c in csv_export.relative_path("Proj\u00e9t", "G\u00fcnter")),
      "a CSV path outside printable ASCII")

# --------------------------------------------------------------------------
# The plot: one field over the sessions of a subject, the other subjects on
# the same template, and the mean per session number.
# --------------------------------------------------------------------------
def series(subject_form, variable, compare=None):
    path = "/api/series?subject_form=%s&variable=%s" % (subject_form,
                                                        urllib.request.quote(variable))
    return call("GET", path + ("&compare=" + compare if compare else ""))


def points(one):
    return [(pt["session_no"], pt["value"]) for pt in one["points"]]


plot = ok("GET", "/api/context?subject_form=" + sf1)["plot"]
check([(f["variable"], f["kind"]) for f in plot["fields"]]
      == [(depth, "number"), (side, "category"), (ok_var, "category"), (remark, None)]
      and plot["fields"][0]["units"] == "um" and plot["fields"][0]["label"] == "Probe depth"
      and [o["value"] for o in plot["fields"][2]["options"]] == ["yes", "no"]
      and plot["n_projects"] == 2, "the plot's fields are wrong: %r" % plot)

# Version 2 adds an optional number field and replaces an option of the
# choice; the fields offered are those of every version, an option an older
# version had after the newest version's.
gain = "fc gain " + tag
definition2 = json.loads(json.dumps(definition))
definition2["sections"][0]["fields"][1]["options"] = [{"value": "L", "label": "Left"},
                                                      {"value": "B", "label": "Both"}]
definition2["sections"][0]["fields"].append({"widget": "number", "variable": gain,
                                             "label": "Gain", "units": "dB"})
check(ok("POST", "/api/form/publish", {"name": form1, "definition": definition2,
                                       "expect_version": 1})["version"] == 2,
      "version 2 of the template was not published")
plot = ok("GET", "/api/context?subject_form=" + sf1)["plot"]
check([f["variable"] for f in plot["fields"]] == [depth, side, ok_var, remark, gain]
      and [o["value"] for o in plot["fields"][1]["options"]] == ["L", "B", "R"]
      and plot["fields"][4]["kind"] == "number",
      "the plot's fields do not cover every version: %r" % plot["fields"])
ok("POST", "/api/subject-form/update", {"subject_form_id": sf1, "form_version": 2,
                                        "expect_form_version": 1})

# An entry names the version of the template its page showed. One made on
# version 1 that arrives now (kept offline, or imported) is refused, and
# nothing is stored; a resend of an entry the database has is answered as
# always, whatever version it names.
late = str(uuid.uuid4())
status, out, _ = call("POST", "/api/entry/submit", {
    "event_id": late, "subject_form_id": sf1, "occurred_at": "2026-11-16T22:00:00Z",
    "session_label": "late " + tag, "values": {depth: "1", ok_var: "yes"}, "form_version": 1})
check(status == 409 and out.get("code") == "form_version_changed" and out.get("form_version") == 2
      and not stored(late),
      "an entry made on another version than its subject form's is stored: %s %r" % (status, out))
status, out, _ = call("POST", "/api/entry/submit", dict(entry1, form_version=1))
check(status == 200 and out["outcome"] == "existing",
      "the resend of a stored entry is refused for its version: %s %r" % (status, out))
status, out, _ = call("POST", "/api/entry/submit", {
    "event_id": late, "subject_form_id": sf1, "occurred_at": "2026-11-16T22:00:00Z",
    "session_label": "late " + tag, "values": {depth: "1", ok_var: "yes"}, "form_version": "2"})
check(status == 400 and not stored(late), "a form_version as text is accepted: %s %r" % (status, out))
out = ok("POST", "/api/entry/submit", {
    "event_id": late, "subject_form_id": sf1, "occurred_at": "2026-11-16T22:00:00Z",
    "session_label": "late " + tag, "values": {depth: "1", ok_var: "yes"}, "form_version": 2})
check(out["outcome"] == "inserted" and sql("SELECT form_version FROM lab.observation_event "
                                           "WHERE event_id = %s", (late,))[0][0] == 2,
      "an entry on the current version is not stored on it: %r" % out)
ok("POST", "/api/entry/withdraw", {"event_id": late, "reason": "a check of the version guard"})

# The subject's sessions: the corrected first entry (the withdrawn second
# one is not counted), and two more, the last without the optional field.
a2, a3, b1, b1c, b2, bx = (str(uuid.uuid4()) for _ in range(6))
ok("POST", "/api/entry/submit", {"event_id": a2, "subject_form_id": sf1,
                                 "occurred_at": "2026-11-17T14:30:00Z", "session_label": "day 4",
                                 "values": {depth: "1400.25", gain: "0.5", ok_var: "yes"}})
ok("POST", "/api/entry/submit", {"event_id": a3, "subject_form_id": sf1,
                                 "occurred_at": "2026-11-18T14:30:00Z", "session_label": "day 5",
                                 "values": {depth: "1425", ok_var: "no"}})
status, out, _ = series(sf1, depth)
check(status == 200 and out["compare"] is False and out["mean"] is None
      and out["variable"]["kind"] == "number" and out["subject_id"] == subject
      and len(out["series"]) == 1 and out["series"][0]["is_self"]
      and points(out["series"][0]) == [(1, "1375"), (2, "1400.25"), (3, "1425")]
      and out["series"][0]["points"][0]["session_label"] == "2026-11-14 09:30"
      and out["series"][0]["points"][0]["occurred_at"].startswith("2026-11-14T14:30:00"),
      "the subject's series is wrong: %s %r" % (status, out))
status, out, _ = series(sf1, ok_var)
check(status == 200 and points(out["series"][0]) == [(1, "yes"), (2, "yes"), (3, "no")],
      "the series of a yes/no field is wrong: %r" % out)

# A second subject on the template: its sessions are numbered by session
# time, not in the order they were entered or recorded (the later session is
# entered first, and the earlier one corrected last); a withdrawn entry is
# not a session, and a corrected one is drawn with its current value.
subject2 = "FC2-" + tag
sql("INSERT INTO lab.subject (subject_id, project_id, species_code, sex) "
    "VALUES (%s, %s, 'meriones_unguiculatus', 'M')", (subject2, p1))
sfb = ok("POST", "/api/subject-form/add", {"subject_id": subject2, "form_name": form1})
sfb = sfb["subject_form_id"]
for eid, when, label, values, extra in (
        (b2, "2026-11-21T10:00:00Z", "second", {depth: "1320", gain: "2", ok_var: "yes"}, {}),
        (b1, "2026-11-20T10:00:00Z", "first", {depth: "1300", gain: "1", ok_var: "yes"}, {}),
        (bx, "2026-11-19T10:00:00Z", "in error", {depth: "5999", ok_var: "yes"}, {}),
        (b1c, "2026-11-20T10:00:00Z", "first", {depth: "1300.50", gain: "1", ok_var: "yes"},
         {"supersedes": b1, "expect_note_value_id": None})):
    ok("POST", "/api/entry/submit", dict({"event_id": eid, "subject_form_id": sfb,
                                          "occurred_at": when, "session_label": label,
                                          "values": values}, **extra))
ok("POST", "/api/entry/withdraw", {"event_id": bx, "reason": "entered in error"})

status, out, _ = series(sf1, depth, "project")
by_subject = {s["subject_id"]: s for s in out.get("series", [])}
check(status == 200 and out["compare"] is True and out["all_projects"] is False
      and set(by_subject) == {subject, subject2} and len(out["series"]) == 2
      and by_subject[subject]["is_self"] and not by_subject[subject2]["is_self"]
      and points(by_subject[subject]) == [(1, "1375"), (2, "1400.25"), (3, "1425")]
      and points(by_subject[subject2]) == [(1, "1300.50"), (2, "1320")],
      "the series of the project's subjects are wrong: %s %r" % (status, out))
# (1375 + 1300.50) / 2, (1400.25 + 1320) / 2 and 1425 alone, to two more
# decimals than the values have.
check(out["mean"] == [{"session_no": 1, "n": 2, "mean": "1337.7500"},
                      {"session_no": 2, "n": 2, "mean": "1360.1250"},
                      {"session_no": 3, "n": 1, "mean": "1425.0000"}]
      and out["mean_places"] == 4 and out["mean_series"] == 2 and out["mean_subjects"] == 2,
      "the mean per session is wrong: %r" % {k: out.get(k) for k in out if k != "series"})

# Every project: the first subject's form in the second project is a series
# of its own, so the mean is of three subject forms of two subjects.
status, out, _ = series(sf1, depth, "all")
check(status == 200 and out["all_projects"] is True and len(out["series"]) == 3
      and sorted(points(s) for s in out["series"] if s["subject_id"] == subject)
      == [[(1, "10")], [(1, "1375"), (2, "1400.25"), (3, "1425")]]
      and [s["is_self"] for s in out["series"]].count(True) == 1
      and out["mean"][0] == {"session_no": 1, "n": 3, "mean": "895.1667"}
      and out["mean"][1] == {"session_no": 2, "n": 2, "mean": "1360.1250"}
      and out["mean_series"] == 3 and out["mean_subjects"] == 2,
      "the series of every project are wrong: %s %r" % (status, out))

# A field some entries have no value for: the entry is still a session, with
# no value, and the mean is over the subjects that have one.
status, out, _ = series(sf1, gain, "project")
by_subject = {s["subject_id"]: s for s in out.get("series", [])}
check(status == 200
      and points(by_subject[subject]) == [(1, None), (2, "0.5"), (3, None)]
      and points(by_subject[subject2]) == [(1, "1"), (2, "2")]
      and out["mean"] == [{"session_no": 1, "n": 1, "mean": "1.000"},
                          {"session_no": 2, "n": 2, "mean": "1.250"}]
      and out["mean_places"] == 3,
      "the series of a field with missing values are wrong: %s %r" % (status, out))

status, out, _ = series(sf1, ok_var, "project")
check(status == 422 and "number fields only" in out["error"],
      "subjects are compared on a choice: %s %r" % (status, out))
status, out, _ = series(sf1, remark)
check(status == 422 and "cannot be plotted" in out["error"], "a text field is plotted: %r" % out)
status, out, _ = series(sf1, "fc no such field " + tag)
check(status == 404, "an unknown field is not refused with 404: %s %r" % (status, out))
status, out, _ = series(sf1, depth, "everything")
check(status == 400, "an unknown compare is not refused: %s %r" % (status, out))
status, out, _ = series(str(uuid.uuid4()), depth)
check(status == 404, "an unknown subject form is not refused with 404: %s %r" % (status, out))
status, out, _ = series("not-an-id", depth)
check(status == 400, "a subject form that is no id is not refused: %s %r" % (status, out))

# The list of entries is the newest ENTRY_LIMIT, and says when there are more.
saved_limit = server.ENTRY_LIMIT
try:
    server.ENTRY_LIMIT = 2
    out = ok("GET", "/api/entries?subject_form=" + sf1)
    server.ENTRY_LIMIT = 3
    out3 = ok("GET", "/api/entries?subject_form=" + sf1)
finally:
    server.ENTRY_LIMIT = saved_limit
check([str(e["event_id"]) for e in out["entries"]] == [a3, a2] and out["more"] is True
      and out["limit"] == 2,
      "a list of entries cut at its limit does not say so: %r" % {k: out[k] for k in out
                                                                  if k != "entries"})
check([str(e["event_id"]) for e in out3["entries"]] == [a3, a2, e3] and out3["more"] is False,
      "a list of entries within its limit says there are more: %r" % out3.get("more"))

# The mean is exact decimal arithmetic, rounded half away from zero, and
# written with all its decimals; a mean that rounds to zero has no sign.
D = decimal.Decimal
for values, places, want in ((["1", "2", "2"], 2, "1.67"), (["0.125"], 2, "0.13"),
                             (["-0.125"], 2, "-0.13"), (["0.1", "0.2"], 3, "0.150"),
                             (["-0.1"] + ["0"] * 300, 3, "0.000"),
                             (["123456789012345678901234567890.1", "0.2"], 3,
                              "61728394506172839450617283945.150")):
    got = server.mean_text([D(v) for v in values], places)
    check(got == want, "mean_text(%r, %d) gave %s, not %s" % (values[:3], places, got, want))

# --------------------------------------------------------------------------
# Tags: a template's own, given to every entry; the tags chosen for an
# entry, from the existing ones only; changing an entry's tags.
# --------------------------------------------------------------------------
def quote(text):
    return urllib.request.quote(text, safe="")


def registered(text):
    return ok("GET", "/api/tag/check?tag=" + quote(text))["is_registered"]


def entry_tags(subject_form, event_id):
    found = [e for e in ok("GET", "/api/entries?subject_form=" + subject_form)["entries"]
             if str(e["event_id"]) == event_id]
    check(len(found) == 1, "entry %s is not listed" % event_id)
    return found[0]["tags"]


t_always, t_design, t_flag, t_other = ("fc_always_" + tag, "fc_designed_" + tag,
                                       "fc_flag_" + tag, "fc_other_" + tag)
vocab = ok("GET", "/api/tags")
check(any(t["tag"] == "qc:pass" and t["cardinality"] == "single" and not t["retired"]
          for t in vocab["tags"])
      and not any(t["namespace"] in ("stage", "cohort") for t in vocab["tags"])
      and any(n["namespace"] == "tag" and n["open_vocabulary"] for n in vocab["namespaces"])
      and any(n["namespace"] == "qc" and not n["open_vocabulary"] for n in vocab["namespaces"]),
      "the tags for entries are not listed with their namespaces' policy: %r" % vocab["namespaces"])

# A tag is spelled as the database spells it, and what is wrong with one is
# said; nothing is rewritten and the check registers nothing.
out = ok("GET", "/api/tag/check?tag=" + quote("  " + t_flag.upper() + " "))
check(out == {"tag": "tag:" + t_flag, "display": t_flag, "problem": None, "is_registered": False},
      "tag/check does not give the canonical tag: %r" % out)
for text, pattern in (("hardware issue", "without spaces"), ("cohort:a", "not to event"),
                      ("qc:fc_no_such_value", "closed vocabulary"), ("nosuch_" + tag + ":x", "does not exist")):
    out = ok("GET", "/api/tag/check?tag=" + quote(text))
    check(pattern in (out["problem"] or ""), "tag/check accepts %r: %r" % (text, out))

# New tags are made where forms are designed: in the tag list ...
out = ok("POST", "/api/tag/register", {"tag": " " + t_flag.upper()})
check(out == {"tag": "tag:" + t_flag, "display": t_flag, "is_new": True}, "tag/register: %r" % out)
check(ok("POST", "/api/tag/register", {"tag": t_flag})["is_new"] is False,
      "registering a tag twice made it twice")
ok("POST", "/api/tag/register", {"tag": t_other})
ok("POST", "/api/tag/register", {"tag": t_always})
for text in ("two words", "qc:fc_no_such_value", "cohort:fc_" + tag):
    status, out, _ = call("POST", "/api/tag/register", {"tag": text})
    check(status == 422 and not registered(text), "tag %r was registered: %s %r" % (text, status, out))
check(sql("SELECT created_by FROM lab.tag WHERE tag = %s", ("tag:" + t_flag,))[0][0] == person,
      "a tag made on the page does not name who made it")

# ... or as a tag of a template, registered when the template is published.
form3 = "fc tagged " + tag
tagged = {"format": 1, "tags": ["tag:" + t_always, "tag:" + t_design],
          "sections": [{"fields": [{"widget": "number", "variable": depth, "units": "um"}]}]}
out = ok("POST", "/api/form/validate", {"definition": dict(tagged, tags=["two words", t_always])})
check([p["path"] for p in out["problems"]] == ["tag 1 (two words)", "tag 2 (%s)" % t_always]
      and "without spaces" in out["problems"][0]["problem"]
      and 'write the tag as "tag:%s"' % t_always in out["problems"][1]["problem"],
      "a template's tags are not checked: %r" % out)
status, out, _ = call("POST", "/api/form/publish", {"name": form3, "expect_version": 0, "definition":
                                                    dict(tagged, tags=["qc:pass", "qc:fail"])})
check(status == 422 and "allows one tag on an entry" in out["error"],
      "a template with two tags of a single-valued namespace was published: %s %r" % (status, out))
check(not registered(t_design), "the template's new tag exists before it is published")
check(ok("POST", "/api/form/publish", {"name": form3, "label": "FC tagged", "expect_version": 0,
                                       "definition": tagged})["version"] == 1,
      "the template with tags was not published")
check(registered(t_design) and ok("GET", "/api/form?name=" + quote(form3))["definition"] == tagged,
      "publishing did not register the template's new tag, or the tags do not come back")
sft = ok("POST", "/api/subject-form/add", {"subject_id": subject, "form_name": form3})
sft = sft["subject_form_id"]

# An entry gets the template's tags and the ones chosen for it.
g1, g2, g3, g4 = (str(uuid.uuid4()) for _ in range(4))
tagged_entry = {"event_id": g1, "subject_form_id": sft, "occurred_at": "2026-11-22T14:30:00Z",
                "session_label": "tagged", "values": {depth: "1600"},
                "tags": [t_flag.upper(), ""]}
out = ok("POST", "/api/entry/submit", tagged_entry)
check(out["outcome"] == "inserted" and out["csv"]["status"] == "queued",
      "an entry with tags was not stored: %r" % out)
check(entry_tags(sft, g1) == ["tag:" + t_always, "tag:" + t_design, "tag:" + t_flag],
      "the entry does not have its template's tags and its own: %r" % entry_tags(sft, g1))
check(sql("SELECT array_agg(tag ORDER BY tag), bool_and(applied_login = %s), bool_and(applied_by = %s) "
          "FROM lab.tag_assignment WHERE event_id = %s", (member, person, g1))[0]
      == (["tag:" + t_always, "tag:" + t_design, "tag:" + t_flag], True, True),
      "the entry's tags do not carry the member's login and person")
rel1, got = check_csv(p1, "after an entry with tags")
rows = {r["Event ID"]: r for r in csv.DictReader(io.StringIO(got.decode("utf-8-sig")))}
check(rows[g1]["Tags"] == "; ".join([t_always, t_design, t_flag]) and rows[e3]["Tags"] == "",
      "the CSV's Tags column is wrong: %r" % rows[g1]["Tags"])
check(ok("POST", "/api/entry/submit", dict(tagged_entry, tags=[t_flag]))["outcome"] == "existing",
      "the same entry with the same tags, spelled otherwise, is not 'existing'")
status, out, _ = call("POST", "/api/entry/submit", dict(tagged_entry, tags=[t_other]))
check(status == 409 and out["code"] == "CLB01", "the same entry with other tags is not a conflict")

# A tag that does not exist is refused, and is not made on the way; so are
# a tag that cannot be put on an entry and a second one where one is allowed.
t_never = "fc_never_" + tag
for tags, pattern in (([t_never], "an entry takes existing tags only"),
                      (["topic:" + t_never], "does not exist"), (["two words"], "without spaces"),
                      (["cohort:a"], "not to event"), (["qc:pass", "qc:fail"], "allows one tag")):
    status, out, _ = call("POST", "/api/entry/submit",
                          dict(tagged_entry, event_id=str(uuid.uuid4()), tags=tags))
    check(status == 422 and out["code"] == "CLB02" and out["problems"]
          and all(p["field"] == "tags" for p in out["problems"])
          and any(pattern in p["problem"] for p in out["problems"]),
          "an entry with the tags %r is not refused for them: %s %r" % (tags, status, out))
check(not registered(t_never) and not registered("topic:" + t_never),
      "a refused entry registered its tag")
status, out, _ = call("POST", "/api/entry/submit",
                      dict(tagged_entry, event_id=str(uuid.uuid4()), tags=t_flag))
check(status == 400, "tags that are not a list are accepted: %s %r" % (status, out))
check(len(ok("GET", "/api/entries?subject_form=" + sft)["entries"]) == 1,
      "a refused entry was stored")

# An entry's tags are changed without a correction; the template's stay.
g1_shown = entry_tags(sft, g1)
out = ok("POST", "/api/entry/tags", {"event_id": g1, "tags": [t_other], "expect_tags": g1_shown})
check(out["outcome"] == "changed" and out["csv"]["status"] == "queued", "entry/tags: %r" % out)
check(entry_tags(sft, g1) == ["tag:" + t_always, "tag:" + t_design, "tag:" + t_other],
      "the entry's tags were not changed: %r" % entry_tags(sft, g1))
rel1, got = check_csv(p1, "after a change of tags")
check(ok("POST", "/api/entry/tags", {"event_id": g1, "tags": [t_other],
                                     "expect_tags": g1_shown})["outcome"] == "unchanged",
      "the same change sent again (its answer was lost) is not 'unchanged'")
status, out, _ = call("POST", "/api/entry/tags", {"event_id": g1, "tags": [t_never],
                                                  "expect_tags": entry_tags(sft, g1)})
check(status == 422 and out["problems"][0]["field"] == "tags" and not registered(t_never),
      "entry/tags took a tag that does not exist: %s %r" % (status, out))
status, out, _ = call("POST", "/api/entry/tags", {"event_id": g1})
check(status == 400, "entry/tags without tags is accepted: %s %r" % (status, out))
for shown in ({}, {"expect_tags": None}, {"expect_tags": "qc:pass"}, {"expect_tags": [1]}):
    status, out, _ = call("POST", "/api/entry/tags", dict(shown, event_id=g1, tags=[]))
    check(status == 400 and "expect_tags" in out["error"],
          "entry/tags with %r for the tags shown is accepted: %s %r" % (shown, status, out))
status, out, _ = call("POST", "/api/entry/tags", {"event_id": str(uuid.uuid4()), "tags": [],
                                                  "expect_tags": []})
check(status == 404, "entry/tags for no entry is not 404: %s %r" % (status, out))


# A change names the tags the page showed: changed by someone since, it is 409
# with the tags as they are, and nothing is written, also when that someone
# used another client (lab.fn_tag) and had not committed yet when the change
# arrived.
def tag_log(event_id):
    return sql("SELECT count(*) FROM lab.tag_assignment WHERE event_id = %s", (event_id,))[0][0]


g1_shown = entry_tags(sft, g1)
sql("SELECT lab.fn_tag('event', %s, %s)", (g1, "tag:" + t_flag))
g1_log = tag_log(g1)
status, out, _ = call("POST", "/api/entry/tags", {"event_id": g1, "tags": [], "expect_tags": g1_shown})
check(status == 409 and out["code"] == "entry_changed" and out["changed"] == ["tags"]
      and out["tags_now"] == entry_tags(sft, g1) and "tag:" + t_flag in out["tags_now"]
      and tag_log(g1) == g1_log, "tags changed over someone's: %s %r" % (status, out))
g1_shown = out["tags_now"]
answers = []
with psycopg.connect() as meanwhile:
    meanwhile.execute("SELECT lab.fn_tag('event', %s, %s, 'remove')", (g1, "tag:" + t_flag))
    late = threading.Thread(target=lambda: answers.append(
        call("POST", "/api/entry/tags", {"event_id": g1, "tags": [], "expect_tags": g1_shown})))
    late.start()
    late.join(1.0)
    check(not answers, "a change of tags did not wait for another client's: %r" % answers)
    meanwhile.commit()
late.join(20)
check(answers and answers[0][0] == 409 and "tag:" + t_flag not in answers[0][1]["tags_now"]
      and tag_log(g1) == g1_log + 1, "tags changed over an uncommitted change: %r" % answers)

# A correction sent with tags has those and the template's; sent without,
# it has its entry's.
ok("POST", "/api/entry/submit", dict(tagged_entry, event_id=g2, supersedes=g1, tags=[t_flag],
                                     expect_note_value_id=note_id(g1),
                                     expect_tags=entry_tags(sft, g1), values={depth: "1601"}))
check(entry_tags(sft, g2) == ["tag:" + t_always, "tag:" + t_design, "tag:" + t_flag],
      "the correction's tags are not the ones sent: %r" % entry_tags(sft, g2))
corrected = {k: v for k, v in tagged_entry.items() if k != "tags"}
ok("POST", "/api/entry/submit", dict(corrected, event_id=g3, supersedes=g2,
                                     expect_note_value_id=note_id(g2), values={depth: "1602"}))
check(entry_tags(sft, g3) == ["tag:" + t_always, "tag:" + t_design, "tag:" + t_flag],
      "a correction sent without tags did not keep its entry's: %r" % entry_tags(sft, g3))
status, out, _ = call("POST", "/api/entry/tags", {"event_id": g2, "tags": [], "expect_tags": []})
check(status == 422 and "corrected" in out["error"], "the tags of a corrected entry were changed")
# An entry sent without tags (an older page, or one that could not list
# them) still gets its template's.
ok("POST", "/api/entry/submit", dict(corrected, event_id=g4, occurred_at="2026-11-23T14:30:00Z",
                                     session_label="untagged"))
check(entry_tags(sft, g4) == ["tag:" + t_always, "tag:" + t_design],
      "an entry sent without tags did not get its template's: %r" % entry_tags(sft, g4))
check_csv(p1, "after the corrections with tags")

# A correction carries the whole note and tag list, so it names the note and
# the tags it was made from. Changed by someone since, it is 409 and writes
# nothing, so neither is put back; as they were, it is stored; and the same
# one sent again is "existing", whatever happened to the entry since.
h1, h2, h3 = (str(uuid.uuid4()) for _ in range(3))
ok("POST", "/api/entry/submit", dict(tagged_entry, event_id=h1, session_label="corrected late",
                                     occurred_at="2026-11-24T14:30:00Z", note="as first written",
                                     tags=[]))


def correct_h1(eid, **more):
    return dict(tagged_entry, event_id=eid, supersedes=h1, session_label="corrected late",
                occurred_at="2026-11-24T14:30:00Z", values={depth: "1700"}, **more)


shown = {"expect_note_value_id": note_id(h1), "expect_tags": entry_tags(sft, h1)}
mine = {"note": "as first written", "tags": []}
for left_out in shown:
    status, out, _ = call("POST", "/api/entry/submit",
                          correct_h1(h2, **mine, **{k: v for k, v in shown.items() if k != left_out}))
    check(status == 400 and left_out in out["error"],
          "a correction without %s is accepted: %s %r" % (left_out, status, out))
ok("POST", "/api/entry/note", {"event_id": h1, "note": "implant loose, stop training",
                               "expect_value_id": note_id(h1)})
status, out, _ = call("POST", "/api/entry/submit", correct_h1(h2, **mine, **shown))
check(status == 409 and out["code"] == "entry_changed" and out["changed"] == ["note"]
      and out["note_now"]["note"] == "implant loose, stop training"
      and out["note_now"]["value_id"] == note_id(h1) and out["tags_now"] == entry_tags(sft, h1)
      and not stored(h2), "a correction made from an older note: %s %r" % (status, out))
shown["expect_note_value_id"] = note_id(h1)
mine["note"] = "implant loose, stop training"
ok("POST", "/api/entry/tags", {"event_id": h1, "tags": [t_flag], "expect_tags": entry_tags(sft, h1)})
status, out, _ = call("POST", "/api/entry/submit", correct_h1(h2, **mine, **shown))
check(status == 409 and out["changed"] == ["tags"] and "tag:" + t_flag in out["tags_now"]
      and not stored(h2), "a correction made from older tags: %s %r" % (status, out))
# sent without a tag list it keeps the tags the entry has, so none is compared
shown["expect_tags"] = entry_tags(sft, h1)
# a tag put on by another client (lab.fn_tag, which takes no lock of the
# entry) after the first comparison, while the correction is being stored
real_one, raced = app.one, []


def tag_meanwhile(conn, q, params=()):
    if "fn_record_observation" in q and not raced:
        raced.append(sql("SELECT lab.fn_tag('event', %s, %s)", (h1, "tag:" + t_other)))
    return real_one(conn, q, params)


app.one = tag_meanwhile
try:
    status, out, _ = call("POST", "/api/entry/submit", correct_h1(h2, **dict(mine, tags=[t_flag]), **shown))
finally:
    app.one = real_one
check(raced and status == 409 and out["changed"] == ["tags"] and not stored(h2)
      and "tag:" + t_other in entry_tags(sft, h1),
      "a tag put on while the correction was stored was taken off: %s %r" % (status, out))
shown["expect_tags"] = entry_tags(sft, h1)
final = correct_h1(h2, **dict(mine, tags=[t_flag]), **shown)
check(ok("POST", "/api/entry/submit", final)["outcome"] == "inserted", "the correction was not stored")
check(note_log(h2)[-1][1] == "implant loose, stop training"
      and "tag:" + t_other not in entry_tags(sft, h2), "the correction as stored: %r" % entry_tags(sft, h2))
ok("POST", "/api/entry/note", {"event_id": h2, "note": "later", "expect_value_id": note_id(h2)})
check(ok("POST", "/api/entry/submit", final)["outcome"] == "existing",
      "the correction sent again is not 'existing'")
status, out, _ = call("POST", "/api/entry/submit", dict(final, event_id=h3))
check(status == 409 and out["code"] == "CLB03", "correcting a corrected entry: %s %r" % (status, out))
check_csv(p1, "after the refused corrections")

# An entry withdrawn takes no correction, note or tags (409, CLB10): the
# correction would be active, and the entry back. That is the reason given
# also when its note was changed before it was withdrawn.
w1, w2 = str(uuid.uuid4()), str(uuid.uuid4())
withdrawn = dict(tagged_entry, session_label="withdrawn", occurred_at="2026-11-25T14:30:00Z")
ok("POST", "/api/entry/submit", dict(withdrawn, event_id=w1))
w_shown = {"expect_note_value_id": note_id(w1), "expect_tags": entry_tags(sft, w1)}
ok("POST", "/api/entry/note", {"event_id": w1, "note": "the wrong animal", "expect_value_id": note_id(w1)})
ok("POST", "/api/entry/withdraw", {"event_id": w1, "reason": "wrong animal"})
w_rows = len(note_log(w1)), tag_log(w1)
for path, body in (("submit", dict(withdrawn, event_id=w2, supersedes=w1, values={depth: "1"}, **w_shown)),
                   ("note", {"event_id": w1, "note": "x", "expect_value_id": w_shown["expect_note_value_id"]}),
                   ("tags", {"event_id": w1, "tags": [], "expect_tags": []})):
    status, out, _ = call("POST", "/api/entry/" + path, body)
    check(status == 409 and out["code"] == "CLB10" and "has been withdrawn" in out["error"],
          "entry/%s of a withdrawn entry: %s %r" % (path, status, out))
check(not stored(w2) and (len(note_log(w1)), tag_log(w1)) == w_rows
      and w1 not in [e["event_id"] for e in ok("GET", "/api/entries?subject_form=" + sft)["entries"]],
      "a withdrawn entry was changed, or is back")

# A date, and a date and time, as a field's value: from 1990 up to, not
# including, 2200, a date and time by its instant in UTC, named by its field.
# (A value written another way than through a form, here as the superuser, is
# text, and no read of the subject form fails on it.)
form_d, day_var, at_var = "fc dates " + tag, "fc day " + tag, "fc at " + tag
ok("POST", "/api/form/publish", {"name": form_d, "expect_version": 0, "label": "FC dates", "definition": {
    "format": 1, "sections": [{"fields": [{"widget": "date", "variable": day_var},
                                          {"widget": "datetime", "variable": at_var}]}]}})
sfd = ok("POST", "/api/subject-form/add", {"subject_id": subject, "form_name": form_d})["subject_form_id"]
dated = {"subject_form_id": sfd, "occurred_at": "2026-11-26T14:30:00Z", "session_label": "dates"}
for day, at in (("0026-03-01", "9999-12-31T10:00Z"), ("1989-12-31", "1989-12-31T18:59-05:00"),
                ("2200-01-01", "2199-12-31T19:00-05:00")):
    d1 = str(uuid.uuid4())
    status, out, _ = call("POST", "/api/entry/submit", dict(dated, event_id=d1, values={day_var: day, at_var: at}))
    check(status == 422 and out["code"] == "CLB02" and [p["field"] for p in out["problems"]] == [day_var, at_var]
          and all("must lie from 1990-01-01" in p["problem"] for p in out["problems"]) and not stored(d1),
          "an entry with %s and %s: %s %r" % (day, at, status, out))
d1, d2, d3 = (str(uuid.uuid4()) for _ in range(3))
ok("POST", "/api/entry/submit", dict(dated, event_id=d1, values={day_var: "1990-01-01", at_var: "1989-12-31T19:00-05:00"}))
ok("POST", "/api/entry/submit", dict(dated, event_id=d2, session_label="dates 2",
                                     values={day_var: "2199-12-31", at_var: "2199-12-31T18:59-05:00"}))
sql("SELECT lab.fn_set_variable('event', %s, %s, p_text => '0026-03-01'), "
    "lab.fn_set_variable('event', %s, %s, p_text => '9999-12-31T10:00Z')", (d2, day_var, d2, at_var))
got = [e["field_values"] for e in ok("GET", "/api/entries?subject_form=" + sfd)["entries"] if e["event_id"] == d2]
check(got == [{day_var: "0026-03-01", at_var: "9999-12-31T10:00Z"}], "the entries read: %r" % got)
ok("GET", "/api/context?subject_form=" + sfd)
ok("GET", "/api/subject?subject=" + quote(subject))
check(sql("SELECT count(*) FROM lab.fn_check_integrity() WHERE check_name = 'observation_invalid' "
          "AND subject = %s AND detail LIKE '%%must lie from 1990-01-01%%'", (d2,))[0][0] == 1,
      "a date stored outside the range another way is not reported")
# A correction holds every value of the entry, so it is refused until that one is changed.
shown = {"supersedes": d2, "session_label": "dates 2", "expect_note_value_id": None}
status, out, _ = call("POST", "/api/entry/submit", dict(dated, event_id=d3, **shown,
                                                        values={day_var: "0026-03-01", at_var: "2026-03-01T10:00Z"}))
check(status == 422 and [p["field"] for p in out["problems"]] == [day_var], "a date left as it was: %s %r" % (status, out))
ok("POST", "/api/entry/submit", dict(dated, event_id=d3, **shown,
                                     values={day_var: "2026-03-01", at_var: "2026-03-01T10:00Z"}))
check_csv(p1, "after the entries with dates")

# --------------------------------------------------------------------------
# Locked projects: locked and unlocked as the member; shown wherever the page
# names the project; every write to one is a 409 that says who locked it, and
# nothing of it is stored.
# --------------------------------------------------------------------------
def lock_of(pid):
    return next(p["project_lock"] for p in ok("GET", "/api/projects")["projects"]
                if p["project_id"] == str(pid))


check(lock_of(p2) is None and ok("GET", "/api/context?subject_form=" + sf3)
      ["subject_form"]["project_lock"] is None, "a project nobody locked is locked")
for body, what in (({"project_id": str(p2)}, "no locked"),
                   ({"project_id": str(p2), "locked": "yes"}, "a text for locked"),
                   ({"project_id": "x", "locked": True}, "no project id"),
                   ({"project_id": str(p2), "locked": True, "note": 3}, "a note that is not text"),
                   ({"project_id": str(p2), "locked": False}, "a removal without expect_lock_id")):
    status, out, _ = call("POST", "/api/project/lock", body)
    check(status == 400, "a lock request with %s is accepted: %s %r" % (what, status, out))
status, out, _ = call("POST", "/api/project/lock", {"project_id": str(uuid.uuid4()), "locked": True})
check(status == 422 and "does not exist" in out["error"], "a lock of no project: %s %r" % (status, out))
status, out, _ = call("POST", "/api/project/lock",
                      {"project_id": str(p2), "locked": False, "expect_lock_id": 1})
check(status == 422 and "is not locked" in out["error"], "an unlock of an open project: %s %r" % (status, out))
out = ok("POST", "/api/project/lock", {"project_id": str(p2), "locked": True, "note": "published"})
lock = lock_of(p2)
check(out["projects"] == ok("GET", "/api/projects")["projects"] and lock["note"] == "published"
      and lock["locked_login"] == member and lock_of(p1) is None
      and [str(lock["lock_id"]), str(person)] == [str(v) for v in sql(
          "SELECT lock_id, locked_by FROM lab.project_locked WHERE project_id = %s", (p2,))[0]],
      "the lock is not as set, under the member's login and person: %r" % lock)
check(sql("SELECT %s::timestamptz = locked_at FROM lab.project_locked WHERE project_id = %s",
          (lock["locked_at"], p2))[0][0], "the lock's time is another than the database's")
status, out, _ = call("POST", "/api/project/lock", {"project_id": str(p2), "locked": True})
check(status == 422 and "is locked already" in out["error"], "a second lock: %s %r" % (status, out))
subject_json = ok("GET", "/api/subject?subject=" + subject)
check(subject_json["subject"]["project_lock"] is None
      and all((f["project_lock"] == lock) == (str(f["project_id"]) == str(p2))
              for f in subject_json["subject_forms"])
      and ok("GET", "/api/context?subject_form=" + sf3)["subject_form"]["project_lock"] == lock,
      "the lock does not show beside the project: %r" % subject_json)
held_entry = {"event_id": str(uuid.uuid4()), "subject_form_id": sf3, "session_label": "locked",
              "occurred_at": "2026-11-20T09:30:00-05:00", "note": None, "supersedes": None,
              "values": {depth: "1200", ok_var: "yes"}}
status, out, _ = call("POST", "/api/entry/submit", held_entry)
check(status == 409 and out["code"] == "CLB13"
      and out["error"].startswith("the project is locked, nothing in it can be changed: ")
      and ": published" in out["error"] and "fn_unlock_project" in out["hint"]
      and not sql("SELECT 1 FROM lab.event WHERE event_id = %s", (held_entry["event_id"],)),
      "an entry in a locked project: %s %r" % (status, out))
status, out, _ = call("POST", "/api/subject-form/update", {"subject_form_id": sf3, "retired": True})
check(status == 409 and out["code"] == "CLB13", "a subject form in a locked project: %s %r" % (status, out))
# A lock someone set after the one that was shown is not removed unseen.
sql("SELECT lab.fn_unlock_project(%s)", (p2,))
sql("SELECT lab.fn_lock_project(%s, 'under review')", (p2,))
status, out, _ = call("POST", "/api/project/lock",
                      {"project_id": str(p2), "locked": False, "expect_lock_id": lock["lock_id"]})
check(status == 409 and out["code"] == "lock_changed" and lock_of(p2)["note"] == "under review",
      "a lock nobody saw was removed: %s %r" % (status, out))
ok("POST", "/api/project/lock", {"project_id": str(p2), "locked": False, "note": " ",
                                 "expect_lock_id": lock_of(p2)["lock_id"]})
check(lock_of(p2) is None and sql(
    "SELECT string_agg(op || ':' || coalesce(note, '-'), ',' ORDER BY lock_id) FROM lab.project_lock "
    "WHERE project_id = %s", (p2,))[0][0] == "lock:published,unlock:-,lock:under review,unlock:-",
    "the log of the locks")
# The same entry, sent again once the lock is removed, is recorded.
status, out, _ = call("POST", "/api/entry/submit", held_entry)
check(status == 200 and out["outcome"] == "inserted", "the entry after the unlock: %s %r" % (status, out))

# --------------------------------------------------------------------------
# The subject's baseline weight: set through lab.fn_set_variable as the
# member, the value as typed and held to the forms' number rule, and never
# over a value the page did not show.
# --------------------------------------------------------------------------
def baseline_rows():
    return sql("SELECT count(*) FROM lab.variable_value WHERE entity_kind = 'subject' "
               "AND subject_id = %s AND variable = 'baseline weight'", (subject,))[0][0]


bw = ok("GET", "/api/baseline?subject=" + subject)
check(bw["current"]["value"] == "70.0" and bw["units"] == "g" and bw["problem"] is None
      and bw["current"]["value_type"] == "number"
      and len(bw["history"]) == 1 and bw["latest_value_id"] == bw["history"][0]["value_id"]
      and bw["current"]["value_id"] == bw["latest_value_id"],
      "the baseline does not come back as set: %r" % bw)
check(ok("GET", "/api/subject?subject=" + subject)["baseline"] == bw,
      "api/subject and api/baseline disagree on the baseline")
status, out, _ = call("GET", "/api/baseline?subject=no-such-" + tag)
check(status == 404, "the baseline of no subject is not 404: %s %r" % (status, out))
first = bw["latest_value_id"]
for bad, pattern in (("1e3", "plain decimal"), ("070", "plain decimal"), (" 70", "plain decimal"),
                     ("70,5", "plain decimal"), ("-0", "plain decimal"), ("", "plain decimal"),
                     ("0.0", "more than 0"), ("-5", "more than 0")):
    status, out, _ = call("POST", "/api/baseline",
                          {"subject_id": subject, "value": bad, "expect_value_id": first})
    check(status == 422 and pattern in out["error"],
          "the baseline %r is not refused: %s %r" % (bad, status, out))
for body, what in (({"subject_id": subject, "value": 72, "expect_value_id": first}, "a JSON number"),
                   ({"subject_id": subject, "value": "72"}, "no expect_value_id"),
                   ({"subject_id": subject, "value": "72", "expect_value_id": "1"}, "a text id"),
                   ({"subject_id": subject, "value": "72", "expect_value_id": first, "note": 3},
                    "a note that is not text")):
    status, out, _ = call("POST", "/api/baseline", body)
    check(status == 400, "a baseline request with %s is accepted: %s %r" % (what, status, out))
status, out, _ = call("POST", "/api/baseline",
                      {"subject_id": "no-such-" + tag, "value": "72", "expect_value_id": None})
check(status == 404, "a baseline for no subject is not 404: %s %r" % (status, out))
status, out, _ = call("POST", "/api/baseline",
                      {"subject_id": subject, "value": "72", "expect_value_id": None})
check(status == 409 and out["baseline"]["latest_value_id"] == first,
      "a baseline was set over a value the page did not show: %s %r" % (status, out))
check(baseline_rows() == 1, "a refused baseline wrote a row")

reset = {"subject_id": subject, "value": "68.50", "note": "re-established after restriction",
         "expect_value_id": first}
out = ok("POST", "/api/baseline", reset)
check(out["outcome"] == "set" and out["baseline"]["current"]["value"] == "68.50"
      and out["baseline"]["latest_value_id"] == out["value_id"]
      and [h["value"] for h in out["baseline"]["history"]] == ["68.50", "70.0"]
      and out["baseline"]["current"]["note"] == "re-established after restriction",
      "the new baseline does not come back as set: %r" % out)
check(sql("SELECT value_num::text, op, note, set_login, set_by FROM lab.variable_value "
          "WHERE value_id = %s", (out["value_id"],))[0]
      == ("68.50", "set", "re-established after restriction", member, person),
      "the new baseline is not stored as typed, under the member's login and person")
check(sql("SELECT value FROM lab.variable_current WHERE entity_kind = 'subject' "
          "AND entity_id = %s AND variable = 'baseline weight'", (subject,))[0][0] == "68.50",
      "lab.variable_current does not have the new baseline")
check(ok("GET", "/api/context?subject_form=" + sf1)["subject_variables"]["baseline weight"]["value"]
      == "68.50", "the form's header does not read the new baseline")
# The same request again (a resend after a lost reply) names a value that is
# no longer the latest, so it writes nothing.
status, out2, _ = call("POST", "/api/baseline", reset)
check(status == 409 and out2["baseline"]["latest_value_id"] == out["value_id"]
      and baseline_rows() == 2, "a resent baseline was written twice: %s %r" % (status, out2))
# A baseline cleared elsewhere (a client, SQL) shows as none; the page then
# names the 'unset' row, and setting one again works.
sql("SELECT lab.fn_unset_variable('subject', %s, 'baseline weight')", (subject,))
bw = ok("GET", "/api/baseline?subject=" + subject)
check(bw["current"] is None and bw["history"][0]["op"] == "unset"
      and bw["latest_value_id"] == bw["history"][0]["value_id"]
      and "baseline weight" not in ok("GET", "/api/context?subject_form=" + sf1)["subject_variables"],
      "a cleared baseline does not show as none: %r" % bw)
out = ok("POST", "/api/baseline", {"subject_id": subject, "value": "69",
                                   "expect_value_id": bw["latest_value_id"]})
check(out["baseline"]["current"]["value"] == "69" and out["baseline"]["current"]["note"] is None
      and baseline_rows() == 4, "a baseline set after a cleared one: %r" % out)
# A retired variable takes no new values: the page is told why, and the
# server refuses before the database would.
sql("UPDATE lab.variable SET retired_at = now() WHERE name = 'baseline weight'")
try:
    bw = ok("GET", "/api/baseline?subject=" + subject)
    status, out, _ = call("POST", "/api/baseline", {"subject_id": subject, "value": "70",
                                                    "expect_value_id": bw["latest_value_id"]})
finally:
    sql("UPDATE lab.variable SET retired_at = NULL WHERE name = 'baseline weight'")
check(bw["problem"] and "retired" in bw["problem"] and status == 422 and "retired" in out["error"]
      and baseline_rows() == 4, "a retired baseline variable is set: %s %r %r" % (status, bw, out))
check_csv(p1, "after the baseline changes")

# --------------------------------------------------------------------------
# The latest weight on record, which the subject's card compares with the
# baseline: the newest of the husbandry weights and the values of the field
# a template version marks "body_weight", by session time.
# --------------------------------------------------------------------------
wsubject = "FC-W-" + tag
sql("INSERT INTO lab.subject (subject_id, project_id, species_code, sex) "
    "VALUES (%s, %s, 'meriones_unguiculatus', 'M')", (wsubject, p1))


def latest(sid=wsubject):
    return ok("GET", "/api/subject?subject=" + sid)["latest_weight"]


def husbandry_weight(at, grams):
    hev = sql("INSERT INTO lab.event (event_type, subject_id, occurred_at) "
              "VALUES ('husbandry', %s, %s) RETURNING event_id", (wsubject, at))[0][0]
    sql("INSERT INTO lab.husbandry_event (event_id, measure, weight_g) "
        "VALUES (%s, 'weight', %s::numeric)", (hev, grams))
    return str(hev)


check(latest() is None, "a subject never weighed has a latest weight: %r" % latest())
h1 = husbandry_weight("2026-11-13 08:00-05", "61.50")
lw = latest()
check(lw["source"] == "husbandry" and lw["value"] == "61.50" and lw["units"] == "g"
      and str(lw["event_id"]) == h1, "the husbandry weight is not the latest: %r" % lw)
check(latest(subject)["source"] == "husbandry" and latest(subject)["value"] == "61.5",
      "the first subject's latest weight is not its husbandry weight: %r" % latest(subject))

wvar, wkg, food = "fc weight " + tag, "fc weight kg " + tag, "fc food " + tag
status, out, _ = call("POST", "/api/form/validate", {"definition": {"format": 1, "sections": [
    {"fields": [{"widget": "text", "variable": wvar, "body_weight": True}]}]}})
check(status == 200 and any("cannot be the body weight" in p["problem"] for p in out["problems"]),
      "a text field marked as the body weight is not refused: %r" % out)
status, out, _ = call("POST", "/api/form/validate", {"definition": {"format": 1, "sections": [
    {"fields": [{"widget": "number", "variable": wvar, "units": "g", "body_weight": True},
                {"widget": "number", "variable": food, "units": "g", "body_weight": True}]}]}})
check(status == 200 and any("already the body weight" in p["problem"] for p in out["problems"]),
      "two fields marked as the body weight are not refused: %r" % out)
wdef = {"format": 1, "sections": [{"fields": [
    {"widget": "number", "variable": wvar, "units": "g", "body_weight": True},
    {"widget": "number", "variable": food, "units": "g"}]}]}
formw = "fc weighed " + tag
ok("POST", "/api/form/publish", {"name": formw, "definition": wdef, "expect_version": 0})
check(ok("GET", "/api/form?name=" + urllib.request.quote(formw))["definition"] == wdef,
      "the body_weight mark does not come back as published")
sfw = ok("POST", "/api/subject-form/add", {"subject_id": wsubject, "form_name": formw})
sfw = sfw["subject_form_id"]


def weigh_entry(sfid, at, values, label):
    eid = str(uuid.uuid4())
    ok("POST", "/api/entry/submit", {"event_id": eid, "subject_form_id": sfid, "occurred_at": at,
                                     "session_label": label, "values": values, "note": None,
                                     "entered_at": at})
    return eid


w1 = weigh_entry(sfw, "2026-11-14T14:30:00.000Z", {wvar: "52.40", food: "5"}, "day 1")
lw = latest()
check(lw["source"] == "form" and lw["value"] == "52.40" and lw["units"] == "g"
      and str(lw["event_id"]) == w1 and lw["form_name"] == formw and lw["session_label"] == "day 1"
      and lw["variable"] == wvar, "the form's weight is not the latest: %r" % lw)
check(ok("GET", "/api/context?subject_form=" + sfw)["latest_weight"] == lw,
      "api/context and api/subject disagree on the latest weight")
# An entry with no value in the weight field is no weight; one in a field not
# marked is none either.
weigh_entry(sfw, "2026-11-15T14:30:00.000Z", {food: "60"}, "day 2")
check(str(latest()["event_id"]) == w1, "an entry without a weight is the latest weight: %r"
      % latest())
# The mark of the entry's own version decides: a template that uses the same
# variable without the mark gives no weight.
formu = "fc unmarked " + tag
ok("POST", "/api/form/publish", {"name": formu, "expect_version": 0, "definition": {"format": 1, "sections": [
    {"fields": [{"widget": "number", "variable": wvar, "units": "g"}]}]}})
sfu = ok("POST", "/api/subject-form/add", {"subject_id": wsubject, "form_name": formu})
weigh_entry(sfu["subject_form_id"], "2026-11-16T14:30:00.000Z", {wvar: "40"}, "unmarked")
check(str(latest()["event_id"]) == w1, "a field not marked is the latest weight: %r" % latest())
# A later husbandry weight is the latest; a later form weight withdrawn is not.
h2 = husbandry_weight("2026-11-17 08:00-05", "60")
check(str(latest()["event_id"]) == h2 and latest()["value"] == "60",
      "a later husbandry weight is not the latest: %r" % latest())
w3 = weigh_entry(sfw, "2026-11-18T14:30:00.000Z", {wvar: "49.9"}, "day 3")
check(str(latest()["event_id"]) == w3, "a later form weight is not the latest: %r" % latest())
ok("POST", "/api/entry/withdraw", {"event_id": w3, "reason": "weighed the wrong animal"})
check(str(latest()["event_id"]) == h2, "a withdrawn weight is the latest: %r" % latest())
# A body weight is in g only: a field in kg cannot be the body weight.
status, out, _ = call("POST", "/api/form/validate", {"definition": {"format": 1, "sections": [
    {"fields": [{"widget": "number", "variable": wkg, "units": "kg", "body_weight": True}]}]}})
check(status == 200 and any(p["problem"] == "the body weight field needs units g"
                            for p in out["problems"]),
      "a body weight field in kg is not refused: %r" % out)

# --------------------------------------------------------------------------
# Text a spreadsheet opening the CSV would run as a formula is refused by
# the database (lab.fn_record_observation, lab.fn_set_entry_note), never
# altered: text, a note or a session label that starts with "=", "@", a tab
# or a carriage return, or with "+" or "-" unless it is a plain number.
# --------------------------------------------------------------------------
fvalues = {depth: "1", ok_var: "yes"}
for what, change in (("a session label with =", {"session_label": '=HYPERLINK("http://x","y")'}),
                     ("a session label with +", {"session_label": "+1"}),
                     ("a session label with @", {"session_label": "@SUM(A1)"}),
                     ("text with +", {"values": dict(fvalues, **{remark: "+1+1"})}),
                     ("text with -", {"values": dict(fvalues, **{remark: "-2+3"})}),
                     ("text after a tab", {"values": dict(fvalues, **{remark: "\t=1+1"})}),
                     ("text after a carriage return", {"values": dict(fvalues, **{remark: "\r=1"})}),
                     ("a note with +", {"note": "+A1"}),
                     ("a note with -", {"note": "-A1"}),
                     ("a note after a tab", {"note": "\t=A1"})):
    eid = str(uuid.uuid4())
    body = dict(entry1, event_id=eid, values=fvalues)
    body.update(change)
    status, out, _ = call("POST", "/api/entry/submit", body)
    check(status == 422 and out.get("code") == "CLB02" and "formula" in json.dumps(out)
          and not stored(eid),
          "%s, which a spreadsheet would run, is not refused: %s %r" % (what, status, out))
for note in ("+A1", "-A1", "\t=A1"):
    status, out, _ = call("POST", "/api/entry/note", {"event_id": e3, "note": note,
                                                      "expect_value_id": note_id(e3)})
    check(status == 422 and "formula" in out["error"],
          "the note %r, which a spreadsheet would run, is set: %s %r" % (note, status, out))
# A plain number may start with "-", as text, a note or a session label.
eid = str(uuid.uuid4())
out = ok("POST", "/api/entry/submit", dict(entry1, event_id=eid, session_label="-3",
                                           values=dict(fvalues, **{remark: "-3"}), note="-0.25"))
check(out["outcome"] == "inserted", "a text that is a plain negative number is refused: %r" % out)
check_csv(p1, "after the entries a spreadsheet would run")

# A correction sends a session time the person did not change as api/entries
# gave it (forms.js occurredText), never as the minute its input shows: the
# server takes that text, and the corrected entry keeps the instant exactly.
ue, uc = str(uuid.uuid4()), str(uuid.uuid4())
ok("POST", "/api/entry/submit", dict(entry1, event_id=ue, session_label="exact " + tag,
                                     occurred_at="2026-11-16T05:30:15.123456-05:00",
                                     values=fvalues, note=None))
given = [e for e in ok("GET", "/api/entries?subject_form=" + sf1)["entries"]
         if str(e["event_id"]) == ue]
check(len(given) == 1 and given[0]["occurred_at"] == "2026-11-16T10:30:15.123456+00:00",
      "api/entries does not give the session time as the page sends it back: %r" % given)
correction = dict(entry1, event_id=uc, supersedes=ue, session_label="exact " + tag,
                  expect_note_value_id=None,
                  occurred_at=given[0]["occurred_at"], values=fvalues, note=None)
out = ok("POST", "/api/entry/submit", correction)
check(out["outcome"] == "inserted", "a correction with the time as given is refused: %r" % out)
check(sql("SELECT a.occurred_at = b.occurred_at FROM lab.event a, lab.event b "
          "WHERE a.event_id = %s AND b.event_id = %s", (ue, uc))[0][0],
      "a correction that left the session time alone moved it")
check(ok("POST", "/api/entry/submit", correction)["outcome"] == "existing",
      "the correction sent again is not 'existing'")

# --------------------------------------------------------------------------
# The colony (forms.md §2.4): pairs, litters, protocols, approved numbers and
# the assignment log, written as the member, each change named against the
# row as the page read it.
# --------------------------------------------------------------------------
col = ok("GET", "/api/colony")
check(col["entered_in"] == "database" and set(col) == {"entered_in", "pairs", "litters", "protocols", "limits", "usage", "assignments", "species",
                   "people", "projects", "next_pup_ids", "pup_id_highest"}, "api/colony answered %r" % sorted(col))
pc, lc, rc = "FCP-" + tag, "FCL-" + tag, "FCR-" + tag


def colony_save(kind, mode, key, values, expect=None):
    body = {"kind": kind, "mode": mode, "key": key, "values": values}
    if expect is not None:
        body["expect"] = expect
    return call("POST", "/api/colony/save", body)


status, out, _ = colony_save("protocol", "add", rc, {"title": "Forms check", "approved_on": "2026-01-02",
                                                      "expires_on": "2026-02-30"})
check(status == 422 and not sql("SELECT 1 FROM lab.protocol WHERE code = %s", (rc,)),
      "a date that does not exist is not refused: %s %r" % (status, out))
status, out, _ = colony_save("protocol", "add", rc, {"title": "Forms check", "expires_on": "2/1/2027"})
check(status == 422 and "YYYY-MM-DD" in out["error"], "a date not written YYYY-MM-DD is taken: %r" % out)
out = ok("POST", "/api/colony/save", {"kind": "protocol", "mode": "add", "key": rc,
                                      "values": {"title": "Forms check", "approved_on": "2026-01-02",
                                                 "expires_on": "2099-01-01"}})
check(out["outcome"] == "added" and out["row"]["expires_on"] == "2099-01-01",
      "a protocol is not added: %r" % out)
status, out, _ = colony_save("protocol", "add", rc, {"title": "again"})
check(status == 409, "a protocol added twice is not refused: %s %r" % (status, out))
status, out, _ = colony_save("protocol", "add", rc + "x", {"code": "y"})
check(status == 400 and "code" in out["error"], "a key among the values is taken: %r" % out)
check(sql("SELECT created_by FROM lab.protocol WHERE code = %s", (rc,))[0][0] == person,
      "the protocol is not recorded as the member's")

ok("POST", "/api/colony/save", {"kind": "pair", "mode": "add", "key": pc,
                                "values": {"dam_subject_id": subject, "arrived_on": "2026-01-05",
                                           "notes": "  "}})
row = [r for r in ok("GET", "/api/colony")["pairs"] if r["pair_code"] == pc][0]
check((row["dam_subject_id"], row["sire_subject_id"], row["arrived_on"], row["notes"])
      == (subject, None, "2026-01-05", None), "the pair reads back as %r" % row)
expect = {k: row[k] for k in ("dam_subject_id", "sire_subject_id", "arrived_on", "retired_on", "notes")}
stale = dict(expect, notes="something else")
status, out, _ = colony_save("pair", "update", pc, {"retired_on": "2026-11-01"}, stale)
check(status == 409 and out["row"]["retired_on"] is None
      and sql("SELECT retired_on FROM lab.breeder_pair WHERE pair_code = %s", (pc,))[0][0] is None,
      "a change named against a stale row is written: %s %r" % (status, out))
out = ok("POST", "/api/colony/save", {"kind": "pair", "mode": "update", "key": pc,
                                      "values": dict(expect, retired_on="2026-11-01"),
                                      "expect": expect})
check(out["outcome"] == "updated" and out["changed"] == ["retired_on"],
      "the pair's retirement is not written alone: %r" % out)
check(sql("SELECT changed_by FROM lab.row_history WHERE table_name = 'breeder_pair' "
          "AND row_key ->> 'pair_code' = %s", (pc,)) == [(member,)],
      "the change is not in lab.row_history as the member's")
out = ok("POST", "/api/colony/save", {"kind": "pair", "mode": "update", "key": pc,
                                      "values": {"retired_on": "2026-11-01"},
                                      "expect": dict(expect, retired_on="2026-11-01")})
check(out["outcome"] == "unchanged", "an unchanged pair is written again: %r" % out)
status, out, _ = colony_save("pair", "update", pc, {"retired_on": "2025-01-01"},
                             dict(expect, retired_on="2026-11-01"))
check(status == 422 and "breeder_pair_dates_ck" in out["error"],
      "the database's refusal is not passed on: %s %r" % (status, out))

status, out, _ = colony_save("litter", "add", lc, {"pair_code": pc, "n_pups": "05"})
check(status == 422 and "plain digits" in out["error"], "a count with a leading zero is taken: %r" % out)
status, out, _ = colony_save("litter", "add", lc, {"pair_code": pc, "claimed_by": "nobody"})
check(status == 400, "a person that is not an id is taken: %r" % out)
ok("POST", "/api/colony/save", {"kind": "litter", "mode": "add", "key": lc,
                                "values": {"pair_code": pc, "litter_number": "1", "born_on": "2026-03-01",
                                           "n_pups": "6", "claimed_by": str(person)}})
lit = [r for r in ok("GET", "/api/colony")["litters"] if r["litter_id"] == lc][0]
check((lit["litter_number"], lit["n_pups"], lit["claimed_by"], lit["births"])
      == ("1", "6", str(person), 0), "the litter reads back as %r" % lit)

# A litter with its pups, in one transaction (lab.fn_add_litter_pups): a pup
# the database refuses takes the litter with it. Their ids are the next
# SUBJ-ID-0123 of the database, and no other is taken.
lc2 = lc + "-2"
proj = sql("SELECT project_id::text FROM lab.subject WHERE subject_id = %s", (subject,))[0][0]
colony = ok("GET", "/api/colony")
check(proj in [p["project_id"] for p in colony["projects"]],
      "api/colony does not list the project")
high = sql("SELECT coalesce(max(right(subject_id, 4)::int), 0) FROM lab.subject "
           "WHERE subject_id ~ '^SUBJ-ID-[0-9]{4}$'")[0][0]
check(colony["pup_id_highest"] == high, "pup_id_highest is %r, not %r" % (colony["pup_id_highest"], high))
pid = ["SUBJ-ID-%04d" % (high + k) for k in range(7)]   # pid[1] is the next
check(len(colony["next_pup_ids"]) == 50 and colony["next_pup_ids"][:6] == pid[1:],
      "api/colony gives %r as the next ids" % colony["next_pup_ids"])
pups = {"project_id": proj, "species_code": "meriones_unguiculatus",
        "pups": [{"subject_id": pid[1], "sex": "F", "birth_weight_g": "2.90"},
                 {"subject_id": pid[2], "sex": "X", "birth_weight_g": None}]}
add2 = {"kind": "litter", "mode": "add", "key": lc2, "pups": pups,
        "values": {"pair_code": pc, "litter_number": "2", "born_on": "2026-05-01", "n_pups": "6"}}
status, out, _ = call("POST", "/api/colony/save", add2)
check(status == 422 and 'has the sex "X"' in out["error"]
      and not sql("SELECT 1 FROM lab.litter WHERE litter_id = %s", (lc2,))
      and not sql("SELECT 1 FROM lab.subject WHERE subject_id = %s", (pid[1],)),
      "a litter whose pup is refused is written in part: %s %r" % (status, out))
pups["pups"][1] = {"subject_id": pid[2], "sex": "U", "birth_weight_g": " "}
for wrong in ([pid[2], pid[3]], [pid[2], pid[1]], [pid[1], pid[3]], [pid[1], "FCS-" + tag], [pid[1], " "]):
    named = [dict(p, subject_id=i) for p, i in zip(pups["pups"], wrong)]
    status, out, _ = call("POST", "/api/colony/save", dict(add2, pups=dict(pups, pups=named)))
    check(status == 409 and out["pup_id_highest"] == high and pid[1] in out["error"]
          and not sql("SELECT 1 FROM lab.litter WHERE litter_id = %s", (lc2,)),
          "pups named %r, not the next ids, are taken: %s %r" % (wrong, status, out))
out = ok("POST", "/api/colony/save", add2)
check([p["subject_id"] for p in out["pups"]] == [pid[1], pid[2]],
      "the pups are not answered: %r" % out)
check(sql("SELECT s.subject_id, s.date_of_birth::text, s.created_by, e.recorded_login, "
          "b.dam_subject_id, b.birth_weight_g::text FROM lab.birth_event b JOIN lab.event e USING (event_id) "
          "JOIN lab.subject s USING (subject_id) WHERE b.litter_id = %s ORDER BY 1", (lc2,))
      == [(pid[1], "2026-05-01", person, member, subject, "2.90"),
          (pid[2], "2026-05-01", person, member, subject, None)],
      "the pups are not stored as given, as the member's")
later = {"litter_id": lc2, "project_id": proj, "species_code": "meriones_unguiculatus",
         "pups": [{"subject_id": pid[3], "sex": "M"}]}
check(len(ok("POST", "/api/colony/pups", later)["pups"]) == 1, "a pup is not added to a litter")
status, out, _ = call("POST", "/api/colony/pups", later)
check(status == 409 and pid[3] in out["error"] and "pup_id_highest" not in out,
      "a request sent twice is not told that its pup is registered: %s %r" % (status, out))
status, out, _ = call("POST", "/api/colony/pups", dict(later, pups=[{"subject_id": "x", "strain": "y"}]))
check(status == 400, "a pup's unknown member is taken: %r" % out)
status, out, _ = call("POST", "/api/colony/save", {"kind": "pair", "mode": "add", "key": pc + "-2",
                                                   "values": {}, "pups": pups})
check(status == 400, "pups are taken with a pair: %r" % out)
lit = [r for r in ok("GET", "/api/colony")["litters"] if r["litter_id"] == lc2][0]
check((lit["n_pups"], lit["births"]) == ("6", 3), "the litter with pups reads back as %r" % lit)
# The sequence is the database's (lab.fn_next_pup_ids): an id written with
# fewer digits counts, and it goes on past four.
for number, taken, following in ((high + 40, "SUBJ-ID-%d" % (high + 40), "SUBJ-ID-%04d" % (high + 41)),
                                 (9999, "SUBJ-ID-9999", "SUBJ-ID-10000")):
    sql("INSERT INTO lab.subject (subject_id, project_id) VALUES (%s, %s)", (taken, p1))
    status, out, _ = call("POST", "/api/colony/pups", dict(later, pups=[{"subject_id": taken}]))
    check(status == 409 and out["pup_id_highest"] == number and out["next_pup_ids"][0] == following
          and following in out["error"], "after %s the next id is not %s: %r" % (taken, following, out))
    out = ok("POST", "/api/colony/pups", dict(later, pups=[{"subject_id": following}]))
    check([p["subject_id"] for p in out["pups"]] == [following], "the pup was registered as %r" % out)
status, out, _ = call("POST", "/api/colony/pups", dict(later, pups=[{"subject_id": "x"}] * 51))
check(status == 422 and "At most 50 pups" in out["error"], "51 pups at once: %s %r" % (status, out))

lim = {"protocol_code": rc, "species_code": "meriones_unguiculatus", "approved_n": "12",
       "note": "letter", "expect": None}
check(ok("POST", "/api/colony/limit", lim)["outcome"] == "added", "the approved number is not added")
status, out, _ = call("POST", "/api/colony/limit", lim)
check(status == 409, "an approved number set twice against none is written: %s %r" % (status, out))
out = ok("POST", "/api/colony/limit", dict(lim, approved_n="15", note=None,
                                           expect={"approved_n": "12", "note": "letter"}))
check(out["outcome"] == "updated" and sql(
    "SELECT approved_n::text || ':' || coalesce(note, '-') FROM lab.protocol_species_limit "
    "WHERE protocol_code = %s", (rc,)) == [("15:-",)], "the approved number is not changed: %r" % out)

aid = ok("POST", "/api/colony/assign", {"subject_id": subject, "protocol_code": rc,
                                        "assigned_on": None, "note": "from the log"})["assignment_id"]
check(sql("SELECT assigned_on, note, assigned_by, assigned_login FROM lab.protocol_assignment "
          "WHERE assignment_id = %s", (aid,)) == [(None, "from the log", person, member)],
      "the assignment is not stored as given, as the member's")
status, out, _ = call("POST", "/api/colony/assign", {"subject_id": subject, "protocol_code": rc})
check(status == 422 and "already on protocol" in out["error"],
      "the protocol the subject is on is assigned again: %s %r" % (status, out))
status, out, _ = call("POST", "/api/colony/withdraw", {"assignment_id": str(aid), "reason": " "})
check(status == 400, "a withdrawal without a reason is taken")
ok("POST", "/api/colony/withdraw", {"assignment_id": str(aid), "reason": "wrong animal"})
a = [r for r in ok("GET", "/api/colony")["assignments"] if r["assignment_id"] == aid][0]
check(a["is_withdrawn"] and not a["is_current"] and a["withdrawal_reason"] == "wrong animal",
      "the withdrawal does not read back: %r" % a)
use = [r for r in ok("GET", "/api/colony")["usage"] if r["protocol_code"] == rc]
check([(u["approved_n"], u["n_ever_assigned"]) for u in use] == [(15, 0)],
      "a withdrawn assignment is counted: %r" % use)

# During the transition from the master log the page is told so, and a write of
# a page that does not know it yet is answered with the database's reason,
# whatever else has changed meanwhile, with nothing written. The approved
# numbers are not the log's.
aid = ok("POST", "/api/colony/assign", {"subject_id": subject, "protocol_code": rc,
                                        "assigned_on": None, "note": None})["assignment_id"]
pair = [r for r in ok("GET", "/api/colony")["pairs"] if r["pair_code"] == pc][0]
expect = {k: pair[k] for k in ("dam_subject_id", "sire_subject_id", "arrived_on", "retired_on", "notes")}
CLOSED = [
    ("/api/colony/save", {"kind": "protocol", "mode": "add", "key": rc + "-n", "values": {}}),
    ("/api/colony/save", {"kind": "pair", "mode": "update", "key": pc, "values": {"notes": "x"},
                          "expect": expect}),
    ("/api/colony/save", {"kind": "pair", "mode": "update", "key": pc, "values": {"notes": "x"},
                          "expect": dict(expect, notes="as it was")}),
    ("/api/colony/save", dict(add2, key=lc2 + "-n")),
    ("/api/colony/pups", later),
    ("/api/colony/assign", {"subject_id": subject, "protocol_code": rc}),
    ("/api/colony/withdraw", {"assignment_id": str(aid), "reason": "x"})]
COUNTS = ("SELECT (SELECT count(*) FROM lab.protocol), (SELECT count(*) FROM lab.breeder_pair), "
          "(SELECT count(*) FROM lab.litter), (SELECT count(*) FROM lab.subject), "
          "(SELECT count(*) FROM lab.event), (SELECT count(*) FROM lab.protocol_assignment), "
          "(SELECT count(*) FROM lab.protocol_assignment_withdrawal), "
          "(SELECT max(history_id) FROM lab.row_history WHERE table_name <> 'colony_entry')")
before = sql(COUNTS)
sql("UPDATE lab.colony_entry SET entered_in = 'master_log' RETURNING 1")
try:
    check(ok("GET", "/api/colony")["entered_in"] == "master_log", "the page is not told of the transition")
    for path, body in CLOSED:
        status, out, _ = call("POST", path, body)
        check(status == 409 and out["code"] == "CLB11" and out["error"].startswith(
            "colony records are entered in the master log until cut-over: ") and out["hint"],
            "%s %r during the transition: %s %r" % (path, body, status, out))
    check(sql(COUNTS) == before, "a refused colony write was stored: %r, %r" % (before, sql(COUNTS)))
    check(ok("POST", "/api/colony/limit", dict(lim, approved_n="16", note=None,
                                               expect={"approved_n": "15", "note": None}))["outcome"]
          == "updated", "the approved number cannot be changed during the transition")
finally:
    sql("UPDATE lab.colony_entry SET entered_in = 'database' RETURNING 1")
ok("POST", "/api/colony/withdraw", {"assignment_id": str(aid), "reason": "the check's own"})

# --------------------------------------------------------------------------
# A template changed while its subjects are being recorded (forms.md §3.1):
# what a publication and a move name, the comparison of two versions, an entry
# on the version it was filled in on, fields filled in later, the lists and the
# plot over mixed versions, and the codebook.
# --------------------------------------------------------------------------
formv = "fc changing " + tag
vw, vc, vc2, vs, vp = ("fc vw " + tag, "fc vcoat " + tag, "fc vcoat2 " + tag, "fc vsed " + tag,
                       "fc vpupil " + tag)
v1 = {"format": 1, "sections": [{"fields": [
    {"widget": "number", "variable": vw, "label": "Weight", "units": "g", "body_weight": True},
    {"widget": "choice", "variable": vc, "label": "Coat", "options": [{"value": "good"}, {"value": "poor"}]},
    {"widget": "choice", "variable": vs, "label": "Sedation",
     "options": [{"value": "1", "label": "light"}, {"value": "2", "label": "deep"}]}]}]}
v2 = {"format": 1, "sections": [{"fields": [
    {"widget": "number", "variable": vw, "label": "Weight", "units": "g"},
    {"widget": "choice", "variable": vc2, "label": "Coat", "options": [{"value": "good"}, {"value": "poor"}]},
    {"widget": "text", "variable": vs, "label": "Sedation"},
    {"widget": "number", "variable": vp, "label": "Pupil", "units": "mm", "min": "0", "max": "9"}]}]}
subs = ["FCV%d-%s" % (n, tag) for n in (1, 2, 3)]
for x in subs:
    sql("INSERT INTO lab.subject (subject_id, project_id) VALUES (%s, %s)", (x, p1))
status, out, _ = call("POST", "/api/form/publish", {"name": formv, "definition": v1})
check(status == 400 and "expect_version" in out["error"], "a publication names no version: %r" % out)
ok("POST", "/api/form/publish", {"name": formv, "label": "FC changing", "definition": v1,
                                 "expect_version": 0, "note": "=first"})
status, out, _ = call("POST", "/api/form/publish", {"name": formv, "definition": v2, "expect_version": 0})
check(status == 409 and out["code"] == "form_changed" and out["changed"] == ["version"]
      and out["now"]["version"] == 1 and "already" in out["error"],
      "a new template under a name that is taken was published: %s %r" % (status, out))
sfv = [ok("POST", "/api/subject-form/add", {"subject_id": x, "form_name": formv, "form_version": 1})
       for x in subs]
check([(r["form_version"], r["existing"]) for r in sfv] == [(1, False)] * 3, "the forms added: %r" % sfv)
sfv = [r["subject_form_id"] for r in sfv]
out = ok("POST", "/api/form/publish", {"name": formv, "definition": v2, "expect_version": 1})
check(out["version"] == 2 and out["on_older_versions"] == 3, "version 2: %r" % out)
# made from version 1 by someone else: refused, with what version 2 changed
mine = json.loads(json.dumps(v1))
mine["sections"][0]["fields"].append({"widget": "text", "variable": "fc mine " + tag})
status, out, _ = call("POST", "/api/form/publish", {"name": formv, "definition": mine, "label": "Mine",
                                                    "expect_label": "FC changing", "expect_version": 1})
check(status == 409 and out["code"] == "form_changed" and out["now"]["version"] == 2
      and {c["change"] for c in out["changes"]} >= {"field_rebound", "type", "field_added", "body_weight_removed"}
      and sql("SELECT max(version), (SELECT label FROM lab.form WHERE name = %s) FROM lab.form_version "
              "WHERE form_name = %s", (formv, formv)) == [(2, "FC changing")],
      "a definition made from an older version: %s %r" % (status, out))
# the label alone: reported, and not written over one that changed meanwhile
out = ok("POST", "/api/form/publish", {"name": formv, "definition": v2, "expect_version": 2,
                                       "label": "FC renamed", "expect_label": "FC changing", "note": "x"})
check(out["is_new"] is False and out["label_changed"] is True, "a changed label is not reported: %r" % out)
status, out, _ = call("POST", "/api/form/publish", {"name": formv, "definition": v2, "expect_version": 2,
                                                    "label": "Other", "expect_label": "FC changing"})
check(status == 409 and out["changed"] == ["label"] and out["now"]["label"] == "FC renamed",
      "a label changed by someone else was replaced: %s %r" % (status, out))
out = ok("GET", "/api/form/changes?name=%s&from=1&to=2" % quote(formv))["changes"]
check([c["change"] for c in out if c["asks"]] == ["body_weight_removed"]
      and any(vc in c["message"] and vc2 in c["message"] for c in out), "the comparison: %r" % out)
out = ok("POST", "/api/form/validate", {"definition": v1, "name": formv, "base_version": 2})
check(out["problems"] == [] and out["changes"], "a draft's changes: %r" % out)

# Moves: each names the version shown; all or none.
status, out, _ = call("POST", "/api/subject-form/update", {"subject_form_id": sfv[0], "form_version": 2})
check(status == 400, "a move names no version: %s %r" % (status, out))
status, out, _ = call("POST", "/api/subject-form/update", {"subject_form_id": sfv[0], "form_version": 9,
                                                           "expect_form_version": 1})
check(status == 422 and "has no version 9" in out["error"], "a version that is not there: %r" % out)
ok("POST", "/api/subject-form/update", {"subject_form_id": sfv[2], "form_version": 2,
                                        "expect_form_version": 1})
status, out, _ = call("POST", "/api/subject-form/update", {"subject_form_id": sfv[2], "form_version": 1,
                                                           "expect_form_version": 1})
check(status == 409 and out["code"] == "version_changed" and out["now"][0]["form_version"] == 2,
      "a stale page moved a form: %s %r" % (status, out))


def on_versions():
    return [r[0] for r in sql("SELECT form_version FROM lab.subject_form WHERE form_name = %s "
                              "ORDER BY subject_id", (formv,))]


def move(version, expects):
    return call("POST", "/api/subject-form/move", {"form_name": formv, "form_version": version, "subject_forms": [
        {"subject_form_id": i, "expect_form_version": e} for i, e in zip(sfv, expects)]})


status, out, _ = move(2, [1, 1, 1])
check(status == 409 and [x["subject_id"] for x in out["now"]] == [subs[2]] and on_versions() == [1, 1, 2],
      "one of the forms was moved meanwhile, and others moved: %s %r" % (status, out))
ev1 = str(uuid.uuid4())
ok("POST", "/api/entry/submit", {"event_id": ev1, "subject_form_id": sfv[0], "form_version": 1,
                                 "occurred_at": "2026-11-14T14:00:00Z", "session_label": "v1 a",
                                 "values": {vw: "70.0", vc: "poor", vs: "2"}})
status, out, _ = move(2, [1, 1, 2])
check(status == 200 and out["moved"] == 3 and on_versions() == [2, 2, 2]
      and sql("SELECT form_version FROM lab.observation_event WHERE event_id = %s", (ev1,)) == [(1,)],
      "the move of several forms: %s %r" % (status, out))
out = ok("GET", "/api/form/usage?name=" + quote(formv))
check([(r["subject_id"], r["form_version"], r["n_entries"]) for r in out["subject_forms"]]
      == [(subs[0], 2, 1), (subs[1], 2, 0), (subs[2], 2, 0)]
      and [(v["version"], v["n_in_use"], v["n_entries"]) for v in out["versions"]] == [(1, 0, 1), (2, 3, 0)],
      "who is on which version: %r" % out)
out = ok("POST", "/api/subject-form/add", {"subject_id": subs[0], "form_name": formv, "form_version": 1})
check(out["existing"] is True and out["form_version"] == 2, "a form that is there already: %r" % out)

# An entry filled in on version 1: refused, then stored on it on purpose.
ev2 = str(uuid.uuid4())
late = {"event_id": ev2, "subject_form_id": sfv[0], "form_version": 1, "occurred_at": "2026-11-15T14:00:00Z",
        "session_label": "v1 b", "values": {vw: "69.0", vs: "1"}}
status, out, _ = call("POST", "/api/entry/submit", late)
check(status == 409 and out["code"] == "form_version_changed" and not stored(ev2),
      "an entry on another version was stored unasked: %s %r" % (status, out))
status, out, _ = call("POST", "/api/entry/submit", dict(late, keep_form_version=False))
check(status == 400 and not stored(ev2), "keep_form_version false: %s %r" % (status, out))
out = ok("POST", "/api/entry/submit", dict(late, keep_form_version=True))
check(out["outcome"] == "inserted" and ok("POST", "/api/entry/submit", dict(late, keep_form_version=True))
      ["outcome"] == "existing" and sql("SELECT form_version FROM lab.observation_event WHERE event_id = %s",
                                        (ev2,)) == [(1,)], "an entry kept on its version: %r" % out)
status, out, _ = call("POST", "/api/entry/submit", dict(late, event_id=str(uuid.uuid4()), form_version=2,
                                                        subject_form_id=sfv[2], keep_form_version=True))
check(status == 200, "keep_form_version on the version in use: %s %r" % (status, out))
status, out, _ = call("POST", "/api/entry/submit", dict(late, event_id=str(uuid.uuid4()), form_version=7,
                                                        keep_form_version=True))
check(status == 422 and "has never used version 7" in out["error"], "a version never used: %r" % out)

# A correction fills in a field version 2 added; the entry stays on version 1.
later = ok("GET", "/api/form?name=%s&version=1" % quote(formv))["later_fields"]
check([(r["variable"], r["form_version"]) for r in later] == [(vc2, 2), (vp, 2)],
      "the fields added since version 1: %r" % later)
ev3 = str(uuid.uuid4())
corr = {"event_id": ev3, "subject_form_id": sfv[0], "supersedes": ev1, "expect_note_value_id": None,
        "occurred_at": "2026-11-14T14:00:00Z", "session_label": "v1 a", "values": {vw: "70.0", vc: "poor", vs: "2"}}
status, out, _ = call("POST", "/api/entry/submit", dict(corr, added={vp: "10"}))
check(status == 422 and out["problems"] == [{"field": vp, "problem": "10 is above the maximum, 9"}],
      "an added value out of range: %s %r" % (status, out))
ok("POST", "/api/entry/submit", dict(corr, added={vp: "3.10"}))
out = ok("GET", "/api/entries?subject_form=" + sfv[0])
check([c["title"] for c in out["columns"]] == ["Weight", "Coat", "Sedation", "Pupil"]
      and [c["variable"] for c in out["columns"]] == [vw, vc, vs, vp]
      and out["versions"]["1"] == {"variables": [vw, vc, vs], "labels": {vs: {"1": "light", "2": "deep"}}}
      and [e["field_values"].get(vp) for e in out["entries"]] == [None, "3.10"],
      "the list over one version with a value filled in later: %r" % out)
ev4 = str(uuid.uuid4())
ok("POST", "/api/entry/submit", {"event_id": ev4, "subject_form_id": sfv[0], "form_version": 2,
                                 "occurred_at": "2026-11-16T14:00:00Z", "session_label": "v2 a",
                                 "values": {vw: "55", vc2: "good", vs: "asleep", vp: "2"}})
out = ok("GET", "/api/entries?subject_form=" + sfv[0])
check([c["title"] for c in out["columns"]]
      == ["Weight", "Coat · " + vc, "Sedation", "Coat · " + vc2, "Pupil"],
      "two fields of one label in the list: %r" % out["columns"])
# the newest entry is on a version without a body weight, the latest weight older
for path in ("/api/subject?subject=" + subs[0], "/api/context?subject_form=" + sfv[0]):
    out = ok("GET", path)
    check(out["latest_weight"]["value"] == "69.0" and out["weight_unmarked"]["event_id"] == ev4
          and out["weight_unmarked"]["form_version"] == 2, "a weight that is not compared: %r" % out)
# the plot: a choice that became text is still drawn, each value under its version's label
status, out, _ = series(sfv[0], vs)
check(status == 200 and [(p["value"], p["label"], p["form_version"]) for p in out["series"][0]["points"]]
      == [("2", "deep", 1), ("1", "light", 1), ("asleep", None, 2)], "a choice made text: %s %r" % (status, out))
status, out, _ = series(sfv[0], vp)
check([(p["value"], p["asked"]) for p in out["series"][0]["points"]]
      == [("3.10", False), (None, False), ("2", True)], "what was not asked: %r" % out)
check([f["title"] for f in ok("GET", "/api/context?subject_form=" + sfv[0])["plot"]["fields"]]
      == ["Weight", "Coat · " + vc, "Sedation", "Coat · " + vc2, "Pupil"], "the plot's titles")
v3 = json.loads(json.dumps(v2))
v3["sections"][0]["fields"][2] = {"widget": "choice", "variable": vs, "label": "Sedation",
                                  "options": [{"value": "1", "label": "light"}, {"value": "2", "label": "mild"},
                                              {"value": "3", "label": "deep"}]}
ok("POST", "/api/form/publish", {"name": formv, "definition": v3, "expect_version": 2, "note": "three levels"})
opts = {o["value"]: o for o in series(sfv[0], vs)[1]["variable"]["options"]}
check(opts["2"]["label"] == "mild" and opts["2"]["labels"]
      == [{"label": "deep", "versions": [1]}, {"label": "mild", "versions": [3]}] and "labels" not in opts["1"],
      "a code with two labels: %r" % opts)

# The CSV's heading follows a move with no new entry, and the codebook says
# what each version's fields and codes meant.
folder = os.path.join(csv_root, csv_export.sanitize_component("Forms check " + tag))


def table(name):
    try:
        with open(os.path.join(folder, name), encoding="utf-8-sig", newline="") as fh:
            return list(csv.reader(fh))
    except OSError:
        return [[]]


third = subs[1] + ".csv"
extra = "fc vextra " + tag
v4 = json.loads(json.dumps(v3))
v4["sections"][0]["fields"].append({"widget": "number", "variable": extra, "units": "ml"})
wait_for(lambda: table(third)[0][-1:] == [vp + " (mm)"], "the CSV of a moved form: %r" % table(third)[0])
ok("POST", "/api/form/publish", {"name": formv, "definition": v4, "expect_version": 3})
ok("POST", "/api/subject-form/update", {"subject_form_id": sfv[1], "form_version": 4, "expect_form_version": 2})
wait_for(lambda: table(third)[0][-1:] == [extra + " (ml)"], "the CSV was not rewritten after a move")


def codes(version):
    rows = table(csv_export.CODEBOOK)
    return [dict(zip(rows[0], r)) for r in rows[1:]
            if r[0] == formv and r[2] == str(version)] if rows[0] else []


wait_for(lambda: codes(4), "the codebook was not written")
check([(r["Column"], r["Value"], r["Value label"]) for r in codes(1)]
      == [(vw + " (g)", "", ""), (vc, "good", "good"), (vc, "poor", "poor"), (vs, "1", "light"), (vs, "2", "deep")]
      and [r["Value label"] for r in codes(3) if r["Variable"] == vs] == ["light", "mild", "deep"]
      and codes(1)[0]["Version note"] == "'=first" and codes(1)[0]["Body weight"] == "yes"
      and codes(2)[0]["Body weight"] == "no" and codes(2)[-1]["Maximum"] == "9",
      "the codebook: %r" % codes(1))
with open(os.path.join(folder, csv_export.CODEBOOK), "a", encoding="utf-8") as fh:
    fh.write("edited by hand\r\n")
proc = rebuild()
check(proc.returncode == 0 and codes(4) and codes(4)[-1]["Variable"] == extra
      and table(csv_export.CODEBOOK)[-1] != ["edited by hand"]
      and any(n.startswith("_codebook.edited-") for n in os.listdir(folder)),
      "an edited codebook was written over: %s %r" % (proc.stdout, os.listdir(folder)))

# A variable a form in use stores a field under is not retired.
status, out, _ = call("POST", "/api/subject-form/add", {"subject_id": subs[0], "form_name": formv,
                                                        "project_id": str(p2), "form_version": 9})
check(status == 422 and out["error"] == "form %s has no version 9" % formv, "a missing version: %r" % out)
try:
    sql("UPDATE lab.variable SET retired_at = now() WHERE name = %s", (vp,))
    check(False, "a variable of a form in use was retired")
except psycopg.Error as exc:
    check("form %s stores a field under it, and 3 subject forms use it" % formv in str(exc), str(exc))

# --------------------------------------------------------------------------
# A change of a note names the note it replaces (expect_value_id): one made
# against a note someone has changed since writes nothing and is answered 409
# with the note as it now is.
# --------------------------------------------------------------------------
en, en2 = str(uuid.uuid4()), str(uuid.uuid4())
ok("POST", "/api/entry/submit", dict(entry1, event_id=en, values=fvalues, note="first",
                                     session_label="note check",
                                     occurred_at="2026-11-20T15:00:00.000Z"))
ok("POST", "/api/entry/submit", dict(entry1, event_id=en2, values=fvalues, note=None,
                                     session_label="note check 2",
                                     occurred_at="2026-11-21T15:00:00.000Z"))
listed = {str(e["event_id"]): e for e in ok("GET", "/api/entries?subject_form=" + sf1)["entries"]}
shown = listed[en]["note_value_id"]
check(shown is not None and shown == note_id(en) and listed[en]["note"] == "first"
      and listed[en2]["note_value_id"] is None and note_id(en2) is None,
      "api/entries does not name each entry's note: %r, %r" % (listed[en], listed[en2]))
# the note it replaces must be named
for body in ({"event_id": en, "note": "x"}, {"event_id": en, "note": "x", "expect_value_id": "7"},
             {"event_id": en, "note": "x", "expect_value_id": True},
             {"event_id": en, "note": "x", "expect_value_id": [shown]}):
    status, out, _ = call("POST", "/api/entry/note", body)
    check(status == 400 and "expect_value_id" in out["error"] and note_id(en) == shown,
          "a note change that does not name the note it replaces: %s %r" % (status, out))
# someone else changes it; the change made against the note shown is refused
sql("SELECT lab.fn_set_entry_note(%s, 'Written by someone else.')", (en,))
theirs = note_id(en)
status, out, _ = call("POST", "/api/entry/note", {"event_id": en, "note": "Mine, hours later.",
                                                  "expect_value_id": shown})
now = out.get("note_now") if isinstance(out, dict) else None
check(status == 409 and now and now["value_id"] == theirs and now["note"] == "Written by someone else."
      and now["set_login"] == admin.info.user and set(now) == {"value_id", "note", "set_at",
                                                                "set_login", "set_by"}
      and "has changed since" in out["error"],
      "a note changed by someone else since is not answered 409 with it: %s %r" % (status, out))
check(note_id(en) == theirs and [r[1] for r in note_log(en)] == ["first", "Written by someone else."],
      "the refused note change wrote something: %r" % note_log(en))
# the same text as the note now is: nothing to decide, nothing written (a
# change sent twice, its first answer lost)
out = ok("POST", "/api/entry/note", {"event_id": en, "note": "Written by someone else.",
                                     "expect_value_id": shown})
check(out["outcome"] == "unchanged" and out["note_value_id"] == theirs and note_id(en) == theirs,
      "the note as it already is, sent against an older one: %r" % out)
# naming the note as it now is, the person's decision, writes
out = ok("POST", "/api/entry/note", {"event_id": en, "note": "Mine, hours later.",
                                     "expect_value_id": theirs})
check(out["outcome"] == "set" and out["note_value_id"] == note_id(en) != theirs
      and note_log(en)[-1] == ("set", "Mine, hours later.", member),
      "the note change that names the current note: %r %r" % (out, note_log(en)))
mine = note_id(en)
# cleared by someone else: a clearing row is a change too
sql("SELECT lab.fn_set_entry_note(%s, NULL)", (en,))
status, out, _ = call("POST", "/api/entry/note", {"event_id": en, "note": "After the clearing.",
                                                  "expect_value_id": mine})
check(status == 409 and out["note_now"]["note"] is None and out["note_now"]["value_id"] == note_id(en)
      and note_log(en)[-1][0] == "unset",
      "a note cleared by someone else since: %s %r" % (status, out))
out = ok("POST", "/api/entry/note", {"event_id": en, "note": " ", "expect_value_id": mine})
check(out["outcome"] == "unchanged", "clearing a note that is cleared already: %r" % out)
# an entry that never had a note: null names "none"
status, out, _ = call("POST", "/api/entry/note", {"event_id": en2, "note": "x", "expect_value_id": 1})
check(status == 409 and out["note_now"] == {"value_id": None, "note": None, "set_at": None,
                                            "set_login": None, "set_by": None}
      and note_id(en2) is None, "a note id named for an entry without a note: %s %r" % (status, out))
out = ok("POST", "/api/entry/note", {"event_id": en2, "note": "The first note.",
                                     "expect_value_id": None})
check(out["outcome"] == "set" and out["note_value_id"] == note_id(en2), "a first note: %r" % out)
status, out, _ = call("POST", "/api/entry/note", {"event_id": en2, "note": "A second first note.",
                                                  "expect_value_id": None})
check(status == 409 and out["note_now"]["note"] == "The first note.",
      "a first note written over another first note: %s %r" % (status, out))
# The comparison is made under the lock the write takes: a change that
# arrives while someone else's is not committed yet waits for it and is then
# refused, never written over it.
first2 = note_id(en2)
other = psycopg.connect()
answer = {}
try:
    other.execute("SELECT lab.fn_set_entry_note(%s, 'Not committed yet.')", (en2,))
    worker = threading.Thread(target=lambda: answer.update(zip(("status", "out"), call(
        "POST", "/api/entry/note", {"event_id": en2, "note": "Sent meanwhile.",
                                    "expect_value_id": first2})[:2])))
    worker.start()
    worker.join(1.5)
    check(worker.is_alive() and not answer,
          "a note change did not wait for the one being written: %r" % answer)
    other.commit()
    worker.join(30)
finally:
    other.close()
check(answer.get("status") == 409 and answer["out"]["note_now"]["note"] == "Not committed yet."
      and [r[1] for r in note_log(en2)] == ["The first note.", "Not committed yet."],
      "a note change made while another was being written: %r %r" % (answer, note_log(en2)))
# an id that is no entry: the database's reason, not "has changed"
status, out, _ = call("POST", "/api/entry/note", {"event_id": str(uuid.uuid4()), "note": "x",
                                                  "expect_value_id": 3})
check(status != 409 and status >= 400 and "note_now" not in out,
      "a note for an id that is no entry: %s %r" % (status, out))
# (the file follows the server's own writes: one more, naming the note as it is)
out = ok("POST", "/api/entry/note", {"event_id": en2, "note": "Decided.",
                                     "expect_value_id": note_id(en2)})
check(out["outcome"] == "set" and out["csv"]["status"] == "queued", "the decided note: %r" % out)
check_csv(p1, "after the note changes")

# A login the administrator disables (ALTER ROLE ... NOLOGIN, the offboarding
# of the deployment guides), whose password expires, or that leaves lab_rw,
# loses its session at the next request, whatever it asks for: nothing is
# done, the connection is closed, and the other sessions go on.
jar3 = http.cookiejar.CookieJar()
opener3 = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar3))
asks = [("GET", "/api/forms", None), ("GET", "/api/session", None),
        ("POST", "/api/entry/submit", dict(entry1, session_label="offboarded " + tag))]
for off, on in (("ALTER ROLE %s NOLOGIN", "ALTER ROLE %s LOGIN"),
                ("ALTER ROLE %s VALID UNTIL '2020-01-01'", "ALTER ROLE %s VALID UNTIL 'infinity'"),
                ("REVOKE lab_rw FROM %s", "GRANT lab_rw TO %s")):
    for method, path, body in asks:
        status, out, _ = call("POST", "/api/login", {"login": member2, "password": password},
                              client=opener3)
        check(status == 200, "signing in before %s failed: %r" % (off, out))
        status, out, _ = call("GET", "/api/forms", client=opener3)
        check(status == 200, "a member's request failed: %r" % out)
        token3 = jar_token(jar3)
        conn3 = app.sessions.peek(token3).conn
        body = body and dict(body, event_id=str(uuid.uuid4()))
        sql(off % member2)
        try:
            status, out, hdrs = call(method, path, body, client=opener3, login=member2)
            if path == "/api/session":
                check(status == 200 and out == signed_out, "api/session after %s: %s %r" % (off, status, out))
            else:
                check(status == 401 and out.get("signed_out") and member2 in out["error"]
                      and "disabled it" in out["error"], "%s after %s: %s %r" % (path, off, status, out))
            check("Max-Age=0" in hdrs.get("Set-Cookie", "") and SLOGIN not in hdrs,
                  "the answer after %s still states a session: %s" % (off, dict(hdrs)))
            check(app.sessions.peek(token3) is None and until(lambda: conn3.closed),
                  "the session goes on after " + off)
            check(body is None or not sql("SELECT 1 FROM lab.event WHERE event_id = %s", (body["event_id"],)),
                  "an entry was recorded after " + off)
        finally:
            sql(on % member2)
check(call("GET", "/api/forms")[0] == 200, "another member's session ended too")

# Sign-out ends the session, and its answer states none.
status, out, hdrs = call("POST", "/api/logout", {})
check(status == 200 and SLOGIN not in hdrs and SLEFT not in hdrs,
      "the sign-out still states a session: %s" % dict(hdrs))
status, _, _ = call("GET", "/api/forms")
check(status == 401, "the session survived sign-out")

httpd.shutdown()
shutil.rmtree(csv_root, ignore_errors=True)
# The logins own nothing and may go; their names stay in the rows they wrote.
sql("UPDATE lab.person SET db_login = NULL WHERE person_id = %s", (person,))
sql("DROP ROLE %s" % member)
sql("DROP ROLE %s" % member2)
sql("DROP ROLE %s" % reader)
print("check_forms_server: OK (sign-in, templates, subject forms, entries, corrections, notes, "
      "a note changed by someone else meanwhile, "
      "withdrawal, the CSV files, the plot's series, the tags, the locked projects, the baseline weight, the latest "
      "weight, the colony, the formula rule, the service worker, the session's stated end, a login disabled during its session, the template "
      "version of an entry, a template changed during a project, the codebook and the rebuild's status file)")

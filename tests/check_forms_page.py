#!/usr/bin/env python3
"""Drive the forms page (web/forms/) in a headless browser, end to end.

tests/check_forms_server.py checks the server through its API; this check
loads forms.html / forms.js / forms.css in a real browser and uses the page
as a person does. Run it as a superuser (it creates two throw-away member
logins) against a database that has schema.sql and grants.sql applied and
that this check may write to (it commits rows; use a throw-away database):

    createdb lab_formspage
    psql -X -q -d lab_formspage -f design_docs/schema.sql -f design_docs/grants.sql
    PGDATABASE=lab_formspage python tests/check_forms_page.py

It needs psycopg and Playwright with a Chromium browser:

    pip install psycopg[binary] playwright
    playwright install chromium        (or use an installed browser: --channel msedge)

The connection is the PG* environment's. The server must ask the member
logins for their password (scram-sha-256 or md5 in pg_hba.conf, not trust):
with trust a wrong password signs in, and the sign-in check fails.

The check starts web/forms/server.py as a process of its own on a free port
of 127.0.0.1 (--insecure-cookie, a temporary CSV root), makes two member
logins in lab_rw with person rows, a project, subjects and templates (all
under a random tag, so a run does not see the rows of an earlier one), and
drives the page in the browser, which is always headless unless --visible is
given. Every check prints one line (ok / FAIL / SKIP), and the last line is
"check_forms_page: OK (...)" or "check_forms_page: FAILED (...)"; the exit
code is 0 only when nothing failed, 2 when the check could not start. The
server is always stopped and the logins dropped.

Assertions read what the database stores back as text with SQL, what the
page shows, and (where the claim is about what is sent) the request bodies.
What it covers: sign-in and sign-out; the template builder; an entry with
every field type, and its CSV; the refusals (1e3, text a spreadsheet would
run as a formula); tags, and that a typed tag is folded in A-Z only; a note
changed by someone else before a queued change of it is sent; the hour the
clocks pass twice and the hour they leave out, in the session time and in a
date-and-time field; a project locked and unlocked; the baseline weight and a change made elsewhere
meanwhile; the weight colours at 85% and 80%; the plot; the keyboard
shortcuts; Discard and other writers of the outbox while a send is on its
way; an answer that arrives after a later pick; a send that never answers
(the page's clock is moved, not waited for); a correction that leaves a
stored time as it is; a sign-in in another tab; the page with the server
unreachable (the service worker, the stated end of the sign-in, one send
after reconnection); Send now; Import (JSON); a CSV file locked as Excel
locks it (Windows only), and a CSV folder that does not answer; Save pressed
twice, an empty form, a refused entry saved again, and going on to the next
animal while a save is on its way; a correction of an entry whose note or
tags were changed meanwhile, or that was withdrawn; a change of tags someone
else changed meanwhile; the range of a date field and of the session
time; every way of leaving a form, or a template being built, with something
typed in it; the approved numbers of one species after another; a shortcut
pressed over a dialog; an entry the server fails on, and the ones after it;
what is left on the page after a sign-out or the end of a sign-in; a login
disabled while the page is open; the ids of pups; a template changed during
a project (two publishers, what a draft changes, who is on which version and
the move of several, an entry caught by a move, fields filled in later, the
list and the plot over versions, a weight on a version without the mark); the
Markdown in a template's texts; the network dropping and coming back; and that the
browser's console and the server's log stay clean (no script error, no CSP
violation, no traceback).

It does not look at the layout, and not at what only a second program shows
(a client's tag filter, the husbandry grid): design_docs/testing-locally.md
§4.1 keeps those for a person.

Options:
  --only a,b          run only these checks (setup always runs)
  --channel NAME      an installed browser instead of Playwright's Chromium
                      (msedge, chrome)
  --visible           show the browser's windows (default: headless)
  --forms-js FILE     serve FILE in place of forms.js (a negative control: e.g.
                      the forms.js before a change); service workers are
                      blocked then, so the offline checks are skipped
  --work-dir DIR      keep the server's log, the CSV files and the downloads
                      in DIR (default: a temporary folder, removed after a
                      run without a failure)
  --verbose           the time of each check, and tracebacks
"""
import argparse
import csv
import datetime as dt
import decimal
import glob
import http.cookiejar
import json
import logging
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid

try:
    import psycopg
    from playwright.sync_api import expect, sync_playwright
except ImportError as e:
    sys.stderr.write("check_forms_page: %s. It needs psycopg and Playwright: pip install "
                     "\"psycopg[binary]\" playwright, then: playwright install chromium\n" % e)
    sys.exit(2)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "web", "forms"))
import csv_export  # noqa: E402  (its lock on the CSV root)

ZONE = "America/New_York"
BASE = ""          # the server's address, set by main() once its port is chosen
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Skip(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def port_open(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


# ===========================================================================
# The forms server: a process of its own, so that it can be stopped and
# started again under the page (the offline checks). Its connection is the
# PG* environment's, which is also the login it rewrites waiting CSV files as.
# ===========================================================================
class Server:
    def __init__(self, port, csv_root, log_path):
        self.port, self.csv_root, self.log_path = port, csv_root, log_path
        self.proc = None
        self.log = None
        self.extra = []                        # more options of server.py

    def start(self):
        if port_open(self.port):
            raise RuntimeError("port %d is in use" % self.port)
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        self.log = open(self.log_path, "a", encoding="utf-8")
        self.log.write("\n===== start %s =====\n" % dt.datetime.now().isoformat())
        self.log.flush()
        self.proc = subprocess.Popen(
            [sys.executable, os.path.join(REPO, "web", "forms", "server.py"), "--port", str(self.port),
             "--csv-root", self.csv_root, "--insecure-cookie"] + self.extra,
            env=env, stdout=self.log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            creationflags=NOWIN)
        end = time.monotonic() + 30
        while time.monotonic() < end:
            if self.proc.poll() is not None:
                raise RuntimeError("the forms server exited; see %s" % self.log_path)
            try:
                with urllib.request.urlopen(BASE + "api/session", timeout=2) as r:
                    if r.status == 200:
                        return
            except Exception:
                time.sleep(0.2)
        raise RuntimeError("the forms server did not answer; see %s" % self.log_path)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
        end = time.monotonic() + 10
        while port_open(self.port) and time.monotonic() < end:
            time.sleep(0.1)
        if self.log:
            self.log.close()
            self.log = None


# ===========================================================================
# A client of the server's API, for setup (as a member, through the server)
# ===========================================================================
class Api:
    def __init__(self, login, password):
        self.login, self.password = login, password
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, body=None):
        h = {"X-CarasLab-Forms": "1", "Origin": BASE.rstrip("/"), "Content-Type": "application/json",
             "X-CarasLab-Login": urllib.parse.quote(self.login, safe="")}
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
        try:
            with self.opener.open(req, timeout=30) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode() or "null")

    def ok(self, method, path, body=None):
        st, out = self.call(method, path, body)
        if st == 401 and path != "api/login":     # the offline checks started the server again
            self.sign_in()
            st, out = self.call(method, path, body)
        check(st == 200, "setup: %s %s answered %s: %r" % (method, path, st, out))
        return out

    def sign_in(self):
        self.ok("POST", "api/login", {"login": self.login, "password": self.password})

    def entry(self, sf, occurred, values, note=None, label=None, supersedes=None, tags=None):
        body = {"event_id": str(uuid.uuid4()), "subject_form_id": sf, "occurred_at": occurred,
                "session_label": label or occurred[:16].replace("T", " "), "values": values, "note": note,
                "supersedes": supersedes, **({"expect_note_value_id": None} if supersedes else {}),
                "entered_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")}
        if tags is not None:
            body["tags"] = tags
        out = self.ok("POST", "api/entry/submit", body)
        check(out["outcome"] in ("recorded", "existing", "corrected") or out["outcome"], "setup entry: %r" % out)
        return body["event_id"]


DEF_ALL = {"format": 1, "header": [{"item": "project"}, {"item": "latest_weight"}, {"item": "last_entry"}],
           "sections": [{"fields": [
               {"widget": "number", "variable": "fp volume", "label": "Volume", "units": "ml", "min": "0"},
               {"widget": "integer", "variable": "fp count", "label": "Count"},
               {"widget": "text", "variable": "fp remark", "label": "Remark"},
               {"widget": "longtext", "variable": "fp story", "label": "Story"},
               {"widget": "choice", "variable": "fp grade", "label": "Grade",
                "options": [{"value": "a"}, {"value": "b"}, {"value": "c"}]},
               {"widget": "yesno", "variable": "fp ok", "label": "OK"},
               {"widget": "date", "variable": "fp day", "label": "Day"},
               {"widget": "time", "variable": "fp clock", "label": "Clock"},
               {"widget": "datetime", "variable": "fp moment", "label": "Moment"}]}],
           "tags": ["tag:fp_formtag"]}
DEF_WEIGHT = {"format": 1, "header": [{"item": "latest_weight"}],
              "sections": [{"fields": [{"widget": "number", "variable": "fp body weight", "label": "Body weight",
                                        "units": "g", "body_weight": True}]}]}
DEF_SECOND = {"format": 1, "sections": [{"fields": [{"widget": "number", "variable": "fp other",
                                                      "label": "Other"}]}]}
DEF_PLOT = {"format": 1, "sections": [{"fields": [
    {"widget": "number", "variable": "fp level", "label": "Level", "units": "ml"},
    {"widget": "yesno", "variable": "fp flag", "label": "Flag"}]}]}

# A template changed during a project (_versioned): version 2 has no body-weight
# mark, stores the coat elsewhere, gives the code 2 another meaning, asks for the
# pupil and no longer for the remark.
FV_1 = {"format": 1, "header": [{"item": "latest_weight"}], "sections": [{"fields": [
    {"widget": "number", "variable": "fv weight", "label": "Weight", "units": "g", "body_weight": True},
    {"widget": "choice", "variable": "fv coat", "label": "Coat", "options": [{"value": "good"}, {"value": "poor"}]},
    {"widget": "choice", "variable": "fv sedation", "label": "Sedation",
     "options": [{"value": "1", "label": "light"}, {"value": "2", "label": "deep"}]},
    {"widget": "text", "variable": "fv remark", "label": "Remark"}]}]}
FV_2 = {"format": 1, "header": [{"item": "latest_weight"}], "sections": [{"fields": [
    {"widget": "number", "variable": "fv weight", "label": "Weight", "units": "g"},
    {"widget": "choice", "variable": "fv coat condition", "label": "Coat", "options": [{"value": "good"}, {"value": "bad"}]},
    {"widget": "choice", "variable": "fv sedation", "label": "Sedation",
     "options": [{"value": "1", "label": "light"}, {"value": "2", "label": "mild"}, {"value": "3", "label": "deep"}]},
    {"widget": "number", "variable": "fv pupil", "label": "Pupil", "units": "mm", "max": "9"}]}]}

# Pages: in the browser, before the page's own script. Records every toast
# the page shows (one element, overwritten) and every CSP violation.
INIT_JS = r"""
window.__toasts = [];
document.addEventListener("securitypolicyviolation", (e) => {
  console.error("CSP-VIOLATION " + e.violatedDirective + " " + e.blockedURI);
});
document.addEventListener("DOMContentLoaded", () => {
  const t = document.getElementById("toast");
  if (!t) return;
  new MutationObserver(() => {
    const s = t.textContent;
    if (!t.hidden && s && window.__toasts[window.__toasts.length - 1] !== s) window.__toasts.push(s);
  }).observe(t, { childList: true, characterData: true, subtree: true, attributes: true });
});
"""

OUTBOX_JS = r"""
async () => {
  const db = await new Promise((res, rej) => { const r = indexedDB.open("caraslab-forms", 1); r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });
  const items = await new Promise((res) => { const r = db.transaction("outbox").objectStore("outbox").getAll(); r.onsuccess = () => res(r.result); });
  db.close(); return items;
}"""
CONTEXT_STORE_JS = r"""
async () => {
  const db = await new Promise((res, rej) => { const r = indexedDB.open("caraslab-forms-context", 1); r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });
  const items = await new Promise((res) => { const r = db.transaction("context").objectStore("context").getAll(); r.onsuccess = () => res(r.result); });
  db.close(); return items.map((x) => x.key);
}"""
# Another writer of the outbox that does not take the outbox lock (a tab of a
# browser without Web Locks): DELETE or PUT an item directly.
OUTBOX_WRITE_JS = r"""
async ([op, item]) => {
  const db = await new Promise((res, rej) => { const r = indexedDB.open("caraslab-forms", 1); r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });
  await new Promise((res, rej) => { const tx = db.transaction("outbox", "readwrite"); const st = tx.objectStore("outbox");
    if (op === "delete") st.delete(item.id); else st.put(item); tx.oncomplete = res; tx.onerror = () => rej(tx.error); });
  db.close(); return true;
}"""
# A POST from the page, with the page's cookie, as the page would send it.
POST_JS = r"""
async ([path, body, login]) => {
  const r = await fetch(path, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json",
    "X-CarasLab-Forms": "1", "X-CarasLab-Login": encodeURIComponent(login) }, body: JSON.stringify(body) });
  let data = null; try { data = await r.json(); } catch (e) {}
  return { status: r.status, data };
}"""
GET_JS = r"""
async (path) => { const r = await fetch(path, { credentials: "same-origin" }); return { status: r.status, data: await r.json() }; }"""


# ===========================================================================
# The run
# ===========================================================================
class Run:
    def __init__(self, args):
        self.args = args
        self.tag = secrets.token_hex(3)
        self.A = "fp_a_" + self.tag
        self.B = "fp_b_" + self.tag
        self.PW = "pw-" + secrets.token_hex(8)
        self.run_dir = args.work_dir
        self.hw = "fp_hw_" + self.tag          # the tag the tag check makes
        self.console = []          # (page label, type, text)
        self.results = []          # (status, name, why)
        self.server = None
        self.db = None
        self.subjects = {}

    # ---------------------------------------------------------------- db
    def sql(self, q, params=()):
        cur = self.db.execute(q, params)
        return cur.fetchall() if cur.description else None

    def entries_of(self, sid):
        return self.sql("SELECT event_id::text, occurred_at::text, field_values, note, tags, recorded_login, "
                        "supersedes::text, session_label FROM lab.observation_active WHERE subject_id = %s "
                        "ORDER BY occurred_at, event_id", (sid,))

    def connections(self, login):
        return self.sql("SELECT count(*) FROM pg_stat_activity WHERE usename = %s", (login,))[0][0]

    def drop_logins(self):
        """The two member logins, once the server (their connections) is stopped.
        Their rows stay, under the names: this is a throw-away database."""
        db = self.db
        if db is None or db.closed:
            return
        for login in (self.A, self.B):
            try:
                db.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = %s", (login,))
                db.execute('DROP ROLE IF EXISTS "%s"' % login)
            except psycopg.Error as e:
                print("     note: login %s was not dropped: %s" % (login, " ".join(str(e).split())), flush=True)
        db.close()

    # ---------------------------------------------------------------- setup
    def form(self, name):
        """The template's name in the database: a run has templates of its own."""
        return "%s %s" % (name, self.tag)

    def publish(self, name, definition, label=None):
        """A new version of the template, made from the newest; its number."""
        now = self.sql("SELECT coalesce(max(version), 0) FROM lab.form_version WHERE form_name = %s", (self.form(name),))[0][0]
        return self.api.ok("POST", "api/form/publish", {"name": self.form(name), "label": label, "definition": definition,
                                                        "expect_version": now})["version"]

    def move(self, key, name, version):
        """The subject's form onto a version, as someone else at another page."""
        sf = self.sf[(key, name)]
        now = self.sql("SELECT form_version FROM lab.subject_form WHERE subject_form_id = %s", (sf,))[0][0]
        self.api.ok("POST", "api/subject-form/update", {"subject_form_id": sf, "form_version": version,
                                                        "expect_form_version": now})

    def setup(self):
        self.db = psycopg.connect(autocommit=True)
        self.db.execute("SET TimeZone = 'UTC'")
        for login, name in ((self.A, "FP Alpha"), (self.B, "FP Beta")):
            self.sql("CREATE ROLE %s LOGIN PASSWORD '%s' IN ROLE lab_rw" % (login, self.PW))
            self.sql("INSERT INTO lab.person (full_name, db_login) VALUES (%s, %s)", (name + " " + self.tag, login))
        self.project = "FP project " + self.tag
        self.project_id = self.sql("INSERT INTO lab.project (name) VALUES (%s) RETURNING project_id::text",
                                   (self.project,))[0][0]
        for key in ("A", "B", "Q", "U", "W", "G", "P", "R", "K", "D", "H", "C", "X", "O", "Y", "N", "I", "L", "V",
                    "T", "E", "Z", "M", "J", "S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8",
                    "T1", "T2", "T3", "T4", "T5", "U1", "U2", "U3", "U4", "U5"):
            sid = "FP%s-%s" % (key, self.tag)
            self.subjects[key] = sid
            self.sql("INSERT INTO lab.subject (subject_id, project_id, species_code, sex, strain, date_of_birth) "
                     "VALUES (%s, %s, 'meriones_unguiculatus', 'F', 'wild type', '2026-01-02')",
                     (sid, self.project_id))
        S = self.subjects
        self.sql("SELECT lab.fn_set_variable('subject', %s, 'baseline weight', 70, p_units => 'g')", (S["W"],))
        self.sql("SELECT lab.fn_set_variable('subject', %s, 'baseline weight', 70)", (S["G"],))
        self.csv_root = os.path.join(self.run_dir, "csv")
        self.server = Server(self.args.port, self.csv_root, os.path.join(self.run_dir, "forms_server.log"))
        self.server.start()
        api = self.api = Api(self.A, self.PW)
        api.sign_in()
        for name, label, d in (("fp all", "FP all types", DEF_ALL), ("fp weight", "FP weight", DEF_WEIGHT),
                               ("fp second", "FP second", DEF_SECOND), ("fp plot", "FP plot", DEF_PLOT)):
            probs = api.ok("POST", "api/form/validate", {"definition": d})["problems"]
            check(not probs, "setup: template %s has problems: %r" % (name, probs))
            api.ok("POST", "api/form/publish", {"name": self.form(name), "label": label, "definition": d,
                                                  "expect_version": 0})
        self.sf = {}
        for key, form in (("A", "fp all"), ("B", "fp all"), ("Q", "fp all"), ("Q", "fp second"),
                          ("W", "fp weight"), ("G", "fp weight"), ("P", "fp plot"), ("R", "fp plot"),
                          ("K", "fp all"), ("D", "fp all"), ("H", "fp all"), ("C", "fp all"), ("X", "fp all"),
                          ("O", "fp all"), ("Y", "fp all"), ("N", "fp all"), ("I", "fp all"), ("L", "fp all"),
                          ("V", "fp all"), ("T", "fp all"), ("E", "fp all"), ("Z", "fp all"), ("M", "fp all"),
                          ("J", "fp all"), ("S1", "fp all"), ("S2", "fp all"), ("S3", "fp all"),
                          ("S4", "fp all"), ("S5", "fp all"), ("S6", "fp all"), ("S7", "fp all"),
                          ("S8", "fp all"), ("T1", "fp all"), ("T2", "fp all"), ("T3", "fp all"),
                          ("T3", "fp second"), ("T4", "fp all"), ("T5", "fp all"), ("U1", "fp all"),
                          ("U2", "fp all"), ("U3", "fp all"), ("U4", "fp all"), ("U5", "fp all")):
            out = api.ok("POST", "api/subject-form/add", {"subject_id": S[key], "form_name": self.form(form),
                                                          "project_id": None})
            self.sf[(key, form)] = str(out["subject_form_id"])
        # the plot (its own template): subject P has 4 sessions (the 2nd without a level), R has 2
        P, R = self.sf[("P", "fp plot")], self.sf[("R", "fp plot")]
        api.entry(P, "2026-11-01T14:00:00Z", {"fp level": "10", "fp flag": "yes"})
        api.entry(P, "2026-11-02T14:00:00Z", {"fp flag": "no"})
        api.entry(P, "2026-11-03T14:00:00Z", {"fp level": "12.5"})
        api.entry(P, "2026-11-04T14:00:00Z", {"fp level": "11", "fp flag": "yes"})
        api.entry(R, "2026-11-01T15:00:00Z", {"fp level": "20"})
        api.entry(R, "2026-11-02T15:00:00Z", {"fp level": "30"})
        # keyboard: an entry with a note
        api.entry(self.sf[("K", "fp all")], "2026-11-05T14:00:00Z", {"fp volume": "1"}, note="first note", label="K1")
        # the note changed by someone else meanwhile: an entry with a note
        self.note_entry = api.entry(self.sf[("E", "fp all")], "2026-11-06T14:00:00Z", {"fp volume": "2"},
                                    note="note v1", label="E1")
        # the tag an ASCII spelling finds and a look-alike letter must not
        self.k_tag = "fp_k_" + self.tag
        api.ok("POST", "api/tag/register", {"tag": self.k_tag})
        # the correction: a session time to the microsecond and a datetime value
        # with seconds and an offset that is not the browser's
        self.corr_moment = "2026-11-14T09:30:15-08:00"
        self.corr_id = api.entry(self.sf[("C", "fp all")], "2026-11-14T14:30:15.123456Z",
                                 {"fp volume": "5", "fp moment": self.corr_moment}, note="orig note", label="C1")

    # ---------------------------------------------------------------- browser
    def context(self, sw=False, clock=False):
        opts = dict(timezone_id=ZONE, locale="en-US", base_url=BASE,
                    service_workers="allow" if (sw and not self.args.forms_js) else "block")
        ctx = self.browser.new_context(**opts)
        ctx.set_default_timeout(15000)
        ctx.add_init_script(script=INIT_JS)
        if self.args.forms_js:
            body = open(self.args.forms_js, "rb").read()
            ctx.route("**/forms.js", lambda r: r.fulfill(status=200, body=body,
                                                         content_type="text/javascript; charset=utf-8"))
        self._clock = clock
        return ctx

    def page(self, ctx, label):
        p = ctx.new_page()
        if self._clock:
            p.clock.install()
        p.on("console", lambda m: self.console.append((label, m.type, m.text)) if m.type in ("error", "warning") else None)
        p.on("pageerror", lambda e: self.console.append((label, "pageerror", str(e))))
        p.on("dialog", lambda d: d.accept())
        return p

    def close(self, ctx):
        # requests a route still holds (the page may have given up on them) are dropped quietly
        for p in ctx.pages:
            try:
                p.unroute_all(behavior="ignoreErrors")
            except Exception:
                pass
        ctx.close()

    def sign_in(self, page, login, goto=True):
        if goto:
            page.goto(BASE)
        page.locator("#login-form").wait_for(state="visible")
        page.fill("#login-name", login)
        page.fill("#login-pass", self.PW)
        page.click("#login-form button[type=submit]")
        page.locator("#tabs").wait_for(state="visible")
        expect(page.locator("#who")).to_contain_text(login)

    def open_subject(self, page, key):
        sid = self.subjects[key]
        page.keyboard.press("Alt+1")
        page.keyboard.press("Control+k")
        page.fill("#subject-search", sid)
        item = page.locator("#subject-results li").filter(has=page.get_by_text(sid, exact=True))
        item.first.wait_for(state="visible")
        item.first.click()
        expect(page.locator("#subject-card h2")).to_have_text(sid)
        return sid

    def fill_in(self, page, label):
        """Select the subject form whose template has LABEL (unless the page
        selects it itself: a subject's only form is opened when the subject
        is), and wait until its form, plot and entries are drawn."""
        card = page.locator("#subject-card .sf").filter(has=page.locator(".title", has_text=label))
        card.first.wait_for()
        page.wait_for_timeout(300)
        if "selected" not in (card.first.get_attribute("class") or ""):
            card.get_by_role("button", name="Fill in").click()
        expect(page.locator("#entry-panel h2")).to_contain_text(label)
        page.locator("#history-panel h2").wait_for(state="visible")
        page.wait_for_function("() => !document.querySelector('#plot-area.loading')")

    def toasts(self, page):
        return page.evaluate("window.__toasts || []")

    def wait_toast(self, page, text, timeout=15000):
        try:
            page.wait_for_function("(t) => (window.__toasts || []).some((x) => x.includes(t))", arg=text,
                                   timeout=timeout)
        except Exception:
            raise AssertionError("the page did not say %r; it said %r" % (text, self.toasts(page)))

    def outbox(self, page):
        return page.evaluate(OUTBOX_JS)

    def wait_until(self, fn, what, timeout=10.0, page=None):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if fn():
                return
            if page is not None:
                page.wait_for_timeout(100)
            else:
                time.sleep(0.1)
        check(fn(), what)

    def submits(self, page):
        """Collect the bodies of api/entry/submit requests the page sends."""
        bodies = []
        page.on("request", lambda r: bodies.append(json.loads(r.post_data)) if r.method == "POST"
                and r.url.endswith("/api/entry/submit") else None)
        return bodies

    def csv_of(self, sid):
        files = glob.glob(os.path.join(self.csv_root, "**", sid + ".csv"), recursive=True)
        check(files, "no CSV file for %s under %s" % (sid, self.csv_root))
        with open(files[0], newline="", encoding="utf-8-sig") as fh:
            return list(csv.reader(fh))

    def csv_wait(self, sid, fn, what, timeout=15.0):
        """The server writes the CSV after it has answered: wait until FN is
        true of its rows."""
        seen = []

        def there():
            try:
                seen[:] = self.csv_of(sid)
            except (AssertionError, OSError):    # not there yet; on Windows, being replaced
                return False
            return fn(seen)
        try:
            self.wait_until(there, what, timeout=timeout)
        except AssertionError:
            raise AssertionError("%s: %r" % (what, seen))

    # ==================================================================
    # Checks
    # ==================================================================
    def c_signin_signout(self):
        ctx = self.context()
        try:
            p = self.page(ctx, "signin")
            p.goto(BASE)
            p.locator("#login-form").wait_for(state="visible")
            p.fill("#login-name", self.A)
            p.fill("#login-pass", "wrong-" + self.PW)
            p.click("#login-form button[type=submit]")
            expect(p.locator("#login-error")).to_contain_text("not right")
            check(p.locator("#tabs").is_hidden(), "the tabs show after a wrong password")
            before = self.connections(self.A)
            self.sign_in(p, self.A, goto=False)
            self.wait_until(lambda: self.connections(self.A) == before + 1,
                            "a sign-in did not open one connection as the member", page=p)
            p.click("#btn-logout")
            p.locator("#login-form").wait_for(state="visible")
            check(p.locator("#tabs").is_hidden(), "the tabs still show after signing out")
            keys = p.evaluate(CONTEXT_STORE_JS)
            check(keys == [], "after signing out, the context store still holds %r" % keys)
            s = p.evaluate(GET_JS, "api/session")
            check(s["data"].get("signed_in") is False, "the server still has a session after sign-out: %r" % s)
            self.wait_until(lambda: self.connections(self.A) == before,
                            "the member's connection stays open after sign-out", page=p)
        finally:
            self.close(ctx)

    def c_builder_publish(self):
        name = "fp built " + self.tag
        ctx = self.context()
        try:
            p = self.page(ctx, "builder")
            self.sign_in(p, self.A)
            p.keyboard.press("Alt+2")
            p.get_by_role("button", name="New template").click()
            b = p.locator("#builder")
            b.get_by_placeholder("daily check", exact=True).fill(name)
            b.get_by_placeholder("Daily check", exact=True).fill("FP built")
            fields = b.locator(".builder-section .builder-field")
            f0 = fields.nth(0)
            f0.get_by_placeholder("variable name, e.g. probe depth").fill("fp built depth")
            f0.get_by_placeholder("e.g. um, g").fill("um")
            f0.get_by_placeholder("minimum").fill("0")
            b.get_by_role("button", name="+ Field").click()
            fields.nth(1).locator("select").first.select_option("choice")
            fields.nth(1).get_by_placeholder("variable name, e.g. probe depth").fill("fp built side")
            fields.nth(1).get_by_placeholder("One option per line: value, or value | label").fill("left\nright")
            b.get_by_role("button", name="+ Field").click()
            fields.nth(2).locator("select").first.select_option("yesno")
            fields.nth(2).get_by_placeholder("variable name, e.g. probe depth").fill("fp built done")
            fields.nth(2).get_by_label("Required").check()
            b.get_by_role("button", name="+ Variable").click()
            top = b.locator(".card").filter(has=p.get_by_role("heading", name="Top of the form"))
            top.get_by_placeholder("variable name, e.g. probe depth").fill("baseline weight")
            p.locator("body").click(position={"x": 5, "y": 5})
            expect(p.locator("#builder-problems")).to_contain_text("No problems", timeout=15000)
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Published %s version 1" % name)
            rows = self.sql("SELECT version, definition FROM lab.form_version WHERE form_name = %s", (name,))
            check(len(rows) == 1 and rows[0][0] == 1, "the database has %r for the template" % rows)
            d = rows[0][1]
            fl = d["sections"][0]["fields"]
            check([f["widget"] for f in fl] == ["number", "choice", "yesno"], "fields stored: %r" % fl)
            check(fl[0].get("units") == "um" and fl[0].get("min") == "0", "number field stored as %r" % fl[0])
            check([o["value"] for o in fl[1]["options"]] == ["left", "right"], "choice stored as %r" % fl[1])
            check(fl[2].get("required") is True, "the yes/no field is not required: %r" % fl[2])
            check({"variable": "baseline weight", "source": "subject"} in d.get("header", []),
                  "the subject variable is not at the top of the form: %r" % d.get("header"))
            self.built = name
        finally:
            self.close(ctx)

    def c_add_subject_form_ui(self):
        name = getattr(self, "built", None)
        if not name:
            raise Skip("the builder check did not publish its template")
        ctx = self.context()
        try:
            p = self.page(ctx, "addform")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "U")
            expect(p.locator("#subject-card")).to_contain_text("no forms yet")
            sel = p.locator('#subject-card select[aria-label="Template"]')
            expect(sel.locator('option[value="%s"]' % name)).to_have_count(1)
            sel.select_option(name)
            p.locator("#subject-card").get_by_role("button", name="Add", exact=True).click()
            expect(p.locator("#entry-panel h2")).to_contain_text("FP built")
            rows = self.sql("SELECT form_name, form_version, project_id::text FROM lab.subject_form WHERE subject_id = %s", (sid,))
            check(rows == [(name, 1, self.project_id)], "subject form stored as %r" % rows)
        finally:
            self.close(ctx)

    def c_entry_field_types(self):
        ctx = self.context()
        try:
            p = self.page(ctx, "entry")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "A")
            self.fill_in(p, "FP all types")
            bodies = self.submits(p)
            p.fill("#f-occurred", "2026-11-20T10:15")
            p.fill("#f-0", "1.50")
            p.fill("#f-1", "12")
            p.fill("#f-2", "plain text")
            p.fill("#f-3", "line1\nline2")
            p.locator("#f-4 input[value=b]").check()
            p.locator("#f-5 input[value=yes]").check()
            p.fill("#f-6", "2026-11-14")
            p.fill("#f-7", "09:30")
            p.fill("#f-8", "2026-11-14T09:30")
            p.fill("#f-note", "a note")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Saved.")
            check(len(bodies) == 1, "%d submits for one save" % len(bodies))
            vals = bodies[0]["values"]
            check(all(isinstance(v, str) for v in vals.values()), "a value was sent as a JSON number: %r" % vals)
            rows = self.entries_of(sid)
            check(len(rows) == 1, "the database has %d entries" % len(rows))
            _, occ, fv, note, tags, login, _, label = rows[0]
            want = {"fp volume": "1.50", "fp count": "12", "fp remark": "plain text", "fp story": "line1\nline2",
                    "fp grade": "b", "fp ok": "yes", "fp day": "2026-11-14", "fp clock": "09:30",
                    "fp moment": "2026-11-14T09:30-05:00"}
            check(fv == want, "stored values %r, expected %r" % (fv, want))
            check(occ == "2026-11-20 15:15:00+00", "session time stored as %s" % occ)
            check(label == "2026-11-20 10:15", "session label stored as %r" % label)
            check(note == "a note" and tags == ["tag:fp_formtag"] and login == self.A,
                  "note/tags/login stored as %r / %r / %r" % (note, tags, login))
            expect(p.locator("#history-panel tbody tr")).to_have_count(1)
            expect(p.locator("#outbox-count")).to_have_text("0")
        finally:
            self.close(ctx)

    def c_csv_written(self):
        sid = self.subjects["A"]
        if not self.entries_of(sid):
            raise Skip("no entry was made (entry_field_types failed)")
        self.csv_wait(sid, lambda rows: len(rows) == 2, "the entry is not in the CSV")
        rows = self.csv_of(sid)
        head = rows[0]
        check(len(rows) == 2, "the CSV has %d data rows: %r" % (len(rows) - 1, rows))
        cols = {h: i for i, h in enumerate(head)}
        vol = [c for c in head if c.lower().startswith("volume") or "fp volume" in c.lower()]
        check(vol, "no volume column in %r" % head)
        check(rows[1][cols[vol[0]]] == "1.50", "the CSV has %r for the volume, not 1.50" % rows[1][cols[vol[0]]])
        check("line1\nline2" in rows[1], "the several-line text is not in the CSV row: %r" % rows[1])

    def c_number_1e3_refused(self):
        ctx = self.context()
        try:
            p = self.page(ctx, "1e3")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "A")
            self.fill_in(p, "FP all types")
            n0 = len(self.entries_of(sid))
            bodies = self.submits(p)
            p.fill("#f-0", "1e3")
            p.press("#f-0", "Tab")
            msg = p.locator(".field", has=p.locator("#f-0")).locator(".msg")
            expect(msg).to_contain_text('"1e3" is not a plain decimal number')
            p.keyboard.press("Control+s")
            expect(p.locator("#entry-panel .entry-actions")).to_contain_text("Fix the marked fields")
            p.wait_for_timeout(800)
            check(not bodies, "an entry with 1e3 was sent")
            check(len(self.entries_of(sid)) == n0, "an entry was stored")
            check(p.input_value("#f-0") == "1e3", "the typed value was not kept")
        finally:
            self.close(ctx)

    def c_formula_refused(self):
        ctx = self.context()
        try:
            p = self.page(ctx, "formula")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "A")
            self.fill_in(p, "FP all types")
            n0 = len(self.entries_of(sid))
            bodies = self.submits(p)
            p.fill("#f-0", "3")
            p.fill("#f-2", "=1+2")
            p.press("#f-2", "Tab")
            msg = p.locator(".field", has=p.locator("#f-2")).locator(".msg")
            expect(msg).to_contain_text('starts with "="')
            p.fill("#f-label", "@x")
            expect(p.locator(".field", has=p.locator("#f-label"))).to_contain_text('starts with "@"')
            p.fill("#f-note", "+abc")
            p.keyboard.press("Control+s")
            expect(p.locator("#entry-panel .entry-actions")).to_contain_text("Fix the marked fields")
            p.wait_for_timeout(500)
            check(not bodies, "an entry with formula-like text was sent")
            # the database refuses it whatever the page does
            body = {"event_id": str(uuid.uuid4()), "subject_form_id": self.sf[("A", "fp all")],
                    "occurred_at": "2026-11-21T10:00:00.000Z", "session_label": "F1",
                    "values": {"fp remark": "=1+2"}, "note": None, "supersedes": None,
                    "entered_at": "2026-11-21T10:00:00.000Z"}
            r = p.evaluate(POST_JS, ["api/entry/submit", body, self.A])
            check(r["status"] in (400, 409, 422) and "formula" in json.dumps(r["data"]),
                  "the server took formula-like text: %r" % r)
            check(len(self.entries_of(sid)) == n0, "formula-like text was stored")
            # -12 is a plain number and is not refused as text
            p.fill("#f-2", "-12")
            p.fill("#f-label", "F2")
            p.fill("#f-note", "")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Saved.")
            rows = [r for r in self.entries_of(sid) if r[7] == "F2"]
            check(len(rows) == 1 and rows[0][2].get("fp remark") == "-12", "-12 stored as %r" % rows)
        finally:
            self.close(ctx)

    def c_tags(self):
        ctx = self.context()
        try:
            p = self.page(ctx, "tags")
            self.sign_in(p, self.A)
            # a new tag is made on the Templates tab: a spelling that would fit is offered, never applied
            p.keyboard.press("Alt+2")
            hw, typed = self.hw, "Fp Hw " + self.tag
            box = p.get_by_placeholder("new tag, e.g. hardware_issue")
            box.fill(typed)
            card = p.locator(".card").filter(has=p.get_by_role("heading", name="Tags", exact=True))
            expect(card.locator(".msg")).to_contain_text("is not a tag")
            check(box.input_value() == typed, "the typed tag was rewritten")
            card.get_by_role("button", name="Use " + hw).click()
            check(box.input_value() == hw, "Use %s did not put it in the box" % hw)
            card.get_by_role("button", name="Add tag").click()
            self.wait_toast(p, "Tag %s added." % hw)
            check(self.sql("SELECT count(*) FROM lab.tag WHERE tag = %s", ("tag:" + hw,))[0][0] == 1, "tag not stored")
            # the entry's picker never makes a tag
            sid = self.open_subject(p, "A")
            self.fill_in(p, "FP all types")
            expect(p.locator("#entry-panel .tag-chips .locked")).to_contain_text("fp_formtag")
            bodies = self.submits(p)
            tagbox = p.locator("#f-tags")
            tagbox.click()
            tagbox.fill("fp_nonexist_" + self.tag)
            expect(p.locator("#entry-panel .tag-picker .results")).to_contain_text("No existing tag matches")
            tagbox.press("Enter")
            expect(p.locator("#entry-panel .tag-chips .chip")).to_have_count(1)  # the form's own only
            tagbox.fill(hw[:-1])
            expect(p.locator("#entry-panel .tag-picker .results li.active")).to_contain_text(hw)
            tagbox.press("Enter")
            expect(p.locator("#entry-panel .tag-chips .chip:not(.locked)")).to_have_text([hw + "×"])
            p.fill("#f-0", "4")
            p.fill("#f-label", "T1")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Saved.")
            check(bodies and bodies[-1].get("tags") == ["tag:" + hw], "tags sent: %r" % (bodies and bodies[-1].get("tags")))
            row = [r for r in self.entries_of(sid) if r[7] == "T1"]
            check(len(row) == 1 and row[0][4] == ["tag:fp_formtag", "tag:" + hw], "entry tags stored: %r" % row)
            check(self.sql("SELECT count(*) FROM lab.tag WHERE tag LIKE 'tag:fp_nonexist%%'")[0][0] == 0,
                  "the picker made a tag")
            # the database refuses an unregistered tag on an entry
            body = {"event_id": str(uuid.uuid4()), "subject_form_id": self.sf[("A", "fp all")],
                    "occurred_at": "2026-11-22T10:00:00.000Z", "session_label": "T2", "values": {},
                    "note": None, "supersedes": None, "entered_at": "2026-11-22T10:00:00.000Z",
                    "tags": ["tag:fp_made_by_post_" + self.tag]}
            r = p.evaluate(POST_JS, ["api/entry/submit", body, self.A])
            check(r["status"] != 200, "an entry with an unregistered tag was taken: %r" % r)
            check(self.sql("SELECT count(*) FROM lab.tag WHERE tag = %s", ("tag:fp_made_by_post_" + self.tag,))[0][0] == 0,
                  "an entry's tag list made a tag")
            # Tags on the row: take one off without a correction
            tr = p.locator("#history-panel tbody tr").filter(has=p.locator(".tag-cell", has_text=hw))
            tr.get_by_role("button", name="Tags").click()
            dlg = p.locator("#dialog")
            dlg.get_by_role("button", name="Remove tag " + hw).click()
            dlg.get_by_role("button", name="Save").click()
            self.wait_toast(p, "Tags saved.")
            row = [r for r in self.entries_of(sid) if r[7] == "T1"]
            check(row[0][4] == ["tag:fp_formtag"], "tags after the change: %r" % row[0][4])
            check(row[0][6] is None, "changing the tags made a correction")
        finally:
            self.close(ctx)

    def c_tags_ascii(self):
        """A typed tag is folded as lab.fn_canonical_tag folds it: A-Z to lower
        case and nothing else. A letter outside ASCII that a lower-casing would
        turn into an ASCII one (the Kelvin sign, U+212A, into k) is not a tag:
        the page does not offer it as a new tag, does not take it for the
        existing ASCII tag, and finds nothing with it."""
        kelvin = "\u212a"
        ctx = self.context()
        try:
            p = self.page(ctx, "tags-ascii")
            self.sign_in(p, self.A)
            p.keyboard.press("Alt+2")
            box = p.get_by_placeholder("new tag, e.g. hardware_issue")
            card = p.locator(".card").filter(has=p.get_by_role("heading", name="Tags", exact=True))
            add = card.get_by_role("button", name="Add tag")
            card.locator(".tag-chips .chip").first.wait_for()       # the vocabulary is read
            fresh = "fp_%s_new_%s" % (kelvin, self.tag)
            for typed in (fresh, "fp_%s_%s" % (kelvin, self.tag), "QC_FA\u0130L_" + self.tag, "fp_\u017ftop_" + self.tag):
                box.fill(typed)
                expect(card.locator(".msg")).to_contain_text("is not a tag")
                expect(card.locator(".msg")).not_to_contain_text("is a tag already")
                expect(add).to_be_disabled()
                check(box.input_value() == typed, "the typed tag %r was rewritten to %r" % (typed, box.input_value()))
                box.press("Enter")
            p.wait_for_timeout(300)
            made = self.sql("SELECT tag FROM lab.tag WHERE tag ~ '[^ -~]' OR tag = ANY(%s)",
                            (["tag:fp_k_new_" + self.tag, "tag:qc_fail_" + self.tag, "tag:fp_stop_" + self.tag],))
            check(made == [], "a tag typed with a letter outside ASCII was made: %r" % made)
            # A-Z are folded, as the database folds them
            up = "FP_UP_" + self.tag.upper()
            box.fill(up)
            expect(card.locator(".msg")).to_have_text("")
            add.click()
            self.wait_toast(p, "Tag %s added." % up.lower())
            check(self.sql("SELECT count(*) FROM lab.tag WHERE tag = %s", ("tag:" + up.lower(),))[0][0] == 1,
                  "the tag typed in capitals was not stored in lower case")
            # the entry's picker: the ASCII spelling finds the tag, the look-alike finds nothing
            self.open_subject(p, "T")
            self.fill_in(p, "FP all types")
            tagbox = p.locator("#f-tags")
            tagbox.click()
            tagbox.fill("FP_%s_%s" % (kelvin, self.tag))
            expect(p.locator("#entry-panel .tag-picker .results")).to_contain_text("No existing tag matches")
            tagbox.press("Enter")
            expect(p.locator("#entry-panel .tag-chips .chip")).to_have_count(1)  # the form's own only
            tagbox.fill("FP_K_" + self.tag.upper())
            expect(p.locator("#entry-panel .tag-picker .results li.active")).to_contain_text(self.k_tag)
            tagbox.press("Enter")
            expect(p.locator("#entry-panel .tag-chips .chip:not(.locked)")).to_have_text([self.k_tag + "×"])
        finally:
            self.close(ctx)

    def c_note_conflict(self):
        """A change of a note names the note it replaces. One made while the
        server could not be reached, and sent after someone else changed the
        note, writes nothing: it stays in the outbox, refused, with the note
        as it now is, until its author has seen both and decided."""
        ctx = self.context()
        eid = self.note_entry

        def latest():
            return self.sql("SELECT value_id, CASE WHEN op = 'set' THEN value_text END FROM lab.variable_value "
                            "WHERE event_id = %s AND variable = 'entry note' ORDER BY value_id DESC LIMIT 1", (eid,))[0]

        def notes(p):
            return [i for i in self.outbox(p) if i["kind"] == "note"]
        try:
            p = self.page(ctx, "note-conflict")
            self.sign_in(p, self.A)
            self.open_subject(p, "E")
            self.fill_in(p, "FP all types")
            sent = []
            p.on("request", lambda r: sent.append(json.loads(r.post_data)) if r.method == "POST"
                 and r.url.endswith("/api/entry/note") else None)
            v1 = latest()[0]
            dlg = p.locator("#dialog")
            row = p.locator("#history-panel tbody tr").first
            # written while the server cannot be reached
            p.route("**/api/entry/note", lambda r: r.abort("connectionrefused"))
            row.get_by_role("button", name="Note", exact=True).click()
            expect(dlg.locator("textarea")).to_have_value("note v1")
            dlg.locator("textarea").fill("mine, written offline")
            dlg.locator("textarea").press("Control+Enter")
            self.wait_toast(p, "the note change will be sent automatically")
            items = notes(p)
            check(len(items) == 1 and items[0]["payload"] == {"event_id": eid, "note": "mine, written offline",
                                                              "expect_value_id": v1},
                  "the note change does not name the note it replaces (%r): %r" % (v1, [i["payload"] for i in items]))
            # a second change of the same note takes the first one's place
            row.get_by_role("button", name="Note", exact=True).click()
            expect(dlg.locator("textarea")).to_have_value("mine, written offline")
            dlg.locator("textarea").fill("mine, second thoughts")
            dlg.locator("textarea").press("Control+Enter")
            self.wait_until(lambda: [i["payload"]["note"] for i in notes(p)] == ["mine, second thoughts"],
                            "the second change did not take the first one's place: %r"
                            % [i["payload"] for i in notes(p)], page=p)
            check(notes(p)[0]["payload"]["expect_value_id"] == v1, "the second change names another note")
            # someone else changes the note; hours later the server is back
            self.sql("SELECT lab.fn_set_entry_note(%s, 'theirs, written meanwhile')", (eid,))
            theirs = latest()[0]
            p.unroute("**/api/entry/note")
            p.keyboard.press("Alt+3")
            with p.expect_response(lambda r: r.url.endswith("/api/entry/note")) as ri:
                p.get_by_role("button", name="Send now").click()
            check(ri.value.status == 409, "a note change against a note changed since was answered %s" % ri.value.status)
            self.wait_until(lambda: [i["state"] for i in notes(p)] == ["attention"],
                            "the refused note change is not kept: %r" % notes(p), page=p)
            item = notes(p)[0]
            check(item["payload"]["note"] == "mine, second thoughts" and item.get("conflict", {}).get("note")
                  == "theirs, written meanwhile" and item["conflict"]["value_id"] == theirs,
                  "the kept note change does not carry the note as it now is: %r" % item)
            check(latest() == (theirs, "theirs, written meanwhile"), "the refused note change wrote: %r" % (latest(),))
            # it is not sent again by itself
            n = len(sent)
            p.get_by_role("button", name="Send now").click()
            p.wait_for_timeout(700)
            check(len(sent) == n and len(notes(p)) == 1, "a refused note change was sent again by itself")
            # both are shown; deciding later keeps it
            decide = p.locator("#outbox-list").get_by_role("button", name="See both notes and decide…")
            decide.click()
            expect(dlg.locator("h2")).to_have_text("The note was changed meanwhile")
            expect(dlg.locator("#note-now")).to_contain_text("theirs, written meanwhile")
            expect(dlg.locator("#note-mine")).to_contain_text("mine, second thoughts")
            dlg.get_by_role("button", name="Decide later").click()
            expect(dlg).to_be_hidden()
            check(len(notes(p)) == 1 and latest()[0] == theirs, "Decide later changed something")
            # ... and it is still there after the page is loaded again
            p.reload()
            p.locator("#tabs").wait_for(state="visible")
            p.keyboard.press("Alt+3")
            decide.click()
            dlg.get_by_role("button", name="Replace it with mine").click()
            self.wait_toast(p, "Note saved.")
            check(latest()[1] == "mine, second thoughts" and notes(p) == [],
                  "Replace it with mine: the note is %r, the outbox %r" % (latest(), notes(p)))
            check(sent[-1] == {"event_id": eid, "note": "mine, second thoughts", "expect_value_id": theirs},
                  "the decided change does not name the note the person saw: %r" % sent[-1])
            # with the server there, the question comes at once; keeping theirs discards mine
            self.open_subject(p, "E")
            self.fill_in(p, "FP all types")
            row = p.locator("#history-panel tbody tr").first
            expect(row.locator(".note-cell")).to_have_text("mine, second thoughts")
            self.sql("SELECT lab.fn_set_entry_note(%s, 'theirs again')", (eid,))
            row.get_by_role("button", name="Note", exact=True).click()
            dlg.locator("textarea").fill("mine, online")
            dlg.locator("textarea").press("Control+Enter")
            expect(dlg.locator("h2")).to_have_text("The note was changed meanwhile")
            expect(dlg.locator("#note-now")).to_contain_text("theirs again")
            expect(dlg.locator("#note-mine")).to_contain_text("mine, online")
            dlg.get_by_role("button", name="Keep the note as it is now").click()
            self.wait_toast(p, "The note stays as it is now")
            check(latest()[1] == "theirs again" and notes(p) == [], "Keep the note: %r %r" % (latest(), notes(p)))
            expect(p.locator("#history-panel tbody tr").first.locator(".note-cell")).to_have_text("theirs again")
            hist = [r[0] for r in self.sql("SELECT value_text FROM lab.variable_value WHERE event_id = %s "
                                           "AND variable = 'entry note' ORDER BY value_id", (eid,))]
            check(hist == ["note v1", "theirs, written meanwhile", "mine, second thoughts", "theirs again"],
                  "the note's log: %r" % hist)
        finally:
            self.close(ctx)

    def c_repeated_hour(self):
        """The hour the clocks pass twice (America/New_York, 2026-11-01,
        01:00-02:00). An entry opened and saved at the second 01:30 is stored
        at that instant, not an hour early; a time typed in that hour is
        asked about (the first or the second), never guessed."""
        ctx = self.context()
        try:
            p = self.page(ctx, "repeated-hour")
            # the second 01:30: EST, 06:30 UTC (the first, EDT, was 05:30 UTC)
            p.clock.install(time=dt.datetime(2026, 11, 1, 6, 30, 20, tzinfo=dt.timezone.utc))
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "Z")
            self.fill_in(p, "FP all types")
            bodies = self.submits(p)
            twice = p.locator("#f-occurred-twice")

            def save(label, n):
                p.fill("#f-0", "1")
                p.fill("#f-label", label)
                p.keyboard.press("Control+s")
                self.wait_until(lambda: len(bodies) == n, "the entry %s was not sent (%d sent)" % (label, len(bodies)),
                                page=p)
                self.wait_until(lambda: any(r[7] == label for r in self.entries_of(sid)),
                                "the entry %s was not stored" % label, page=p)
                expect(p.locator("#f-label")).not_to_have_value(label)      # the form is new again
                return bodies[-1]["occurred_at"]

            def stored(label):
                return [r[1] for r in self.entries_of(sid) if r[7] == label]
            check(p.input_value("#f-occurred") == "2026-11-01T01:30", "the form opened at %r" % p.input_value("#f-occurred"))
            asked = twice.count() and twice.inner_text().strip()
            sent = save("Z1", 1)
            check(sent == "2026-11-01T06:30:00.000Z" and stored("Z1") == ["2026-11-01 06:30:00+00"],
                  "an entry made at the second 01:30 (06:30 UTC) was sent as %s and stored at %r" % (sent, stored("Z1")))
            check(not asked, "the page's own \"now\" was asked about: %r" % asked)
            # a time typed in the repeated hour: asked, and not saved before the answer
            p.fill("#f-occurred", "2026-11-01T01:15")
            expect(twice).to_contain_text("01:15 happens twice on 2026-11-01")
            expect(twice.locator("input[type=radio]")).to_have_count(2)
            check(twice.locator("input[type=radio]:checked").count() == 0, "one of the two was chosen for the person")
            expect(twice).to_contain_text("UTC-04:00")
            expect(twice).to_contain_text("UTC-05:00")
            p.fill("#f-0", "1")
            p.fill("#f-label", "Z2")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "01:15 happens twice on that date")
            p.wait_for_timeout(400)
            check(len(bodies) == 1 and stored("Z2") == [], "an entry was saved at a time that happens twice, unasked")
            twice.locator("input[value=second]").check()
            sent = save("Z2", 2)
            check(sent == "2026-11-01T06:15:00.000Z" and stored("Z2") == ["2026-11-01 06:15:00+00"],
                  "the second 01:15 was sent as %s, stored %r" % (sent, stored("Z2")))
            # another time: the earlier answer does not carry over
            p.fill("#f-occurred", "2026-11-01T01:45")
            twice.locator("input[value=second]").check()
            p.fill("#f-occurred", "2026-11-01T01:50")
            check(twice.locator("input[type=radio]:checked").count() == 0, "the answer for 01:45 was kept for 01:50")
            twice.locator("input[value=first]").check()
            sent = save("Z3", 3)
            check(sent == "2026-11-01T05:50:00.000Z", "the first 01:50 was sent as %s" % sent)
            # a time that happens once is not asked about
            p.fill("#f-occurred", "2026-11-01T03:10")
            expect(twice).to_have_text("")
            sent = save("Z4", 4)
            check(sent == "2026-11-01T08:10:00.000Z", "03:10 was sent as %s" % sent)
            p.fill("#f-occurred", "2026-10-31T01:30")
            expect(twice).to_have_text("")
            sent = save("Z5", 5)
            check(sent == "2026-10-31T05:30:00.000Z", "01:30 of the day before was sent as %s" % sent)
        finally:
            self.close(ctx)

    def saver(self, p, sid, bodies):
        """save(label, n): fill in the volume and the label, save, wait until
        the entry is the N-th sent and stored, and return its body."""
        def save(label, n):
            p.fill("#f-0", "1")
            p.fill("#f-label", label)
            p.keyboard.press("Control+s")
            self.wait_until(lambda: len(bodies) == n, "the entry %s was not sent (%d sent)" % (label, len(bodies)),
                            page=p)
            self.wait_until(lambda: any(r[7] == label for r in self.entries_of(sid)),
                            "the entry %s was not stored" % label, page=p)
            expect(p.locator("#f-label")).not_to_have_value(label)      # the form is new again
            return bodies[-1]
        return save

    def not_saved(self, p, sid, bodies, label, n):
        """Fill in the volume and LABEL and save: nothing is sent, stored or
        kept in the outbox (N entries were sent before)."""
        p.fill("#f-0", "1")
        p.fill("#f-label", label)
        p.keyboard.press("Control+s")
        expect(p.locator("#entry-panel .entry-actions .small")).to_have_text("Fix the marked fields.")
        p.wait_for_timeout(400)
        check(len(bodies) == n and not [r for r in self.entries_of(sid) if r[7] == label] and self.outbox(p) == [],
              "the entry %s was saved: %d sent, outbox %r" % (label, len(bodies), self.outbox(p)))

    def c_repeated_hour_field(self):
        """A date-and-time field's value typed in the hour the clocks pass
        twice (America/New_York, 2026-11-01, 01:00-02:00) is asked about
        under the field, the first or the second, and the entry is not saved
        before the answer; each answer stores its own instant. A stored value
        in that hour is not asked about when a correction leaves it."""
        ctx = self.context()
        try:
            p = self.page(ctx, "repeated-hour-field")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "M")
            self.fill_in(p, "FP all types")
            bodies = self.submits(p)
            save = self.saver(p, sid, bodies)
            twice = p.locator("#f-8-twice")
            msg = p.locator(".field", has=p.locator("#f-8")).locator(".msg:not(.warn)")
            utc = dt.timezone.utc

            def moment(label):
                got = [r[2].get("fp moment") for r in self.entries_of(sid) if r[7] == label]
                check(len(got) == 1 and got[0], "the entry %s stores %r for the date and time" % (label, got))
                return got[0], dt.datetime.fromisoformat(got[0]).astimezone(utc)
            p.fill("#f-8", "2026-11-01T01:15")
            expect(twice).to_contain_text("01:15 happens twice on 2026-11-01")
            expect(twice.locator("input[type=radio]")).to_have_count(2)
            check(twice.locator("input[type=radio]:checked").count() == 0, "one of the two was chosen for the person")
            expect(twice).to_contain_text("the first 01:15, UTC-04:00")
            expect(twice).to_contain_text("the second 01:15, UTC-05:00")
            # leaving the field does not call the question an error; saving without an answer does
            p.locator("#f-8").press("Tab")
            p.wait_for_timeout(200)
            expect(msg).to_have_text("")
            self.not_saved(p, sid, bodies, "M1", 0)
            expect(msg).to_contain_text("01:15 happens twice on 2026-11-01: choose the first or the second")
            twice.locator("input[value=second]").check()
            expect(msg).to_have_text("")
            sent = save("M1", 1)["values"].get("fp moment")
            check(sent == "2026-11-01T01:15-05:00" and moment("M1") == (sent, dt.datetime(2026, 11, 1, 6, 15, tzinfo=utc)),
                  "the second 01:15 was sent as %r and stored as %r" % (sent, moment("M1")))
            # another time: the earlier answer does not carry over
            p.fill("#f-8", "2026-11-01T01:45")
            twice.locator("input[value=second]").check()
            p.fill("#f-8", "2026-11-01T01:50")
            check(twice.locator("input[type=radio]:checked").count() == 0, "the answer for 01:45 was kept for 01:50")
            twice.locator("input[value=first]").check()
            sent = save("M2", 2)["values"].get("fp moment")
            check(sent == "2026-11-01T01:50-04:00" and moment("M2") == (sent, dt.datetime(2026, 11, 1, 5, 50, tzinfo=utc)),
                  "the first 01:50 was sent as %r and stored as %r" % (sent, moment("M2")))
            # a time that happens once is not asked about
            for label, n, typed, want in (("M3", 3, "2026-11-01T02:00", "2026-11-01T02:00-05:00"),
                                          ("M4", 4, "2026-11-01T00:59", "2026-11-01T00:59-04:00")):
                p.fill("#f-8", "2026-11-01T01:30")
                expect(twice).to_be_visible()
                p.fill("#f-8", typed)
                expect(twice).to_be_hidden()
                sent = save(label, n)["values"].get("fp moment")
                check(sent == want and moment(label)[0] == want, "%s was sent as %r, stored %r" % (typed, sent, moment(label)))
            # a correction that leaves the stored second 01:15: not asked, sent as stored
            row = p.locator("#history-panel tbody tr").filter(has=p.locator("td", has_text=re.compile(r"^M1(corrected)?$")))
            row.get_by_role("button", name="Correct").click()
            expect(p.locator("#entry-panel h2")).to_contain_text("Correct the entry of M1")
            expect(p.locator("#f-8")).to_have_value("2026-11-01T01:15")
            expect(twice).to_be_hidden()
            p.fill("#f-0", "2")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Correction saved")
            check(len(bodies) == 5 and bodies[-1]["values"] == {"fp volume": "2", "fp moment": "2026-11-01T01:15-05:00"},
                  "the correction sent %r" % (bodies[-1]["values"] if len(bodies) == 5 else bodies))
            check(moment("M1")[0] == "2026-11-01T01:15-05:00", "the corrected entry stores %r" % (moment("M1"),))
            # ... and one that changes it to another time of that hour is asked
            expect(row.locator(".chip", has_text="corrected")).to_have_count(1)     # the list is read again
            row.get_by_role("button", name="Correct").click()
            expect(p.locator("#entry-panel h2")).to_contain_text("Correct the entry of M1")
            p.fill("#f-8", "2026-11-01T01:20")
            expect(twice).to_contain_text("01:20 happens twice on 2026-11-01")
            p.keyboard.press("Control+s")
            expect(msg).to_contain_text("01:20 happens twice on 2026-11-01: choose the first or the second")
            p.wait_for_timeout(400)
            check(len(bodies) == 5, "a correction was saved at a time that happens twice, unasked")
            twice.locator("input[value=first]").check()
            p.keyboard.press("Control+s")
            self.wait_until(lambda: len(bodies) == 6, "the correction was not sent", page=p)
            self.wait_until(lambda: moment("M1")[0] == "2026-11-01T01:20-04:00",
                            "the first 01:20 was sent as %r" % bodies[-1]["values"].get("fp moment"), page=p)
        finally:
            self.close(ctx)

    def c_skipped_hour(self):
        """The hour the clocks leave out (America/New_York, 2026-03-08,
        02:00-03:00). A session time or a date-and-time value typed in it is
        refused beside its field, with the reason, and the entry is not
        saved until it is changed; it is never moved to a time that exists."""
        ctx = self.context()
        try:
            p = self.page(ctx, "skipped-hour")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "J")
            self.fill_in(p, "FP all types")
            bodies = self.submits(p)
            save = self.saver(p, sid, bodies)
            never = p.locator("#f-occurred-never")
            msg = p.locator(".field", has=p.locator("#f-8")).locator(".msg:not(.warn)")
            said = "02:30 does not happen on 2026-03-08: the clocks go forward"

            def stored(label):
                return [(r[1], r[2].get("fp moment")) for r in self.entries_of(sid) if r[7] == label]
            # the session time
            p.fill("#f-occurred", "2026-03-08T02:30")
            expect(never).to_contain_text(said)
            expect(p.locator("#f-occurred-twice")).to_have_text("")
            self.not_saved(p, sid, bodies, "J1", 0)
            self.wait_toast(p, "02:30 does not happen on that date")
            expect(never).to_contain_text(said)
            check(p.input_value("#f-occurred") == "2026-03-08T02:30", "the time typed was changed to %r"
                  % p.input_value("#f-occurred"))
            # the times around it happen once: the last minute before, the first after
            p.fill("#f-occurred", "2026-03-08T01:59")
            expect(never).to_have_text("")
            sent = save("J1", 1)["occurred_at"]
            check(sent == "2026-03-08T06:59:00.000Z" and stored("J1") == [("2026-03-08 06:59:00+00", None)],
                  "01:59 was sent as %s, stored %r" % (sent, stored("J1")))
            p.fill("#f-occurred", "2026-03-08T02:00")
            expect(never).to_contain_text("02:00 does not happen on 2026-03-08")
            p.fill("#f-occurred", "2026-03-08T03:00")
            expect(never).to_have_text("")
            sent = save("J2", 2)["occurred_at"]
            check(sent == "2026-03-08T07:00:00.000Z" and stored("J2") == [("2026-03-08 07:00:00+00", None)],
                  "03:00 was sent as %s, stored %r" % (sent, stored("J2")))
            # a date-and-time field: said when the field is left, and refused
            p.fill("#f-occurred", "2026-03-09T10:00")
            p.fill("#f-8", "2026-03-08T02:30")
            p.locator("#f-8").press("Tab")
            expect(msg).to_contain_text(said)
            expect(p.locator("#f-8-twice")).to_be_hidden()
            self.not_saved(p, sid, bodies, "J3", 2)
            expect(msg).to_contain_text(said)
            check(p.input_value("#f-8") == "2026-03-08T02:30", "the value typed was changed to %r" % p.input_value("#f-8"))
            p.fill("#f-8", "2026-03-08T03:30")
            sent = save("J3", 3)
            check(sent["values"].get("fp moment") == "2026-03-08T03:30-04:00"
                  and stored("J3") == [("2026-03-09 14:00:00+00", "2026-03-08T03:30-04:00")],
                  "03:30 was sent as %r, stored %r" % (sent["values"].get("fp moment"), stored("J3")))
            p.fill("#f-occurred", "2026-03-09T11:00")
            p.fill("#f-8", "2026-03-08T01:30")
            sent = save("J4", 4)
            check(sent["values"].get("fp moment") == "2026-03-08T01:30-05:00",
                  "01:30 was sent as %r" % sent["values"].get("fp moment"))
        finally:
            self.close(ctx)

    def c_locked_project(self):
        """Projects…: a project is locked with a note while a form of it is being
        filled in; the page shows it, keeps what is typed, and the database
        refuses the entry, which is saved once the lock is removed. An open
        project has no icon and no word about locks."""
        name = "FP locked " + self.tag
        pid = self.sql("INSERT INTO lab.project (name) VALUES (%s) RETURNING project_id::text", (name,))[0][0]
        sid = self.subjects["LK"] = "FPLK-" + self.tag
        self.sql("INSERT INTO lab.subject (subject_id, project_id) VALUES (%s, %s)", (sid, pid))
        self.api.ok("POST", "api/subject-form/add", {"subject_id": sid, "form_name": self.form("fp all"), "project_id": None})
        ctx = self.context()
        try:
            p = self.page(ctx, "locked")
            self.sign_in(p, self.A)
            self.open_subject(p, "LK")
            self.fill_in(p, "FP all types")
            check(p.locator(".plock").count() == 0 and p.locator("#form-locked").is_hidden(), "an open project shows a lock")
            volume = p.locator("#entry-panel .field", has_text="Volume").locator("input").first
            volume.fill("4.5")
            dlg, asked = p.locator("#dialog"), p.locator("dialog[open]").last
            p.click("#btn-projects")
            row = dlg.locator("tr", has_text=name)
            expect(row.locator(".plock")).to_have_count(0)
            check("ock" not in row.locator("td").nth(1).inner_text(), "an open project is said to be unlocked")
            row.get_by_role("button", name="Lock…").click()
            expect(asked).to_contain_text("While it is locked, nothing in the project can be added")
            asked.get_by_role("button", name="Cancel").click()
            check(not self.sql("SELECT 1 FROM lab.project_locked WHERE project_id = %s", (pid,)), "Cancel locked the project")
            row.get_by_role("button", name="Lock…").click()
            asked.locator("input").fill("published")
            asked.get_by_role("button", name="Lock", exact=True).click()
            self.wait_toast(p, name + " is locked.")
            expect(row).to_contain_text("Locked by FP Alpha %s" % self.tag)
            expect(row).to_contain_text(": published")
            expect(dlg.locator("tr", has_text=self.project).locator(".plock")).to_have_count(0)
            check(self.sql("SELECT note, locked_login FROM lab.project_locked WHERE project_id = %s", (pid,))
                  == [("published", self.A)], "the lock as stored")
            dlg.get_by_role("button", name="Close").click()
            expect(p.locator("#form-locked")).to_contain_text("The project %s is locked" % name)
            check(p.locator("#subject-card .plock").count() == 2, "the lock beside the subject's project and its form's")
            check(volume.input_value() == "4.5", "what was typed is gone")
            p.keyboard.press("Control+s")
            self.wait_until(lambda: [i["state"] for i in self.outbox(p)] == ["attention"], "the refused entry is not kept", page=p)
            check("the project is locked, nothing in it can be changed: " + name in self.outbox(p)[0]["last_error"]
                  and not self.entries_of(sid), "the refusal: %r" % self.outbox(p))
            # someone unlocks and locks it again: the lock now there is not the one shown
            p.click("#btn-projects")
            row.wait_for()
            self.sql("SELECT lab.fn_unlock_project(%s)", (pid,))
            self.sql("SELECT lab.fn_lock_project(%s, 'under review')", (pid,))
            row.get_by_role("button", name="Unlock…").click()
            asked.get_by_role("button", name="Unlock", exact=True).click()
            expect(dlg.locator(".error.small")).to_contain_text("was unlocked and locked again since")
            expect(row).to_contain_text("under review")
            row.get_by_role("button", name="Unlock…").click()
            expect(asked).to_contain_text("under review")
            asked.get_by_role("button", name="Unlock", exact=True).click()
            self.wait_toast(p, name + " is unlocked.")
            expect(row.locator(".plock")).to_have_count(0)
            dlg.get_by_role("button", name="Close").click()
            expect(p.locator("#form-locked")).to_be_hidden()
            check(p.locator(".plock").count() == 0 and volume.input_value() == "4.5", "the page after the unlock")
            p.keyboard.press("Control+s")
            self.wait_until(lambda: len(self.entries_of(sid)) == 1 and not self.outbox(p), "the entry after the unlock", page=p)
        finally:
            self.close(ctx)

    def c_baseline_409(self):
        ctx = self.context()
        try:
            p = self.page(ctx, "baseline")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "W")
            expect(p.locator("#subject-card .baseline-line")).to_contain_text("70 g")
            p.locator("#subject-card .baseline-line button").click()
            dlg = p.locator("#dialog")
            value = dlg.locator("input").first
            msg = dlg.locator(".error.small")
            value.fill("1e3")
            dlg.get_by_role("button", name="Set baseline").click()
            expect(msg).to_contain_text("not a plain decimal number")
            value.fill("0")
            dlg.get_by_role("button", name="Set baseline").click()
            expect(msg).to_contain_text("must be more than 0")
            # someone else sets it while the dialog is open
            self.sql("SELECT lab.fn_set_variable('subject', %s, 'baseline weight', 71)", (sid,))
            value.fill("68.40")
            dlg.locator("input").nth(1).fill("after restriction")
            with p.expect_response(lambda r: r.url.endswith("/api/baseline") and r.request.method == "POST") as ri:
                value.press("Enter")
            check(ri.value.status == 409, "a stale baseline change was answered %s" % ri.value.status)
            expect(msg).to_contain_text("has changed since")
            expect(dlg).to_contain_text("Now: 71 g")
            cur = self.sql("SELECT value FROM lab.variable_current WHERE entity_kind = 'subject' AND entity_id = %s "
                           "AND variable = 'baseline weight'", (sid,))
            check(cur == [("71",)], "the stale change was written: %r" % cur)
            dlg.get_by_role("button", name="Set baseline").click()
            self.wait_toast(p, "set to 68.40 g")
            cur = self.sql("SELECT value, note FROM lab.variable_current WHERE entity_kind = 'subject' AND entity_id = %s "
                           "AND variable = 'baseline weight'", (sid,))
            check(cur == [("68.40", "after restriction")], "baseline stored as %r" % cur)
            expect(p.locator("#subject-card .baseline-line")).to_contain_text("68.40 g")
        finally:
            self.close(ctx)

    def c_colony(self):
        """The Colony tab (Alt+4, or #colony): a protocol added with Ctrl+S in
        its dialog, a change named against a record someone changed since
        refused with nothing written (the dialog stays, the page reads the
        colony again), a subject put on the protocol and the assignment
        withdrawn with its reason."""
        ctx = self.context()
        try:
            p = self.page(ctx, "colony")
            self.sign_in(p, self.A)
            sid = self.subjects["W"]
            code = "R-PAGE-" + sid
            p.keyboard.press("Alt+4")
            expect(p.locator("#view-colony")).to_be_visible()
            card = p.locator("#colony-body .card").filter(has=p.get_by_role("heading", name="IACUC protocols"))
            card.get_by_role("button", name="Add protocol…").click()
            dlg = p.locator("#dialog")
            dlg.locator("input").nth(0).fill(code)
            dlg.locator("input").nth(1).fill("Page check")
            dlg.locator("input[type=date]").nth(1).fill("2099-01-01")
            dlg.locator("input").nth(1).press("Control+s")
            self.wait_toast(p, "Protocol %s added" % code)
            got = self.sql("SELECT title, expires_on::text, created_by IS NOT NULL FROM lab.protocol WHERE code = %s", (code,))
            check(got == [("Page check", "2099-01-01", True)], "the protocol was stored as %r" % got)
            row = card.locator("tr").filter(has=p.get_by_text(code, exact=True))
            row.get_by_role("button", name="Edit…").click()
            # someone else changes it while the dialog is open
            self.sql("UPDATE lab.protocol SET title = 'changed elsewhere' WHERE code = %s", (code,))
            dlg.locator("input").nth(1).fill("from the page")
            with p.expect_response(lambda r: r.url.endswith("/api/colony/save") and r.request.method == "POST") as ri:
                dlg.get_by_role("button", name="Save").click()
            check(ri.value.status == 409, "a stale change was answered %s" % ri.value.status)
            expect(dlg.locator(".error")).to_contain_text("has changed since")
            got = self.sql("SELECT title FROM lab.protocol WHERE code = %s", (code,))
            check(got == [("changed elsewhere",)], "the stale change was written: %r" % got)
            dlg.get_by_role("button", name="Cancel").click()
            expect(row).to_contain_text("changed elsewhere")

            asg = p.locator("#colony-body .card").filter(has=p.get_by_role("heading", name="Animals on protocols"))
            asg.get_by_role("button", name="Assign a protocol…").click()
            dlg.locator("input").nth(0).fill(sid)
            dlg.locator("select").select_option(code)
            dlg.get_by_role("button", name="Save").click()
            self.wait_toast(p, "%s is on %s now" % (sid, code))
            got = self.sql("SELECT protocol_code, assigned_on FROM lab.protocol_assignment_current WHERE subject_id = %s", (sid,))
            check(got == [(code, None)], "the assignment was stored as %r" % got)
            arow = asg.locator("tr").filter(has=p.get_by_text(sid, exact=True))
            arow.get_by_role("button", name="Withdraw…").click()
            dlg.locator("textarea").fill("page check: wrong animal")
            dlg.get_by_role("button", name="Withdraw").click()
            self.wait_toast(p, "withdrawn")
            got = self.sql("SELECT is_withdrawn, withdrawal_reason FROM lab.protocol_assignment_history "
                           "WHERE subject_id = %s AND protocol_code = %s", (sid, code))
            check(got == [(True, "page check: wrong animal")], "the withdrawal was stored as %r" % got)
        finally:
            self.close(ctx)

    def c_colony_master_log(self):
        """While the colony is entered in the master log (lab.colony_entry) the
        Colony tab says so and offers only the approved numbers; the link to
        add a litter opens the tab and no dialog; a page read before that is
        given the database's reason, writes nothing and then shows the
        notice."""
        ctx = self.context()
        try:
            tag = self.subjects["W"]
            code, pair = "R-TRANS-" + tag, "FPT " + tag
            self.sql("INSERT INTO lab.protocol (code) VALUES (%s)", (code,))
            self.sql("INSERT INTO lab.breeder_pair (pair_code) VALUES (%s)", (pair,))
            p = self.page(ctx, "colony-master-log")
            self.sign_in(p, self.A)
            p.keyboard.press("Alt+4")
            body, dlg, notice = p.locator("#colony-body"), p.locator("#dialog"), p.locator("#colony-notice")
            add = body.get_by_role("button", name="Add pair…")
            expect(add).to_be_visible()
            check(notice.count() == 0, "the notice is shown while the database has the colony")
            add.click()                             # a page that does not know it yet
            dlg.locator("input").nth(0).fill(pair + " new")
            self.sql("UPDATE lab.colony_entry SET entered_in = 'master_log'")
            dlg.locator("input").nth(0).press("Control+s")
            expect(dlg.locator(".error")).to_contain_text("colony records are entered in the master log until cut-over: ")
            expect(notice).to_have_text(re.compile("^Colony records are entered in the master log until cut-over; "
                                                   "this page shows what was copied from it"))
            check(self.sql("SELECT count(*) FROM lab.breeder_pair WHERE pair_code LIKE %s", (pair + "%",)) == [(1,)],
                  "a pair was written during the transition")
            dlg.get_by_role("button", name="Cancel").click()
            expect(body.locator("tr").filter(has=p.get_by_text(pair, exact=True))).to_be_visible()
            names = set(body.get_by_role("button").all_inner_texts())
            check(names == {"Reload", "Approved numbers…"}, "the tab offers %r" % sorted(names))
            p.evaluate("location.hash = '#colony/add-litter/' + encodeURIComponent(%s)" % json.dumps(pair))
            self.wait_until(lambda: p.evaluate("location.hash") == "#colony", "the address still asks for the dialog", page=p)
            with p.expect_response(lambda r: r.url.endswith("/api/colony")):
                body.get_by_role("button", name="Reload").click()
            expect(notice).to_be_visible()
            check(not p.evaluate("document.getElementById('dialog').open"), "the litter dialog opened")
            row = body.locator("tr").filter(has=p.get_by_text(code, exact=True))
            row.get_by_role("button", name="Approved numbers…").click()
            dlg.get_by_label("Approved number").fill("7")
            dlg.get_by_role("button", name="Save").click()
            self.wait_toast(p, "The approved number of")
            check(self.sql("SELECT approved_n FROM lab.protocol_species_limit WHERE protocol_code = %s", (code,)) == [(7,)],
                  "the approved number was not written")
            self.sql("UPDATE lab.colony_entry SET entered_in = 'database'")
            body.get_by_role("button", name="Reload").click()
            expect(add).to_be_visible()
            check(notice.count() == 0, "the notice is still shown after the cut-over")
        finally:
            self.sql("UPDATE lab.colony_entry SET entered_in = 'database'")
            self.close(ctx)

    def c_litter(self):
        """A litter added from the dashboard's link (#colony/add-litter/<pair>):
        the pair's next number and the next litter id are suggested and can be
        changed, its pups are listed from a count, with the next SUBJ-ID-0123
        ids, which cannot be typed, and written with it; an id another subject
        took meanwhile leaves nothing written, the dialog open and the rows
        with the ids free now; pups are added to it later from its row."""
        ctx = self.context()
        try:
            tag = self.subjects["W"]
            pair, dam, sire = "FP/P " + tag, "FPD-" + tag, "FPS-" + tag
            for s, x in ((dam, "F"), (sire, "M")):
                self.sql("INSERT INTO lab.subject (subject_id, project_id, species_code, sex) "
                         "VALUES (%s, %s, 'meriones_unguiculatus', %s)", (s, self.project_id, x))
            self.sql("INSERT INTO lab.breeder_pair (pair_code, dam_subject_id, sire_subject_id) VALUES (%s, %s, %s)", (pair, dam, sire))
            base = "FPL-" + tag + "-"
            for n in (8, 9):
                self.sql("INSERT INTO lab.litter (litter_id, pair_code, litter_number) VALUES (%s, %s, %s)", (base + "%03d" % n, pair, n - 7))
            p = self.page(ctx, "litter")
            self.sign_in(p, self.A)
            p.evaluate("h => { location.hash = h; }", "#colony/add-litter/" + pair.replace("/", "%2F").replace(" ", "%20"))
            dlg = p.locator("#dialog")
            expect(dlg.get_by_role("heading", name="Add a litter")).to_be_visible()
            # (a select's label holds the text of its options, so it is found by its beginning)
            pairs = dlg.locator("label").filter(has_text=re.compile("^Pair")).locator("select")
            project = dlg.locator("label").filter(has_text=re.compile("^Project of the pups")).locator("select")
            check(p.evaluate("location.hash") == "#colony", "the address still asks for the dialog")
            expect(pairs).to_have_value(pair)
            expect(dlg.get_by_label("Litter id")).to_have_value(base + "010")
            number = dlg.get_by_label("Litter number of the pair")
            expect(number).to_have_value("3")
            expect(dlg.locator("#litter-hint")).to_contain_text("Dam %s, sire %s" % (dam, sire))
            # a number the person typed is not replaced by a suggestion
            number.fill("4")
            pairs.select_option("")
            pairs.select_option(pair)
            expect(number).to_have_value("4")
            dlg.get_by_label("Born on").fill("2026-05-01")
            dlg.get_by_label("Pups, as the breeding record").fill("5")
            high = self.sql("SELECT coalesce(max(right(subject_id, 4)::int), 0) FROM lab.subject "
                            "WHERE subject_id ~ '^SUBJ-ID-[0-9]{4}$'")[0][0]
            ids = ["SUBJ-ID-%04d" % (high + k) for k in range(6)]   # ids[1] is the next
            dlg.get_by_label("How many to register").fill("3")
            expect(dlg.get_by_label("Subject id of pup 1")).to_have_value(ids[1])
            expect(dlg.get_by_label("Subject id of pup 3")).to_have_value(ids[3])
            expect(dlg.get_by_label("Subject id of pup 3")).not_to_be_editable()
            dlg.get_by_label("Sex of pup 1").select_option("F")
            dlg.get_by_label("Birth weight of pup 2").fill("2.90")
            dlg.get_by_role("button", name="Save").click()
            expect(dlg.locator(".error")).to_contain_text("Choose the project")
            project.select_option(self.project_id)
            self.sql("INSERT INTO lab.subject (subject_id, project_id, species_code) "
                     "VALUES (%s, %s, 'meriones_unguiculatus')", (ids[1], self.project_id))
            dlg.get_by_role("button", name="Save").click()
            expect(dlg.locator(".error")).to_contain_text("The next subject id is now " + ids[2])
            expect(dlg.get_by_label("Subject id of pup 1")).to_have_value(ids[2])
            expect(dlg.get_by_label("Sex of pup 1")).to_have_value("F")
            expect(dlg.get_by_label("Birth weight of pup 2")).to_have_value("2.90")
            check(self.sql("SELECT count(*) FROM lab.litter WHERE litter_id = %s", (base + "010",)) == [(0,)],
                  "a litter whose pups were refused was written")
            dlg.get_by_label("Birth weight of pup 3").press("Control+s")
            self.wait_toast(p, "3 pups registered")
            got = self.sql("SELECT s.subject_id, s.sex, s.date_of_birth::text, s.species_code, b.dam_subject_id, "
                           "b.sire_subject_id, b.birth_weight_g::text, l.litter_number, l.n_pups "
                           "FROM lab.birth_event b JOIN lab.event e USING (event_id) JOIN lab.subject s USING (subject_id) "
                           "JOIN lab.litter l USING (litter_id) WHERE l.litter_id = %s ORDER BY 1", (base + "010",))
            g = "meriones_unguiculatus"
            check(got == [(ids[2], "F", "2026-05-01", g, dam, sire, None, 4, 5),
                          (ids[3], "U", "2026-05-01", g, dam, sire, "2.90", 4, 5),
                          (ids[4], "U", "2026-05-01", g, dam, sire, None, 4, 5)], "stored as %r" % got)
            card = p.locator("#colony-body .card").filter(has=p.get_by_role("heading", name="Litters", exact=True))
            row = card.locator("tr").filter(has=p.get_by_text(base + "010", exact=True))
            row.get_by_role("button", name="Add pups…").click()
            dlg.get_by_label("How many to register").fill("1")
            expect(dlg.get_by_label("Subject id of pup 1")).to_have_value(ids[5])
            project.select_option(self.project_id)
            dlg.get_by_role("button", name="Save").click()
            self.wait_toast(p, "1 pup registered: " + ids[5])
            expect(row.locator("td").nth(5)).to_have_text("4")
        finally:
            self.close(ctx)

    def c_weight_colours(self):
        ctx = self.context()
        try:
            p = self.page(ctx, "weight")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "G")
            expect(p.locator("#entry-panel h2")).to_contain_text("FP weight")
            card, line = p.locator("#subject-card"), p.locator("#weight-line")
            # (a baseline of 70 g: "baseline weight" is defined in g by the first subject that set it)
            cases = [("59.5", "ok", "85.0% of baseline"), ("59.49", "low", "84.99% of baseline"),
                     ("59.4999", "low", "84.9999% of baseline"), ("56.01", "low", "80.01% of baseline"),
                     ("56", "critical", "80.0% of baseline"), ("55.99", "critical", "80.0% of baseline"),
                     ("1e3", "none", "none recorded"), ("", "none", "none recorded")]
            seen = []
            for value, band, text in cases:
                p.fill("#f-0", value)
                expect(line).to_contain_text(text)
                cls = card.get_attribute("class") or ""
                got = "critical" if "weight-critical" in cls else "low" if "weight-low" in cls else "ok" if "%" in line.inner_text() else "none"
                seen.append((value, got))
                check(got == band, "%s g against a baseline of 70 g: the card is %s, not %s (%s)"
                      % (value, got, band, line.inner_text()))
            expect(line).to_contain_text("none recorded")
            p.fill("#f-0", "55")
            expect(line).to_contain_text("78.6% of baseline")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Saved.")
            p.reload()
            expect(p.locator("#subject-card h2")).to_have_text(sid)
            expect(p.locator("#weight-line")).to_contain_text("78.6% of baseline")
            check("weight-critical" in (p.locator("#subject-card").get_attribute("class") or ""),
                  "the card is not red after a reload with 55 g on record")
            expect(p.locator("#entry-panel .header-card")).to_contain_text("55 g · 78.6% of baseline 70 g")
        finally:
            self.close(ctx)

    def c_plot(self):
        ctx = self.context()
        try:
            p = self.page(ctx, "plot")
            self.sign_in(p, self.A)
            self.open_subject(p, "P")
            self.fill_in(p, "FP plot")
            area = p.locator("#plot-area")
            area.locator("svg").wait_for()
            self_line = area.locator("path.plot-line.self")
            expect(self_line).to_have_count(1)
            d = self_line.get_attribute("d")
            check(d.count("M") == 2 and d.count("L") == 1,
                  "the line over sessions 1, (gap), 3, 4 is %r: a gap must not be joined" % d)
            expect(area.locator("circle.plot-dot.self")).to_have_count(3)
            p.locator("#plot-mean").check()
            p.locator("#plot-all").check()
            expect(area.locator("path.plot-line.other")).to_have_count(1)
            p.locator("#plot-values summary").click()
            table = p.locator("#plot-table table")
            expect(table.locator("tbody tr")).to_have_count(4)
            heads = table.locator("thead th").all_inner_texts()
            rows = [r.locator("td").all_inner_texts() for r in table.locator("tbody tr").all()]
            hi = {h: i for i, h in enumerate(heads)}
            own = [r[3] for r in rows]
            check(own == ["10", "", "12.5", "11"], "this subject's values in the table: %r" % own)
            mi = [i for i, h in enumerate(heads) if h.startswith("Mean")][0]
            ni = hi["Subjects in the mean"]
            check(decimal.Decimal(rows[0][mi]) == 15 and rows[0][ni] == "2",
                  "mean at session 1 is %r of n=%r; by hand (10 + 20) / 2 = 15, n = 2" % (rows[0][mi], rows[0][ni]))
            check(decimal.Decimal(rows[1][mi]) == 30 and rows[1][ni] == "1",
                  "mean at session 2 is %r of n=%r; by hand 30, n = 1" % (rows[1][mi], rows[1][ni]))
            ticks = area.locator("text.plot-tick").all_text_contents()
            check("n" in ticks and "2" in ticks, "n is not shown under the axis: %r" % ticks)
            # the readout, from the keyboard
            area.locator("svg").focus()
            p.keyboard.press("ArrowRight")
            expect(area.locator(".plot-tip .tip-head")).to_have_text("Session 4")
            p.keyboard.press("ArrowLeft")
            expect(area.locator(".plot-tip .tip-head")).to_have_text("Session 3")
            expect(area.locator(".plot-tip")).to_contain_text("12.5 ml")
            # a yes/no field: dots, and no comparison
            p.select_option("#plot-var", "fp flag")
            expect(p.locator("#plot-compare")).to_be_hidden()
            expect(area.locator("path.plot-line.self")).to_have_count(0)
            expect(area.locator("circle.plot-dot.self")).to_have_count(3)
            p.select_option("#plot-var", "fp level")
            expect(area.locator("path.plot-line.self")).to_have_count(1)
            # save another entry: the plot gains a session
            p.fill("#f-occurred", "2026-11-06T09:00")
            p.fill("#f-0", "13")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Saved.")
            expect(area.locator("circle.plot-dot.self")).to_have_count(4)
            # withdraw the first entry: it is gone, the later sessions move down one
            first = p.locator("#history-panel tbody tr").filter(has_text="2026-11-01")
            first.get_by_role("button", name="Withdraw").click()
            p.locator("#dialog input").fill("entered on the wrong day")
            p.locator("#dialog").get_by_role("button", name="Withdraw").click()
            self.wait_toast(p, "Entry withdrawn.")
            expect(area.locator("circle.plot-dot.self")).to_have_count(3)
            if p.locator("#plot-values").get_attribute("open") is None:
                p.locator("#plot-values summary").click()
            expect(p.locator("#plot-table table tbody tr")).to_have_count(4)
            rows = [r.locator("td").all_inner_texts() for r in p.locator("#plot-table table tbody tr").all()]
            own = [r[3] for r in rows]
            check(own == ["", "12.5", "11", "13"], "after withdrawing session 1 the values are %r" % own)
            # Alt+P from elsewhere goes to the plot
            p.locator("#subject-search").focus()
            p.keyboard.press("Alt+p")
            p.wait_for_function("() => document.activeElement && document.activeElement.id === 'plot-var'")
            # fold it: it stays folded after a reload
            p.locator("#plot-card > summary").click()
            # the <details> toggle event, which stores the choice, is queued: let it run
            p.wait_for_function("() => localStorage.getItem('caraslab-forms-plot-open') === '0'", timeout=5000)
            p.reload()
            p.locator("#plot-card").wait_for(state="attached")
            check(p.locator("#plot-card").get_attribute("open") is None, "the folded plot opened again after a reload")
        finally:
            self.close(ctx)

    def c_keyboard_shortcuts(self):
        ctx = self.context()
        try:
            p = self.page(ctx, "keys")
            self.sign_in(p, self.A)
            p.keyboard.press("Control+Shift+Slash")
            expect(p.locator("#dialog")).to_contain_text("Keyboard shortcuts")
            p.keyboard.press("Escape")
            expect(p.locator("#dialog")).not_to_be_visible()
            for key, view in (("Alt+2", "templates"), ("Alt+3", "outbox"), ("Alt+1", "enter")):
                p.keyboard.press(key)
                expect(p.locator("#view-" + view)).to_be_visible()
            p.locator("#btn-theme").focus()
            p.keyboard.press("Control+k")
            p.wait_for_function("() => document.activeElement.id === 'subject-search'")
            with p.expect_file_chooser(timeout=5000):
                p.keyboard.press("Control+o")
            expect(p.locator("#view-outbox")).to_be_visible()
            sid = self.open_subject(p, "K")
            self.fill_in(p, "FP all types")
            p.locator("#history-panel tbody tr").first.focus()
            p.keyboard.press("Control+e")
            dlg = p.locator("#dialog")
            ta = dlg.locator("textarea")
            expect(ta).to_have_value("first note")
            ta.fill("second note")
            ta.press("Control+Enter")
            self.wait_toast(p, "Note saved.")
            check(self.entries_of(sid)[0][3] == "second note", "note stored as %r" % self.entries_of(sid)[0][3])
            p.locator("#history-panel tbody tr").first.get_by_role("button", name="history").click()
            expect(dlg).to_contain_text("first note")
            expect(dlg).to_contain_text("second note")
            p.keyboard.press("Escape")
            self.csv_wait(sid, lambda rows: any("second note" in r for r in rows[1:]), "the CSV does not have the new note")
        finally:
            self.close(ctx)

    # ---------------------------------------------------------- help links
    def c_help_links(self):
        """Every view and dialog links the wiki's page about it, signed out too;
        F1 opens it without leaving the page; --help-url moves them or hides
        them all."""
        wiki = "https://github.com/dstolz/CarasLabDB/wiki/"
        with open(os.path.join(REPO, "wiki", "help-topics.json"), encoding="utf-8") as fh:
            topics = json.load(fh)["topics"]

        def url(topic, base=wiki):
            t = topics[topic]
            return base + t["page"] + ("#" + t["anchor"] if t["anchor"] else "")

        def browser():
            ctx = self.context()
            for site in ("https://github.com/**", "https://help.example/**"):
                ctx.route(site, lambda r: r.fulfill(status=200, body="help", content_type="text/plain"))
            return ctx

        def f1(p, ctx, want):
            here = p.url
            with ctx.expect_page(timeout=5000) as new:
                p.keyboard.press("F1")
            got = new.value
            got.wait_for_load_state()
            check(got.url == want, "F1 opened %s, not %s" % (got.url, want))
            got.close()
            check(p.url == here, "F1 navigated the page away to %s" % p.url)

        ctx = browser()
        try:
            p = self.page(ctx, "help")
            p.goto(BASE)
            p.locator("#login-form").wait_for(state="visible")
            top, dlg = p.locator("#help-top"), p.locator("#dialog")
            link = dlg.locator("a.dialog-help")
            expect(top).to_be_visible()
            expect(top).to_have_attribute("href", url("forms.sign-in"))
            expect(top).to_have_attribute("target", "_blank")
            expect(top).to_have_attribute("rel", "noopener noreferrer")
            f1(p, ctx, url("forms.sign-in"))
            p.fill("#login-name", self.A)
            p.fill("#login-pass", "not the password")
            p.click("#login-form button[type=submit]")
            expect(p.locator("#login-help-link")).to_have_attribute("href", url("forms.messages"))
            self.sign_in(p, self.A, goto=False)
            for key, topic in (("Alt+2", "forms.templates"), ("Alt+3", "forms.unsent"),
                               ("Alt+4", "forms.colony"), ("Alt+1", "forms.enter")):
                p.keyboard.press(key)
                expect(top).to_have_attribute("href", url(topic))
                f1(p, ctx, url(topic))
            p.keyboard.press("Alt+2")
            p.get_by_role("button", name="New template").click()
            expect(top).to_have_attribute("href", url("forms.templates.build"))
            p.locator("#builder").get_by_role("button", name="Close").click()
            expect(top).to_have_attribute("href", url("forms.templates"))
            p.keyboard.press("Alt+4")
            p.locator("#colony-body").get_by_role("button", name="Add pair…").click()
            expect(link).to_have_attribute("href", url("forms.colony.pairs"))
            f1(p, ctx, url("forms.colony.pairs"))
            p.keyboard.press("Control+Shift+Slash")          # over it: the list's own
            expect(p.locator("dialog[open]")).to_have_count(2)
            f1(p, ctx, url("forms.shortcuts"))
            p.keyboard.press("Escape")
            p.keyboard.press("Escape")
            expect(dlg).not_to_be_visible()
            p.keyboard.press("Alt+1")
            self.open_subject(p, "K")
            p.locator("#subject-card .baseline-line button").click()
            expect(link).to_have_attribute("href", url("forms.baseline"))
            # the dialog's own first field keeps the focus, not the help link
            expect(dlg.locator("input").first).to_be_focused()
            p.keyboard.press("Escape")
            p.locator("#btn-logout").click()
            p.locator("#login-form").wait_for(state="visible")
            expect(top).to_have_attribute("href", url("forms.sign-in"))
        finally:
            self.close(ctx)

        try:
            for option, base in (("", None), ("https://help.example/lab/wiki/", "https://help.example/lab/wiki/")):
                self.server.stop()
                self.server.extra = ["--help-url", option]
                self.server.start()
                ctx = browser()
                try:
                    p = self.page(ctx, "help-url")
                    self.sign_in(p, self.A)
                    top = p.locator("#help-top")
                    if base:
                        expect(top).to_have_attribute("href", url("forms.enter", base))
                        f1(p, ctx, url("forms.enter", base))
                        continue
                    p.keyboard.press("Control+Shift+Slash")
                    expect(p.locator("#dialog")).to_contain_text("Keyboard shortcuts")
                    check("F1" not in p.locator("#dialog").inner_text(), "F1 is listed with help off")
                    check(p.locator("a.help-link:visible").count() == 0, "a help link shows with --help-url ''")
                    check(p.locator("a.help-link[href]").count() == 0, "a help link has an address with --help-url ''")
                    n = len(ctx.pages)
                    p.keyboard.press("F1")
                    p.wait_for_timeout(500)
                    check(len(ctx.pages) == n, "F1 opened a page with --help-url ''")
                finally:
                    self.close(ctx)
        finally:
            self.server.stop()
            self.server.extra = []
            self.server.start()

    # ---------------------------------------------------------- item 1
    def _held_send(self, p, sid):
        """Open SID's form, hold api/entry/submit, save; returns (held routes, item)."""
        held = []
        p.route("**/api/entry/submit", lambda r: held.append(r))
        self.open_subject(p, sid)
        self.fill_in(p, "FP all types")
        p.fill("#f-0", "2")
        p.fill("#f-label", "held-" + secrets.token_hex(2))
        p.keyboard.press("Control+s")
        self.wait_until(lambda: len(held) == 1, "the save did not send", page=p)
        items = self.outbox(p)
        check(len(items) == 1, "the outbox has %d items during the send" % len(items))
        return held, items[0]

    def _discard_from_unsent(self, p):
        p.keyboard.press("Alt+3")
        row = p.locator("#outbox-list tbody tr")
        expect(row).to_have_count(1)
        row.get_by_role("button", name="Discard").click()
        p.locator("#dialog").get_by_role("button", name="Discard").click()

    def c_discard_while_send_fails(self):
        ctx = self.context()
        try:
            p = self.page(ctx, "discard-fail")
            self.sign_in(p, self.A)
            held, item = self._held_send(p, "D")
            self._discard_from_unsent(p)
            p.wait_for_timeout(1000)
            check(len(self.outbox(p)) == 1, "Discard took the item out while it was being sent")
            held[0].abort("connectionrefused")
            expect(p.locator("#outbox-count")).to_have_text("0")
            p.wait_for_timeout(2000)
            left = self.outbox(p)
            check(left == [], "the discarded item came back into the outbox: %r" % [(i["id"], i["state"]) for i in left])
            expect(p.locator("#outbox-count")).to_have_text("0")
            expect(p.locator("#outbox-list")).to_contain_text("Nothing is waiting")
            check(self.sql("SELECT count(*) FROM lab.event WHERE event_id = %s", (item["id"],))[0][0] == 0,
                  "the discarded entry is in the database")
        finally:
            self.close(ctx)

    def c_discard_while_send_succeeds(self):
        ctx = self.context()
        try:
            p = self.page(ctx, "discard-ok")
            self.sign_in(p, self.A)
            held, item = self._held_send(p, "D")
            self._discard_from_unsent(p)
            p.wait_for_timeout(1000)
            check(len(self.outbox(p)) == 1, "Discard took the item out while it was being sent")
            held[0].continue_()
            self.wait_toast(p, "Not discarded: it is no longer in the outbox as shown. It was sent to the database")
            if self.args.verbose:
                p.wait_for_timeout(1000)
                print("     toasts: %r; shown now: %r" % (self.toasts(p), p.locator("#toast").inner_text()), flush=True)
            check(self.outbox(p) == [], "the outbox still holds the item")
            expect(p.locator("#outbox-count")).to_have_text("0")
            check(self.sql("SELECT count(*) FROM lab.event WHERE event_id = %s", (item["id"],))[0][0] == 1,
                  "the entry that reached the server is not in the database once")
        finally:
            self.close(ctx)

    def c_failed_send_keeps_removal(self):
        """An item removed by another writer during a send that then fails is not written back."""
        ctx = self.context()
        try:
            p = self.page(ctx, "removed-during-send")
            self.sign_in(p, self.A)
            held, item = self._held_send(p, "D")
            p.evaluate(OUTBOX_WRITE_JS, ["delete", item])
            held[0].abort("connectionrefused")
            p.wait_for_timeout(2000)
            left = self.outbox(p)
            check(left == [], "a failed send wrote back an item removed meanwhile: %r" % [(i["id"], i["state"]) for i in left])
            expect(p.locator("#outbox-count")).to_have_text("0")
        finally:
            self.close(ctx)

    def c_sent_keeps_replacement(self):
        """An item replaced (same id, another place) during a send that succeeds is not deleted by it."""
        ctx = self.context()
        try:
            p = self.page(ctx, "replaced-during-send")
            self.sign_in(p, self.A)
            held, item = self._held_send(p, "D")
            other = dict(item, seq=item["seq"] + 1000)
            p.evaluate(OUTBOX_WRITE_JS, ["put", other])
            held[0].continue_()
            p.wait_for_timeout(1500)
            left = self.outbox(p)
            check(len(left) == 1 and left[0]["seq"] == other["seq"],
                  "the send's result deleted an item replaced during the send: outbox %r" % [(i["id"], i["seq"]) for i in left])
            p.evaluate(OUTBOX_WRITE_JS, ["delete", item])  # tidy
        finally:
            self.close(ctx)

    # ---------------------------------------------------------- item 2
    def c_stale_subject_answer(self):
        ctx = self.context()
        try:
            p = self.page(ctx, "stale-subject")
            self.sign_in(p, self.A)
            SA, SB = self.subjects["A"], self.subjects["B"]
            held = []

            def route(r):
                u = urllib.parse.urlsplit(r.request.url)
                if u.path.endswith("/api/subject") and urllib.parse.parse_qs(u.query).get("subject") == [SA]:
                    held.append(r)
                else:
                    r.continue_()
            p.route(re.compile(r"/api/subject\?"), route)
            p.keyboard.press("Control+k")
            p.fill("#subject-search", SA)
            p.locator("#subject-results li").filter(has=p.get_by_text(SA, exact=True)).first.click()
            self.wait_until(lambda: len(held) == 1, "the pick of A was not asked for", page=p)
            self.open_subject(p, "B")
            expect(p.locator("#entry-panel h2")).to_contain_text("FP all types")
            with p.expect_response(lambda r: "/api/subject?" in r.url and SA in r.url):
                held[0].continue_()
            p.wait_for_timeout(1000)
            got = p.locator("#subject-card h2").inner_text()
            check(got == SB, "the late answer for %s replaced the subject picked after it: the card shows %s" % (SA, got))
            check(p.input_value("#subject-search") == SB, "the search box shows %r" % p.input_value("#subject-search"))
            ctx_subject = p.evaluate(GET_JS, "api/session")  # page still usable
            check(ctx_subject["status"] == 200, "the page cannot ask the server")
        finally:
            self.close(ctx)

    def c_stale_subject_form_answer(self):
        ctx = self.context()
        try:
            p = self.page(ctx, "stale-sf")
            self.sign_in(p, self.A)
            sf1 = self.sf[("Q", "fp all")]
            held = []

            def route(r):
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(r.request.url).query)
                (held.append(r) if q.get("subject_form") == [sf1] else r.continue_())
            p.route(re.compile(r"/api/context\?"), route)
            self.open_subject(p, "Q")
            expect(p.locator("#subject-card .sf")).to_have_count(2)

            def card(label):
                return p.locator("#subject-card .sf").filter(has=p.locator(".title", has_text=label))
            card("FP all types").get_by_role("button", name="Fill in").click()
            self.wait_until(lambda: len(held) == 1, "the first form was not asked for", page=p)
            card("FP second").get_by_role("button", name="Fill in").click()
            expect(p.locator("#entry-panel h2")).to_contain_text("FP second")
            with p.expect_response(lambda r: "/api/context?" in r.url and sf1 in r.url):
                held[0].continue_()
            p.wait_for_timeout(1000)
            got = p.locator("#entry-panel h2").inner_text()
            check("FP second" in got, "the late answer for the first form replaced the second: the form shows %r" % got)
            check("FP second" in p.locator("#subject-card .sf.selected .title").inner_text(),
                  "the selected form is not the second")
            labels = p.locator("#entry-panel .flabel").all_inner_texts()
            check(any(t.startswith("Other") for t in labels), "the fields shown are not the second form's: %r" % labels)
        finally:
            self.close(ctx)

    # ---------------------------------------------------------- item 3
    def c_send_hang_timeout(self):
        ctx = self.context(clock=True)
        try:
            p = self.page(ctx, "hang")
            self.sign_in(p, self.A)
            sid = self.subjects["H"]
            held, item = self._held_send(p, "H")
            expect(p.locator("#entry-panel .entry-actions")).to_contain_text("Saving")
            p.wait_for_timeout(500)
            check(p.evaluate("navigator.locks.query().then((q) => q.held.length)") == 1,
                  "the outbox lock is not held during the send")
            # the page's clock (Playwright's, installed before the page loaded)
            # runs on as well; a few seconds have passed since the send began
            p.clock.fast_forward("02:45")
            p.wait_for_timeout(500)
            check(self.outbox(p)[0].get("attempts", 0) == 0, "the send was given up before 180 s")
            check(p.evaluate("navigator.locks.query().then((q) => q.held.length)") == 1,
                  "the outbox lock was given up before 180 s")
            p.clock.fast_forward("00:20")
            self.wait_toast(p, "The server could not be reached. The entry is kept in this browser", timeout=5000)
            items = self.outbox(p)
            check(len(items) == 1 and items[0]["state"] == "waiting" and items[0]["attempts"] == 1,
                  "after the timeout the outbox is %r" % [(i["state"], i["attempts"], i["last_error"]) for i in items])
            check(p.evaluate("navigator.locks.query().then((q) => q.held.length)") == 0,
                  "the outbox lock is still held after the timeout")
            check(p.locator("#f-0").input_value() == "", "the form was not cleared for the next entry")
            p.unroute("**/api/entry/submit")
            try:
                held[0].abort()
            except Exception:
                pass
            p.keyboard.press("Alt+3")
            expect(p.locator("#outbox-list")).to_contain_text("waiting (unreachable)")
            p.get_by_role("button", name="Send now").click()
            expect(p.locator("#outbox-count")).to_have_text("0")
            rows = self.entries_of(sid)
            check(len(rows) == 1 and rows[0][0] == item["id"], "after Send now the database has %r" % rows)
            if self.args.verbose:
                print("     toasts: %r" % self.toasts(p), flush=True)
        finally:
            self.close(ctx)

    # ---------------------------------------------------------- item 4
    def c_correction_keeps_stored_times(self):
        ctx = self.context()
        try:
            p = self.page(ctx, "correct")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "C")
            self.fill_in(p, "FP all types")
            served = p.evaluate(GET_JS, "api/entries?subject_form=" + self.sf[("C", "fp all")])["data"]["entries"][0]
            old = self.entries_of(sid)
            check(len(old) == 1, "setup: %r" % old)
            bodies = self.submits(p)
            p.locator("#history-panel tbody tr").first.get_by_role("button", name="Correct").click()
            expect(p.locator("#entry-panel h2")).to_contain_text("Correct the entry of C1")
            expect(p.locator("#f-0")).to_have_value("5")
            p.fill("#f-0", "6")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Correction saved")
            check(len(bodies) == 1, "%d submits" % len(bodies))
            b = bodies[0]
            wrong = []
            if b["occurred_at"] != served["occurred_at"]:
                wrong.append("the session time sent is %r, not the text the server gave, %r" % (b["occurred_at"], served["occurred_at"]))
            if b["values"].get("fp moment") != self.corr_moment:
                wrong.append("the untouched datetime value was sent as %r, not as stored, %r" % (b["values"].get("fp moment"), self.corr_moment))
            check(not wrong, "; ".join(wrong))
            check(b["supersedes"] == self.corr_id and b["session_label"] == "C1", "correction body %r" % b)
            new = self.entries_of(sid)
            check(len(new) == 1 and new[0][6] == self.corr_id, "after the correction: %r" % new)
            check(new[0][1] == old[0][1], "the session time changed from %s to %s" % (old[0][1], new[0][1]))
            check(new[0][2] == {"fp volume": "6", "fp moment": self.corr_moment},
                  "the corrected entry stores %r" % new[0][2])
            check(new[0][3] == "orig note", "the note became %r" % new[0][3])
            self.csv_wait(sid, lambda rows: len(rows) == 2 and "6" in rows[1], "the CSV does not show the correction")
        finally:
            self.close(ctx)

    # ---------------------------------------------------------- item 5
    def c_other_tab_signin(self):
        ctx = self.context()
        try:
            p2 = self.page(ctx, "tab2")
            p2.goto(BASE)
            p2.locator("#login-form").wait_for(state="visible")
            p1 = self.page(ctx, "tab1")
            self.sign_in(p1, self.A)
            sid = self.open_subject(p1, "X")
            self.fill_in(p1, "FP all types")
            old_token = [c for c in ctx.cookies() if c["name"] == "caraslab-forms"][0]["value"]
            check(self.connections(self.A) >= 1, "no connection for the member")
            a_before = self.connections(self.A)
            self.sign_in(p2, self.B, goto=False)
            new_token = [c for c in ctx.cookies() if c["name"] == "caraslab-forms"][0]["value"]
            check(new_token != old_token, "the cookie did not change")
            # the earlier session is ended: its connection is closed, its cookie no longer works
            self.wait_until(lambda: self.connections(self.A) == a_before - 1,
                            "the earlier session's connection stays open (%d)" % self.connections(self.A), page=p1)
            rq = self.pw.request.new_context(base_url=BASE, extra_http_headers={"Cookie": "caraslab-forms=" + old_token})
            try:
                st = rq.get("api/session").json()
            finally:
                rq.dispose()
            check(st.get("signed_in") is False, "the earlier session's cookie still works: %r" % st)
            # tab 1 still shows A and saves
            p1.fill("#f-0", "9")
            p1.fill("#f-label", "X1")
            with p1.expect_response(lambda r: r.url.endswith("/api/entry/submit")) as ri:
                p1.keyboard.press("Control+s")
            r = ri.value
            check(r.status == 401 and r.json().get("signed_out") is True, "answered %s %r" % (r.status, r.json()))
            check(r.request.headers.get("x-caraslab-login") == urllib.parse.quote(self.A), "the POST named %r" % r.request.headers.get("x-caraslab-login"))
            p1.locator("#login-form").wait_for(state="visible")
            expect(p1.locator("#login-error")).to_contain_text("signed in again since this page did")
            check(self.entries_of(sid) == [], "something was recorded: %r" % self.entries_of(sid))
            check(self.sql("SELECT count(*) FROM lab.event WHERE recorded_login = %s", (self.B,))[0][0] == 0,
                  "an event was recorded under the login the page did not show")
            items = self.outbox(p1)
            check(len(items) == 1 and items[0]["login"] == self.A and items[0]["state"] == "waiting",
                  "the entry is not waiting for its author: %r" % [(i["login"], i["state"]) for i in items])
            # its author signs in again in tab 1: it is sent, once, as A
            self.sign_in(p1, self.A, goto=False)
            expect(p1.locator("#outbox-count")).to_have_text("0")
            rows = self.entries_of(sid)
            check(len(rows) == 1 and rows[0][5] == self.A, "after signing in again: %r" % rows)
        finally:
            self.close(ctx)

    # ---------------------------------------------------------- item 6
    OFFLINE_STEPS = ("offline_page_loads", "offline_entry_kept", "offline_stated_end", "offline_entry_sent_once",
                     "offline_resend_idempotent", "offline_signout_reload")

    def c_offline(self):
        """Reports each step itself (OFFLINE_STEPS)."""
        if self.args.forms_js:
            raise Skip("service workers are blocked with --forms-js")
        steps = iter(self.OFFLINE_STEPS)
        cur = [next(steps)]

        def passed():
            self.report("ok", cur[0])
            cur[0] = next(steps, None)
        try:
            self._offline_steps(passed)
        except Exception as e:
            why = " ".join(str(e).split())[:600]
            if not isinstance(e, AssertionError):
                why = "%s: %s" % (type(e).__name__, why)
            self.report("FAIL", cur[0], why)
            for n in steps:
                self.report("SKIP", n, "not reached: %s failed" % cur[0])
        return "reported"

    def _offline_steps(self, passed):
        ctx = self.context(sw=True, clock=True)
        sid = self.subjects["O"]
        try:
            p = self.page(ctx, "offline")
            self.sign_in(p, self.A)
            self.open_subject(p, "O")
            self.fill_in(p, "FP all types")
            p.wait_for_function("() => navigator.serviceWorker.controller !== null", timeout=20000)
            self.wait_until(lambda: p.evaluate("() => caches.keys().then((k) => k.some((n) => n.startsWith('caraslab-forms-page-')))"),
                            "the service worker kept no copy of the page", timeout=20, page=p)
            p.keyboard.press("Alt+3")
            expect(p.locator("#worker-note")).to_contain_text("This page is kept in this browser")
            p.keyboard.press("Alt+1")
            # --- the page loads with the server unreachable
            self.server.stop()
            p.reload()
            ban = p.locator("#offline")
            expect(ban).to_be_visible()
            expect(ban).to_contain_text("New entries are kept in this browser, as %s, until" % self.A)
            expect(ban).to_contain_text("This page is the copy kept in this browser")
            expect(p.locator("#subject-card h2")).to_have_text(sid)
            expect(p.locator("#entry-panel")).to_contain_text("Offline: this form is as read in this browser at")
            passed()
            # --- an entry made offline is kept for the stated login
            p.fill("#f-0", "7")
            p.fill("#f-label", "O1")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Kept in this browser (offline)")
            items = self.outbox(p)
            check(len(items) == 1 and items[0]["login"] == self.A and items[0]["state"] == "waiting",
                  "outbox %r" % items)
            kept = items[0]
            passed()
            # --- after the stated end: refused, the form keeps what was typed
            rec = p.evaluate("""async () => { const db = await new Promise((res) => { const r = indexedDB.open("caraslab-forms-context", 1); r.onsuccess = () => res(r.result); });
                return await new Promise((res) => { const r = db.transaction("context").objectStore("context").get("session"); r.onsuccess = () => res(r.result); }); }""")
            check(rec and rec["login"] == self.A, "the kept statement is %r" % rec)
            left_ms = rec["expires_at"] - p.evaluate("Date.now()")
            check(1700e3 < left_ms <= 1800e3, "the stated end is %d ms away; the idle limit is 30 min" % left_ms)
            p.fill("#f-0", "8")
            p.fill("#f-label", "O2")
            p.clock.fast_forward(int(left_ms) + 2000)
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Your sign-in ended at")
            check(p.input_value("#f-0") == "8", "the form did not keep the typed value")
            check(len(self.outbox(p)) == 1, "an entry was kept after the stated end of the sign-in")
            expect(ban).to_contain_text("ended at")
            passed()
            # --- the server comes back (its sessions are gone): sign in, sent once
            self.server.start()
            p.keyboard.press("Alt+3")
            p.get_by_role("button", name="Send now").click()
            p.locator("#login-form").wait_for(state="visible")
            expect(p.locator("#login-error")).to_contain_text("Your sign-in has ended")
            self.sign_in(p, self.A, goto=False)
            expect(p.locator("#outbox-count")).to_have_text("0", timeout=20000)
            rows = self.entries_of(sid)
            check(len(rows) == 1 and rows[0][0] == kept["id"] and rows[0][2] == {"fp volume": "7"},
                  "after reconnection the database has %r" % rows)
            passed()
            # --- sending it again is idempotent
            r = p.evaluate(POST_JS, ["api/entry/submit", kept["payload"], self.A])
            check(r["status"] == 200 and r["data"]["outcome"] == "existing", "a resend was answered %r" % r)
            check(len(self.entries_of(sid)) == 1 and self.sql(
                "SELECT count(*) FROM lab.event WHERE event_id = %s", (kept["id"],))[0][0] == 1, "a resend made a second event")
            passed()
            # --- sign out, server down, reload: not signed in, nothing kept
            # (the entry refused after the stated end is still on the form: asked about)
            p.keyboard.press("Alt+1")
            check(p.input_value("#f-0") == "8", "the form did not keep the refused entry through the sign-in")
            p.click("#btn-logout")
            self._asked(p, "discard")
            p.locator("#login-form").wait_for(state="visible")
            keys = p.evaluate(CONTEXT_STORE_JS)
            check(keys == [], "after signing out the context store holds %r" % keys)
            self.server.stop()
            p.reload()
            p.locator("#login-form").wait_for(state="visible")
            check(p.locator("#tabs").is_hidden(), "signed in after a sign-out and a reload offline")
            expect(p.locator("#login-error")).to_contain_text("cannot be reached")
            passed()
        finally:
            self.close(ctx)
            if not self.server.proc:
                self.server.start()

    def c_offline_stated_login(self):
        if self.args.forms_js:
            raise Skip("not with --forms-js")
        ctx = self.context()
        try:
            p2 = self.page(ctx, "stated-2")
            p2.goto(BASE)
            p2.locator("#login-form").wait_for(state="visible")
            p1 = self.page(ctx, "stated-1")
            self.sign_in(p1, self.A)
            self.open_subject(p1, "Y")
            self.fill_in(p1, "FP all types")
            self.sign_in(p2, self.B, goto=False)
            self.server.stop()
            try:
                p1.keyboard.press("Control+k")
                p1.fill("#subject-search", "zz")
                expect(p1.locator("#net")).to_have_text("Server unreachable")
                p1.fill("#f-0", "5")
                p1.fill("#f-label", "Y1")
                p1.keyboard.press("Control+s")
                self.wait_toast(p1, "that is now %s" % self.B)
                check(self.outbox(p1) == [], "an entry was kept for a login other than the one last stated")
                check(p1.input_value("#f-0") == "5", "the form did not keep the typed value")
            finally:
                self.server.start()
        finally:
            self.close(ctx)

    def c_send_now_after_network_error(self):
        """One save whose send cannot reach the server, then Send now: the
        entry is sent, and the page must not say that nothing could be sent."""
        ctx = self.context()
        try:
            p = self.page(ctx, "send-now")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "N")
            self.fill_in(p, "FP all types")
            p.route("**/api/entry/submit", lambda r: r.abort("connectionrefused"))
            p.fill("#f-0", "3")
            p.fill("#f-label", "N1")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "The server could not be reached")
            p.unroute("**/api/entry/submit")
            p.keyboard.press("Alt+3")
            expect(p.locator("#outbox-count")).to_have_text("1")
            n = len(self.toasts(p))
            p.get_by_role("button", name="Send now").click()
            expect(p.locator("#outbox-count")).to_have_text("0")
            p.wait_for_timeout(1000)
            rows = self.entries_of(sid)
            check(len(rows) == 1, "Send now did not send the entry: %r" % rows)
            said = self.toasts(p)[n:]
            check("Nothing could be sent now." not in said,
                  "Send now sent the entry (it is in the database, the outbox is empty) but the page said %r" % said)
        finally:
            self.close(ctx)

    def c_import_json(self):
        ctx = self.context()
        dl = os.path.join(self.run_dir, "downloads")
        os.makedirs(dl, exist_ok=True)
        try:
            p = self.page(ctx, "import")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "I")
            self.fill_in(p, "FP all types")
            p.route("**/api/entry/submit", lambda r: r.abort("connectionrefused"))
            p.fill("#f-0", "4.20")
            p.fill("#f-label", "I1")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "The server could not be reached")
            p.unroute("**/api/entry/submit")
            p.keyboard.press("Alt+3")
            with p.expect_download() as d:
                p.get_by_role("button", name="Download (JSON)").click()
            path = os.path.join(dl, "outbox.json")
            d.value.save_as(path)
            doc = json.load(open(path, encoding="utf-8"))
            check(doc["format"] == "caraslab-forms-outbox/1" and len(doc["items"]) == 1, "download: %r" % doc)
            self._discard_from_unsent(p)
            expect(p.locator("#outbox-count")).to_have_text("0")

            def imp(file):
                with p.expect_file_chooser() as fc:
                    p.keyboard.press("Control+o")
                fc.value.set_files(file)
                dlg = p.locator("#dialog")
                expect(dlg).to_be_visible()
                expect(dlg.locator("h2")).to_have_text("Import from " + os.path.basename(file))
                t = " ".join(dlg.inner_text().split())
                dlg.get_by_role("button", name="Close").click()
                expect(dlg).to_be_hidden()
                return t
            t = imp(path)
            check(re.search(r"Added 1\b", t), "first import: %r" % t)
            items = self.outbox(p)
            check(len(items) == 1 and items[0]["state"] == "held", "after the import: %r" % [(i["state"]) for i in items])
            expect(p.locator("#outbox-list")).to_contain_text("imported")
            p.get_by_role("button", name="Send now").click()
            p.wait_for_timeout(1000)
            check(self.entries_of(sid) == [] and len(self.outbox(p)) == 1, "Send now sent an imported (held) entry")
            t = imp(path)
            check(re.search(r"Added 0\b", t) and re.search(r"Unchanged 1\b", t), "second import: %r" % t)
            doc["items"][0]["payload"]["values"]["fp volume"] = "4.30"
            path2 = os.path.join(dl, "outbox_edited.json")
            json.dump(doc, open(path2, "w", encoding="utf-8"))
            t = imp(path2)
            check(re.search(r"Refused 1\b", t) and "other content; it is not written over" in t, "edited import: %r" % t)
            items = self.outbox(p)
            check(len(items) == 1 and items[0]["payload"]["values"]["fp volume"] == "4.20",
                  "the edited file wrote over the item: %r" % [i["payload"]["values"] for i in items])
            p.get_by_role("button", name="Check and send imported (1)…").click()
            dlg = p.locator("#dialog")
            expect(dlg).to_contain_text("Subject %s" % sid)
            expect(dlg).to_contain_text("Volume: 4.20")
            dlg.get_by_role("button", name="Send 1").click()
            self.wait_toast(p, "1 of 1 sent")
            rows = self.entries_of(sid)
            check(len(rows) == 1 and rows[0][2].get("fp volume") == "4.20", "after Send: %r" % rows)
        finally:
            self.close(ctx)

    # ---------------------------------------------- one entry per form
    PRESS_JS = """(gap) => { const press = () => document.dispatchEvent(new KeyboardEvent("keydown",
      { key: "s", ctrlKey: true, bubbles: true, cancelable: true })); press(); setTimeout(press, gap); }"""

    def _settled(self, p, key):
        """What the page did after a double save: a second press that met the
        empty form asked first (declined here). The entries stored."""
        p.wait_for_timeout(2000)
        if p.locator("#dialog").evaluate("(d) => d.open"):
            expect(p.locator("#dialog h2")).to_have_text("Save an empty entry?")
            p.keyboard.press("Enter")        # the focus is on "Do not save"
            p.wait_for_timeout(500)
        return [r[2] for r in self.entries_of(self.subjects[key])]

    def c_double_save(self):
        """Save pressed twice (Ctrl+S, or the button) is one entry, with the
        values typed, whatever the gap and however slow the answers are."""
        ctx = self.context()
        wrong = []
        try:
            p = self.page(ctx, "double-save")
            self.sign_in(p, self.A)
            delay = {"ms": 0}

            def slow(route):
                time.sleep(delay["ms"] / 1000)
                route.continue_()
            p.route("**/api/context*", slow)
            self.open_subject(p, "S1")
            want = []
            for n, (gap, ms) in enumerate(((60, 0), (120, 0), (250, 0), (300, 400), (700, 800))):
                delay["ms"] = 0
                self.fill_in(p, "FP all types")
                p.fill("#f-0", "3.%d" % n)
                p.fill("#f-label", "keys %d" % n)
                want.append({"fp volume": "3.%d" % n})
                delay["ms"] = ms
                p.evaluate(self.PRESS_JS, gap)
                got = self._settled(p, "S1")
                if sorted(map(str, got)) != sorted(map(str, want)):
                    wrong.append("Ctrl+S twice, %d ms apart, context +%d ms: %r" % (gap, ms, got))
                    want = got
            delay["ms"] = 0
            self.open_subject(p, "S2")
            want = []
            for n, gap in enumerate((20, 100, 200, 300)):
                self.fill_in(p, "FP all types")
                p.fill("#f-0", "4.%d" % n)
                p.fill("#f-label", "clicks %d" % n)
                want.append({"fp volume": "4.%d" % n})
                box = p.locator(".entry-actions button.primary").bounding_box()
                x, y = box["x"] + 10, box["y"] + 10
                p.mouse.click(x, y)
                p.wait_for_timeout(gap)
                p.mouse.click(x, y)
                got = self._settled(p, "S2")
                if sorted(map(str, got)) != sorted(map(str, want)):
                    wrong.append("two clicks, %d ms apart: %r" % (gap, got))
                    want = got
            check(not wrong, "; ".join(wrong))
        finally:
            self.close(ctx)

    def c_empty_entry_asked(self):
        """Save on a form with nothing in it asks, and stores one only on a yes."""
        ctx = self.context()
        try:
            p = self.page(ctx, "empty")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "S3")
            self.fill_in(p, "FP all types")
            dlg = p.locator("#dialog")
            p.keyboard.press("Control+s")
            expect(dlg.locator("h2")).to_have_text("Save an empty entry?")
            dlg.get_by_role("button", name="Do not save").click()
            p.wait_for_timeout(500)
            check(self.entries_of(sid) == [] and self.outbox(p) == [], "an empty entry was stored unasked")
            p.keyboard.press("Control+s")
            dlg.get_by_role("button", name="Save it empty").click()
            self.wait_toast(p, "Saved.")
            check([r[2] for r in self.entries_of(sid)] == [{}], "the empty entry: %r" % self.entries_of(sid))
        finally:
            self.close(ctx)

    def c_refused_then_saved(self):
        """An entry the database refuses stays in the outbox beside the form;
        corrected on the form and saved again it takes its own place there,
        and is one entry under the id it had."""
        ctx = self.context()
        try:
            p = self.page(ctx, "refused")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "S4")
            self.fill_in(p, "FP all types")
            tag = "fp_gone_" + self.tag
            self.api.ok("POST", "api/tag/register", {"tag": tag})
            p.reload()                        # (the page reads the tags at most once a minute)
            self.fill_in(p, "FP all types")
            bodies = self.submits(p)
            p.fill("#f-0", "8")
            p.fill("#f-note", "typed once")
            p.fill("#f-tags", tag)
            p.locator(".tag-picker .results li").first.wait_for()
            p.keyboard.press("Enter")
            self.sql("UPDATE lab.tag SET retired_at = now() WHERE tag = %s", ("tag:" + tag,))
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Not saved")
            items = self.outbox(p)
            check(len(items) == 1 and items[0]["state"] == "attention", "after the refusal the outbox has %r" % items)
            check(p.input_value("#f-0") == "8" and p.input_value("#f-note") == "typed once", "the form lost what was typed")
            expect(p.locator(".entry-actions button.primary")).to_be_enabled()
            p.locator(".tag-picker .chip-x").first.click()
            p.fill("#f-0", "8.5")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Saved.")
            rows = self.entries_of(sid)
            check(len(rows) == 1 and rows[0][2] == {"fp volume": "8.5"} and rows[0][3] == "typed once", "stored: %r" % rows)
            check(len(bodies) == 2 and bodies[0]["event_id"] == bodies[1]["event_id"] == rows[0][0],
                  "the entry was sent under %r" % [b["event_id"] for b in bodies])
            expect(p.locator("#outbox-count")).to_have_text("0")
        finally:
            self.close(ctx)

    def _next_animal(self, p, key):
        """With a send held back: go on to the next animal and type there."""
        self.open_subject(p, key)
        self.fill_in(p, "FP all types")
        p.fill("#f-0", "77.7")
        p.fill("#f-note", "typed for the next animal")

    def _still_typed(self, p, key):
        expect(p.locator("#subject-card h2")).to_have_text(self.subjects[key])
        got = (p.input_value("#f-0"), p.input_value("#f-note"))
        check(got == ("77.7", "typed for the next animal"), "the next animal's form now holds %r" % (got,))

    def c_moved_on_saved(self):
        """The answer to a save arrives when the next animal's form is being
        filled in: that form is left alone, and saved as its own entry (also
        when it is saved before the first answer is here)."""
        ctx = self.context()
        try:
            p = self.page(ctx, "moved-on")
            self.sign_in(p, self.A)
            held, item = self._held_send(p, "S5")
            self._next_animal(p, "S6")
            held[0].continue_()
            self.wait_toast(p, "Saved")
            p.wait_for_timeout(1500)
            self._still_typed(p, "S6")
            self.wait_toast(p, "Saved: " + self.subjects["S5"])
            check([r[0] for r in self.entries_of(self.subjects["S5"])] == [item["id"]], "the first entry is not stored")
            # saved while the next one is still on its way
            p.unroute("**/api/entry/submit")
            held.clear()
            p.route("**/api/entry/submit", lambda r: r.continue_() if held else held.append(r))
            p.keyboard.press("Control+s")
            self.wait_until(lambda: len(held) == 1, "the second save did not send", page=p)
            self.open_subject(p, "S5")
            self.fill_in(p, "FP all types")
            p.fill("#f-0", "5.5")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "an earlier one is still being sent")
            held[0].continue_()
            expect(p.locator("#outbox-count")).to_have_text("0")
            rows = [(r[2], r[3]) for k in ("S5", "S6") for r in self.entries_of(self.subjects[k])]
            check(sorted(map(str, rows)) == sorted(map(str, [({"fp volume": "2"}, None), ({"fp volume": "5.5"}, None),
                                                             ({"fp volume": "77.7"}, "typed for the next animal")])),
                  "stored: %r" % rows)
        finally:
            self.close(ctx)

    def c_moved_on_refused(self):
        """... and when the answer is a refusal, the entry, by now nowhere on
        the screen, stays on the Unsent tab with the reason and what was typed."""
        ctx = self.context()
        try:
            p = self.page(ctx, "moved-on-refused")
            self.sign_in(p, self.A)
            held = []
            p.route("**/api/entry/submit", lambda r: held.append(r))
            sid = self.open_subject(p, "S7")
            self.fill_in(p, "FP all types")
            p.fill("#f-0", "42.42")
            p.fill("#f-note", "the only copy")
            p.keyboard.press("Control+s")
            self.wait_until(lambda: len(held) == 1, "the save did not send", page=p)
            # meanwhile the subject's form moves to another version of the template
            d = json.loads(json.dumps(DEF_ALL))
            d["sections"][0]["fields"][0]["help"] = "another version"
            v = self.publish("fp all", d)
            self.move("S7", "fp all", v)
            self._next_animal(p, "S6")
            held[0].continue_()
            self.wait_toast(p, "Not saved")
            p.wait_for_timeout(500)
            self._still_typed(p, "S6")
            items = self.outbox(p)
            check(len(items) == 1 and items[0]["state"] == "attention" and items[0]["payload"]["note"] == "the only copy"
                  and items[0]["payload"]["values"] == {"fp volume": "42.42"}, "the outbox has %r" % items)
            self.wait_toast(p, "Not saved: " + sid)
            check(self.entries_of(sid) == [], "the refused entry is stored")
            p.keyboard.press("Alt+3")
            for text in (sid, "now uses version", "42.42", "the only copy"):
                expect(p.locator("#outbox-list tbody tr")).to_contain_text(text)
        finally:
            self.close(ctx)

    def c_correction_conflict(self):
        """A correction names the note and tags it was made from: when someone
        changed them since, nothing is written and its author decides."""
        sf = self.sf[("S8", "fp all")]
        sid = self.subjects["S8"]
        eid = self.api.entry(sf, "2026-11-07T14:00:00Z", {"fp volume": "2"}, note="note v1", label="S8", tags=[])
        bob = Api(self.B, self.PW)
        bob.sign_in()

        def newest():
            return bob.ok("GET", "api/entries?subject_form=" + sf)["entries"][0]
        ctx = self.context()
        try:
            p = self.page(ctx, "correction-conflict")
            self.sign_in(p, self.A)
            self.open_subject(p, "S8")
            self.fill_in(p, "FP all types")
            dlg = p.locator("#dialog")

            def correct(value):
                p.locator("#history-panel tbody tr").first.get_by_role("button", name="Correct").click()
                expect(p.locator("#entry-panel h2")).to_contain_text("Correct the entry of S8")
                expect(p.locator("#f-tags")).to_be_visible()
                p.fill("#f-0", value)
            correct("2.5")
            bob.ok("POST", "api/entry/note", {"event_id": eid, "note": "implant loose, stop training",
                                              "expect_value_id": newest()["note_value_id"]})
            p.keyboard.press("Control+s")
            p.wait_for_timeout(1000)
            row = self.entries_of(sid)[0]
            check(row[0] == eid and row[3] == "implant loose, stop training",
                  "the correction put the old note back: %r" % (row,))
            expect(dlg.locator("#corr-note-now")).to_contain_text("implant loose, stop training")
            expect(dlg.locator("#corr-note-now")).to_contain_text("FP Beta")
            expect(dlg.locator("#corr-note-mine")).to_contain_text("note v1")
            check(dlg.locator("#corr-tags-now").count() == 0, "the tags, unchanged, are asked about")
            dlg.get_by_role("button", name="Decide later").click()
            items = self.outbox(p)
            check(len(items) == 1 and items[0]["state"] == "attention" and items[0]["conflict"], "the outbox has %r" % items)
            check(p.input_value("#f-0") == "2.5", "the form lost the correction")
            p.keyboard.press("Alt+3")
            p.locator("#outbox-list").get_by_role("button", name="See what changed and decide").click()
            dlg.get_by_role("button", name="keeping the note as now").click()
            self.wait_toast(p, "Correction saved")
            expect(p.locator("#outbox-count")).to_have_text("0")
            row = self.entries_of(sid)[0]
            check(row[6] == eid and row[2] == {"fp volume": "2.5"} and row[3] == "implant loose, stop training",
                  "the decided correction is %r" % (row,))
            # the tags, and the author's own choice
            p.keyboard.press("Alt+1")
            expect(p.locator("#entry-panel h2")).to_contain_text("FP all types")
            expect(p.locator("#history-panel tbody tr").first).to_contain_text("2.5")
            correct("2.6")
            bob.ok("POST", "api/entry/tags", {"event_id": newest()["event_id"], "tags": [self.k_tag],
                                              "expect_tags": newest()["tags"]})
            p.keyboard.press("Control+s")
            expect(dlg.locator("#corr-tags-now")).to_contain_text(self.k_tag)
            check("tag:" + self.k_tag in self.entries_of(sid)[0][4], "the tag was taken off unasked")
            dlg.get_by_role("button", name="Save with my tags").click()
            self.wait_until(lambda: self.entries_of(sid)[0][2] == {"fp volume": "2.6"}, "the correction was not stored", page=p)
            check(self.entries_of(sid)[0][4] == ["tag:fp_formtag"], "the author's tags: %r" % self.entries_of(sid)[0][4])
        finally:
            self.close(ctx)

    def c_tags_conflict(self):
        """A change of an entry's tags names the tags the page showed: when
        someone changed them since, nothing is written, the dialog shows them
        as they are now, and the person decides (also a second time)."""
        sf, sid = self.sf[("T1", "fp all")], self.subjects["T1"]
        eid = self.api.entry(sf, "2026-11-09T14:00:00Z", {"fp volume": "2"}, label="T1", tags=[])
        mine, theirs = "fp_mine_" + self.tag, "fp_theirs_" + self.tag
        for t in (mine, theirs):
            self.api.ok("POST", "api/tag/register", {"tag": t})
        bob = Api(self.B, self.PW)
        bob.sign_in()
        form_tag = "tag:fp_formtag"

        def tags():
            return self.entries_of(sid)[0][4]

        def bob_sets(*chosen):
            bob.ok("POST", "api/entry/tags", {"event_id": eid, "tags": list(chosen), "expect_tags": tags()})

        def log():
            return self.sql("SELECT count(*) FROM lab.tag_assignment WHERE event_id = %s", (eid,))[0][0]
        ctx = self.context()
        try:
            p = self.page(ctx, "tags-conflict")
            self.sign_in(p, self.A)
            self.open_subject(p, "T1")
            self.fill_in(p, "FP all types")
            dlg = p.locator("#dialog")
            sent = []
            p.on("request", lambda r: sent.append(json.loads(r.post_data)) if r.url.endswith("/api/entry/tags") else None)

            def choose():
                p.locator("#history-panel tbody tr").first.get_by_role("button", name="Tags", exact=True).click()
                p.fill("#dlg-tags", mine)
                dlg.locator(".tag-picker .results li").first.wait_for()
                p.keyboard.press("Enter")
                expect(dlg.locator(".tag-picker")).to_contain_text(mine)
            choose()
            bob_sets(theirs)
            n = log()
            dlg.get_by_role("button", name="Save", exact=True).click()
            expect(dlg.locator("#tags-now")).to_contain_text(theirs)
            check(tags() == [form_tag, "tag:" + theirs] and log() == n, "someone's tag was taken off unasked: %r" % tags())
            check(sent[-1].get("expect_tags") == [form_tag], "the change does not name the tags shown: %r" % sent[-1])
            expect(dlg.locator(".tag-picker")).to_contain_text(mine)          # what was chosen is still there
            # Esc, or the button that has the focus, keeps theirs
            p.wait_for_function("() => document.activeElement.textContent === 'Keep the tags as they are now'")
            p.keyboard.press("Escape")
            self.wait_toast(p, "The tags stay as they are now")
            check(log() == n, "keeping the tags wrote something")
            expect(p.locator("#history-panel tbody tr").first).to_contain_text(theirs)
            # replaced, after a second change that is asked about again
            choose()
            bob_sets()
            dlg.get_by_role("button", name="Save", exact=True).click()
            expect(dlg.locator("#tags-now .note-text")).to_have_text("fp_formtag")
            bob_sets(theirs, self.k_tag)
            dlg.get_by_role("button", name="Replace them with mine").click()
            expect(dlg.locator("#tags-now")).to_contain_text(self.k_tag)
            check(tags() == sorted([form_tag, "tag:" + theirs, "tag:" + self.k_tag]), "a third change was written over: %r" % tags())
            dlg.get_by_role("button", name="Replace them with mine").click()
            self.wait_toast(p, "Tags saved.")
            check(tags() == [form_tag, "tag:" + mine, "tag:" + theirs], "replaced with mine: %r" % tags())
        finally:
            self.close(ctx)

    def c_withdrawn_meanwhile(self):
        """A correction of an entry withdrawn meanwhile is refused: the entry
        does not come back, and what was typed stays for its author, with the
        reason, whether it was queued or is still on the form."""
        sf, sid = self.sf[("T2", "fp all")], self.subjects["T2"]
        e1, e2 = (self.api.entry(sf, "2026-11-%02dT14:00:00Z" % d, {"fp volume": "1"}, label=lab)
                  for d, lab in ((9, "W1"), (10, "W2")))
        ctx = self.context()
        try:
            p = self.page(ctx, "withdrawn-meanwhile")
            self.sign_in(p, self.A)
            self.open_subject(p, "T2")
            self.fill_in(p, "FP all types")

            def correct(label, value):
                p.locator("#history-panel tbody tr").filter(has_text=label).get_by_role("button", name="Correct").click()
                expect(p.locator("#entry-panel h2")).to_contain_text("Correct the entry of " + label)
                expect(p.locator("#f-tags")).to_be_visible()
                p.fill("#f-0", value)
            # queued while the server cannot be reached; the entry is withdrawn, its note changed before that
            p.route("**/api/entry/submit", lambda r: r.abort("connectionrefused"))
            correct("W1", "11.5")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "will be sent automatically")
            self.sql("SELECT lab.fn_set_entry_note(%s, 'wrong animal')", (e1,))
            self.sql("SELECT lab.fn_retract('event', %s, 'wrong animal')", (e1,))
            p.unroute("**/api/entry/submit")
            p.keyboard.press("Alt+3")
            with p.expect_response(lambda r: r.url.endswith("/api/entry/submit")) as ri:
                p.get_by_role("button", name="Send now").click()
            check(ri.value.status == 409 and ri.value.json().get("code") == "CLB10",
                  "a correction of a withdrawn entry was answered %s %r" % (ri.value.status, ri.value.json()))
            row = p.locator("#outbox-list tbody tr")
            for text in ("refused", "has been withdrawn", "11.5"):
                expect(row).to_contain_text(text)
            check(row.get_by_role("button", name="decide").count() == 0, "a choice is offered that cannot be taken")
            check([r[0] for r in self.entries_of(sid)] == [e2], "the withdrawn entry is back: %r" % self.entries_of(sid))
            # still on the form, which was opened before the withdrawal
            p.keyboard.press("Alt+1")
            correct("W2", "22.5")
            self.sql("SELECT lab.fn_retract('event', %s, 'wrong animal')", (e2,))
            p.keyboard.press("Control+s")
            self.wait_toast(p, "so it cannot be corrected")
            expect(p.locator(".entry-actions")).to_contain_text("the entry it corrects is no longer in use")
            check(p.input_value("#f-0") == "22.5", "the form lost what was typed")
            expect(p.locator("#history-panel")).to_contain_text("None yet.")      # it is offered no more
            check(self.entries_of(sid) == [], "the withdrawn entry is back: %r" % self.entries_of(sid))
            items = self.outbox(p)
            check(sorted((i["state"], i["payload"]["values"]["fp volume"]) for i in items)
                  == [("attention", "11.5"), ("attention", "22.5")], "the outbox has %r" % items)
        finally:
            self.close(ctx)

    # What is typed on a form and saved nowhere is never dropped unasked.
    def _asked(self, p, answer, stay="Stay on the form"):
        """The question is there; answer it from the keyboard."""
        dlg = p.locator("#dialog")
        expect(dlg.locator("h2")).to_have_text("Discard what you typed?")
        p.wait_for_function("(t) => document.activeElement.textContent === t", arg=stay)
        if answer == "stay":
            p.keyboard.press("Escape")
        else:
            p.keyboard.press("Tab")
            p.keyboard.press("Enter")
        expect(dlg).to_be_hidden()

    def _find(self, p, key):
        """Choose a subject in the search with the keyboard."""
        sid = self.subjects[key]
        p.keyboard.press("Control+k")
        p.fill("#subject-search", sid)
        p.locator("#subject-results li.active").filter(has=p.get_by_text(sid, exact=True)).wait_for()
        p.keyboard.press("Enter")
        return sid

    def c_leave_form(self):
        """Every way of leaving a form with something typed in it asks, once;
        staying keeps all of it, and a form with nothing unsaved is left
        without a question."""
        self.api.entry(self.sf[("T3", "fp all")], "2026-11-09T14:00:00Z", {"fp volume": "1", "fp ok": "yes"}, label="L1")
        ctx = self.context()
        try:
            p = self.page(ctx, "leave-form")
            self.sign_in(p, self.A)
            dlg = p.locator("#dialog")
            sid = self.open_subject(p, "T3")
            self.fill_in(p, "FP all types")
            bodies = self.submits(p)
            row = p.locator("#history-panel tbody tr").first
            card = p.locator("#subject-card .sf")

            def typed(value="6.25"):
                p.fill("#f-0", value)
                p.fill("#f-note", "not saved yet")

            def kept(what, value="6.25"):
                expect(p.locator("#subject-card h2")).to_have_text(sid)
                got = (p.input_value("#f-0"), p.input_value("#f-note"))
                check(got == (value, "not saved yet"), "%s: the form now holds %r" % (what, got))
            ways = [
                ("another subject", lambda: self._find(p, "T4")),
                ("the same subject again", lambda: self._find(p, "T3")),
                ("another subject form", lambda: card.filter(has_text="FP second").get_by_role("button", name="Fill in").click()),
                ("the same form again", lambda: card.filter(has_text="FP all types").get_by_role("button", name="Fill in").click()),
                ("Retire", lambda: card.filter(has_text="FP all types").get_by_role("button", name="Retire").click()),
                ("Correct", lambda: row.get_by_role("button", name="Correct").click()),
                ("Clear", lambda: p.locator(".entry-actions").get_by_role("button", name="Clear").click()),
                ("Sign out", lambda: p.click("#btn-logout")),
            ]
            typed()
            for what, go in ways:
                go()
                try:
                    self._asked(p, "stay")
                except AssertionError as e:
                    raise AssertionError("%s did not ask: %s" % (what, e))
                kept(what)
            check(p.input_value("#subject-search") == sid, "the search names another subject than the form")
            check(self.sql("SELECT retired_at FROM lab.subject_form WHERE subject_form_id = %s",
                           (self.sf[("T3", "fp all")],))[0][0] is None, "the form was retired")
            # the tabs take nothing away, and ask nothing
            for key in ("Alt+2", "Alt+3", "Alt+4", "Alt+1"):
                p.keyboard.press(key)
                check(not dlg.evaluate("(d) => d.open"), "%s asked" % key)
            kept("the tabs")
            # and the form that was kept is saved, as the one entry it is; then it is left unasked
            p.fill("#f-label", "L2")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Saved.")
            check(len(bodies) == 1 and bodies[0]["values"]["fp volume"] == "6.25", "sent: %r" % bodies)
            expect(p.locator("#f-0")).to_have_value("")
            self._find(p, "T4")
            expect(p.locator("#subject-card h2")).to_have_text(self.subjects["T4"])
            check(not dlg.evaluate("(d) => d.open"), "a saved form asked")
            self.fill_in(p, "FP all types")       # (drawing the form moves the focus to it)
            self._find(p, "T3")
            expect(p.locator("#subject-card h2")).to_have_text(sid)
            self.fill_in(p, "FP all types")
            # discarding goes on: a correction, whose chosen answer is only taken off
            row = p.locator("#history-panel tbody tr").filter(has_text="L1")
            typed()
            row.get_by_role("button", name="Correct").click()
            self._asked(p, "discard")
            expect(p.locator("#entry-panel h2")).to_contain_text("Correct the entry of L1")
            p.locator("#f-5 input[value=yes]").click()
            check(p.locator("#f-5 input:checked").count() == 0, "a second click did not clear the choice")
            cancel = p.get_by_role("button", name="Cancel correction")
            cancel.click()
            self._asked(p, "stay")
            check(p.locator("#f-5 input:checked").count() == 0, "the correction was drawn again")
            # withdrawing the entry it corrects
            row.get_by_role("button", name="Withdraw").click()
            dlg.locator("input").fill("twice")
            p.keyboard.press("Enter")
            self._asked(p, "stay")
            check(self.sql("SELECT count(*) FROM lab.retraction r JOIN lab.event e USING (event_id) "
                           "WHERE e.subject_id = %s", (sid,))[0][0] == 0, "the entry was withdrawn all the same")
            cancel.click()
            self._asked(p, "discard")
            expect(p.locator("#entry-panel h2")).to_have_text("FP all types")
            typed()
            self._find(p, "T4")
            self._asked(p, "discard")
            expect(p.locator("#subject-card h2")).to_have_text(self.subjects["T4"])
            self.fill_in(p, "FP all types")
            check(p.input_value("#f-0") == "" and len(bodies) == 1, "what was discarded was sent or kept")
            p.click("#btn-logout")                                   # nothing typed: at once
            p.locator("#login-form").wait_for(state="visible")
        finally:
            self.close(ctx)

    def c_leave_form_slow(self):
        """What is typed after another subject or form was chosen, while the
        server has not answered yet, is asked about when the answer is here."""
        ctx = self.context()
        try:
            p = self.page(ctx, "leave-form-slow")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "T3")
            self.fill_in(p, "FP all types")
            held = []
            for path, go in (("**/api/subject?*", lambda: self._find(p, "T4")),
                             ("**/api/context?*", lambda: p.locator("#subject-card .sf").filter(has_text="FP second")
                              .get_by_role("button", name="Fill in").click())):
                p.route(path, lambda r: held.append(r))
                go()
                self.wait_until(lambda: held, "nothing was asked for", page=p)
                p.fill("#f-0", "7.5")
                held.pop(0).continue_()
                p.unroute(path)
                self._asked(p, "stay")
                expect(p.locator("#subject-card h2")).to_have_text(sid)
                expect(p.locator("#entry-panel h2")).to_have_text("FP all types")
                expect(p.locator("#subject-card .sf.selected")).to_contain_text("FP all types")
                check(p.input_value("#f-0") == "7.5", "the form lost what was typed")
                p.get_by_role("button", name="Clear").click()
                self._asked(p, "discard")
                expect(p.locator("#f-0")).to_have_value("")
        finally:
            self.close(ctx)

    def c_leave_form_other_login(self):
        """A form left on the page when its sign-in ended is not dropped by a
        sign-in as another login without a question; closing the page with
        something typed warns, with nothing typed it does not."""
        ctx = self.context()
        try:
            p = self.page(ctx, "leave-form-login")
            warned = []
            p.on("dialog", lambda d: warned.append(d.type))         # (accepted by page())
            self.sign_in(p, self.A)
            self.open_subject(p, "T5")
            self.fill_in(p, "FP all types")
            p.click("#f-0")
            p.reload()
            self.fill_in(p, "FP all types")
            check(warned == [], "closing an untouched form warned")
            p.fill("#f-0", "9.75")
            ctx.clear_cookies()      # the browser's sign-in is gone; the page hears of it at its next request
            p.keyboard.press("Control+k")
            p.fill("#subject-search", "FP")
            p.locator("#login-form").wait_for(state="visible")
            for login in (self.B, self.A):
                p.fill("#login-name", login)
                p.fill("#login-pass", self.PW)
                p.click("#login-form button[type=submit]")
                if login == self.B:
                    self._asked(p, "stay")
                    expect(p.locator("#login-error")).to_contain_text("is still here")
                    check(p.evaluate(GET_JS, "api/session")["data"].get("signed_in") is False, "signed in all the same")
            p.locator("#tabs").wait_for(state="visible")
            check(p.input_value("#f-0") == "9.75", "the form lost what was typed")
            p.reload()
            check(warned == ["beforeunload"], "closing a form with something typed: %r" % warned)
        finally:
            self.close(ctx)

    # ---------------------------------------------------------- approved numbers
    def c_approved_numbers(self):
        """The approved numbers of a protocol, species by species: choosing
        another species shows that one's number and note (blank when it has
        none), and what was typed for the first is neither stored for the
        other nor lost unsaid. The same while the master log has the colony."""
        other = "fp_sp_" + self.tag
        self.sql("INSERT INTO lab.species (code, common_name) VALUES (%s, %s)", (other, "FP species"))
        ctx = self.context()
        try:
            p = self.page(ctx, "approved-numbers")
            self.sign_in(p, self.A)
            for state in ("database", "master_log"):
                code = "R-NUM-%s-%s" % (state[0], self.tag)
                self.sql("UPDATE lab.colony_entry SET entered_in = %s", (state,))
                self.sql("INSERT INTO lab.protocol (code) VALUES (%s)", (code,))
                self.sql("INSERT INTO lab.protocol_species_limit (protocol_code, species_code, approved_n, note) "
                         "VALUES (%s, 'meriones_unguiculatus', 12, 'letter of May')", (code,))

                def stored():
                    return dict((r[0], r[1:]) for r in self.sql(
                        "SELECT species_code, approved_n, note FROM lab.protocol_species_limit "
                        "WHERE protocol_code = %s", (code,)))
                p.keyboard.press("Alt+4")
                p.locator("#colony-body").get_by_role("button", name="Reload").click()
                row = p.locator("#colony-body tr").filter(has=p.get_by_text(code, exact=True))
                row.get_by_role("button", name="Approved numbers…").click()
                dlg = p.locator("#dialog")
                species, n, note = dlg.locator("select"), dlg.get_by_label("Approved number"), dlg.get_by_label("Note")
                expect(n).to_have_value("12")
                species.select_option(other)
                check((n.input_value(), note.input_value()) == ("", ""),
                      "the other species shows %r" % ((n.input_value(), note.input_value()),))
                species.select_option("meriones_unguiculatus")
                check((n.input_value(), note.input_value()) == ("12", "letter of May"), "the first species lost its own")
                # typed for the first, then the other one is chosen, typed and saved
                n.fill("15")
                species.select_option(other)
                check((n.input_value(), note.input_value()) == ("", ""), "what was typed went over to the other species")
                expect(dlg.locator("#limit-unsaved")).to_contain_text("Typed and not saved yet: ")
                n.fill("3")
                note.fill("pilot")
                dlg.get_by_role("button", name="Save").click()
                expect(dlg.locator("#limit-unsaved")).to_contain_text("is not saved yet: Save writes it")
                check(stored() == {"meriones_unguiculatus": (12, "letter of May"), other: (3, "pilot")},
                      "after the first Save: %r" % stored())
                check((species.input_value(), n.input_value(), note.input_value())
                      == ("meriones_unguiculatus", "15", "letter of May"), "what is not saved is not shown")
                note.press("Control+s")
                expect(dlg).to_be_hidden()
                check(stored() == {"meriones_unguiculatus": (15, "letter of May"), other: (3, "pilot")},
                      "after the second Save: %r" % stored())
        finally:
            self.sql("UPDATE lab.colony_entry SET entered_in = 'database'")
            self.close(ctx)

    # ---------------------------------------------------------- the outbox when the server fails
    def c_outbox_steps_aside(self):
        """An entry the server answers with an error of its own (here: the
        database fails on it) steps aside: it stays, marked, the entries after
        it are sent, a correction of it waits behind it, and it is tried again
        by Send now and by itself later."""
        self.sql("CREATE FUNCTION public.fp_boom() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
                 "IF starts_with(NEW.session_label, 'boom') THEN RAISE EXCEPTION 'made to fail' USING ERRCODE = 'XX000'; END IF; "
                 "RETURN NEW; END $$")
        self.sql("CREATE TRIGGER zz_fp_boom BEFORE INSERT ON lab.observation_event FOR EACH ROW EXECUTE FUNCTION public.fp_boom()")
        ctx = self.context(clock=True)
        try:
            p = self.page(ctx, "aside")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "U1")
            self.fill_in(p, "FP all types")
            bodies = self.submits(p)
            for label in ("boom", "after 1", "after 2"):
                p.fill("#f-0", "4")
                p.fill("#f-label", label)
                p.keyboard.press("Control+s")
                self.wait_until(lambda: any(b["session_label"] == label for b in bodies), "%s was not sent" % label, page=p)
                expect(p.locator("#f-label")).not_to_have_value(label)
            self.wait_until(lambda: sorted(r[7] for r in self.entries_of(sid)) == ["after 1", "after 2"],
                            "the entries after it were not stored", page=p)
            self.wait_toast(p, "Not saved yet: The database refused the request")
            left = self.outbox(p)
            check(len(left) == 1 and left[0]["state"] == "waiting" and set(left[0].get("aside") or {}) == {"at", "error"},
                  "the outbox holds %r" % left)
            boom = left[0]
            check([b["session_label"] for b in bodies].count("boom") == 1, "it was tried at every save")
            # a correction of it, as made on an entry whose answer was lost
            fix = dict(boom, id=str(uuid.uuid4()), seq=boom["seq"] + 1, attempts=0, last_error=None)
            del fix["aside"]
            fix["payload"] = dict(boom["payload"], event_id=fix["id"], supersedes=boom["id"], session_label="fixed",
                                  values={"fp volume": "5"}, expect_note_value_id=None)
            for k in ("form_version", "tags"):
                fix["payload"].pop(k, None)
            fix["summary"] = dict(boom["summary"], session_label="fixed")
            p.evaluate(OUTBOX_WRITE_JS, ["put", fix])
            n = len(bodies)
            p.keyboard.press("Alt+3")
            rows = p.locator("#outbox-list tbody tr")
            expect(rows).to_have_count(2)
            p.get_by_role("button", name="Send now").click()
            self.wait_toast(p, "The server could not store one item")
            check([b["session_label"] for b in bodies[n:]] == ["boom"], "Send now sent %r" % [b["session_label"] for b in bodies[n:]])
            expect(rows.nth(0)).to_contain_text("set aside")
            expect(rows.nth(0)).to_contain_text("The database refused the request")
            expect(rows.nth(0)).to_contain_text("fp volume: 4")
            expect(rows.nth(1)).to_contain_text("an earlier item about the same entry, which was set aside")
            # what is set aside can be downloaded and imported again
            with p.expect_download() as dl:
                p.click("#btn-download-json")
            p.set_input_files("#import-file", dl.value.path())
            expect(p.locator("#dialog .import-counts")).to_contain_text("2, in this browser already")
            p.keyboard.press("Escape")
            # the cause is mended: tried again by itself, in the order they were made
            self.sql("DROP TRIGGER zz_fp_boom ON lab.observation_event")
            p.clock.fast_forward("04:30")
            expect(p.locator("#outbox-count")).to_have_text("0")
            check([b["session_label"] for b in bodies[n + 1:]] == ["boom", "fixed"],
                  "then it sent %r" % [b["session_label"] for b in bodies[n + 1:]])
            got = sorted((r[7], r[2]["fp volume"]) for r in self.entries_of(sid))
            check(got == [("after 1", "4"), ("after 2", "4"), ("fixed", "5")], "stored: %r" % got)
        finally:
            self.sql("DROP FUNCTION public.fp_boom() CASCADE")
            self.close(ctx)

    def c_outbox_stops_when_busy(self):
        """A server that says it is busy (its 503 to try again), or a
        gateway's 502, stops the queue as before: nothing steps aside, and the
        entries go in the order they were made."""
        ctx = self.context()
        try:
            p = self.page(ctx, "busy")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "U2")
            self.fill_in(p, "FP all types")
            bodies = self.submits(p)
            answer = {"status": 503}
            p.route("**/api/entry/submit", lambda r: r.fulfill(status=answer["status"], content_type="application/json",
                                                               body=json.dumps({"error": "busy", "code": "57014"})))
            for i, label in enumerate(("first", "second")):
                answer["status"] = (503, 502)[i]
                p.fill("#f-0", "4")
                p.fill("#f-label", label)
                p.keyboard.press("Control+s")
                self.wait_until(lambda: len(bodies) == i + 1, "nothing was sent", page=p)
                expect(p.locator("#f-label")).not_to_have_value(label)
            check([b["session_label"] for b in bodies] == ["first", "first"], "sent: %r" % [b["session_label"] for b in bodies])
            check([(i["state"], "aside" in i) for i in self.outbox(p)] == [("waiting", False)] * 2, "outbox: %r" % self.outbox(p))
            p.unroute("**/api/entry/submit")
            p.keyboard.press("Alt+3")
            p.get_by_role("button", name="Send now").click()
            expect(p.locator("#outbox-count")).to_have_text("0")
            check([b["session_label"] for b in bodies[2:]] == ["first", "second"] and len(self.entries_of(sid)) == 2,
                  "after it: %r" % bodies[2:])
        finally:
            self.close(ctx)

    # ---------------------------------------------------------- signed out: nothing is left to read
    SEEN_JS = """(words) => {
      const all = document.documentElement.outerHTML + [...document.querySelectorAll("input, textarea, select")].map((x) => x.value).join("\\n");
      return words.filter((w) => all.includes(w)).concat([...document.querySelectorAll(".view")].filter((v) => v.id !== "view-login" && v.getClientRects().length).map((v) => v.id));
    }"""

    def c_signed_out_shows_nothing(self):
        """After a sign-out, or once the sign-in has ended, no view is shown
        and nothing read is in the document; what was typed is there again
        for the same login (a form, a template, an open dialog), and for
        nobody else."""
        S = self.subjects
        code = "R-OUT-" + self.tag
        self.sql("INSERT INTO lab.protocol (code, title) VALUES (%s, 'signed out check')", (code,))
        self.api.entry(self.sf[("U3", "fp all")], "2026-11-09T14:00:00Z", {"fp volume": "31.25"}, note="read by A only")
        words = [S["U3"], self.project, code, "read by A only", "31.25", "fp all " + self.tag, "typed in"]
        ctx = self.context()
        try:
            p = self.page(ctx, "signed-out")
            self.sign_in(p, self.A)
            dlg = p.locator("#dialog")

            def look_around():
                self.open_subject(p, "U3")
                self.fill_in(p, "FP all types")
                p.keyboard.press("Alt+2")
                expect(p.locator("#template-list")).to_contain_text("fp all " + self.tag)
                p.keyboard.press("Alt+4")
                expect(p.locator("#colony-body")).to_contain_text(code)
                check(set(p.evaluate(self.SEEN_JS, words)) == set(words[:-1]) | {"view-colony"},
                      "the check sees only %r" % p.evaluate(self.SEEN_JS, words))

            def nothing(what):
                p.locator("#login-form").wait_for(state="visible")
                check(p.evaluate(self.SEEN_JS, words) == [], "%s: the page still holds %r" % (what, p.evaluate(self.SEEN_JS, words)))
            look_around()
            p.click("#btn-logout")
            nothing("after a sign-out")
            self.sign_in(p, self.A, goto=False)
            check(set(p.evaluate(self.SEEN_JS, words)) <= {code, "view-colony"}, "a new sign-in starts with %r" % p.evaluate(self.SEEN_JS, words))
            look_around()
            p.keyboard.press("Alt+2")
            p.get_by_role("button", name="New template").click()
            p.locator("#builder").get_by_placeholder("Daily check", exact=True).fill("typed in the builder")
            p.keyboard.press("Alt+1")
            p.fill("#f-note", "typed in the form")
            p.keyboard.press("Alt+4")
            p.locator("#colony-body").get_by_role("button", name="Add pair…").click()
            dlg.locator("input").nth(0).fill("typed in a dialog")
            ctx.clear_cookies()             # the sign-in is gone; the page hears of it at its next request
            dlg.get_by_role("button", name="Save").click()
            nothing("after the sign-in ended")
            check(not dlg.is_visible(), "a dialog is left over the sign-in")
            self.sign_in(p, self.A, goto=False)
            expect(dlg.locator("input").nth(0)).to_have_value("typed in a dialog")
            expect(dlg).to_be_visible()
            check(self.sql("SELECT count(*) FROM lab.breeder_pair WHERE pair_code = 'typed in a dialog'") == [(0,)], "the pair was written")
            dlg.get_by_role("button", name="Cancel").click()
            expect(p.locator("#colony-body")).to_contain_text(code)
            p.keyboard.press("Alt+1")
            check(p.input_value("#f-note") == "typed in the form", "the form lost what was typed")
            p.keyboard.press("Alt+2")
            expect(p.locator("#builder").get_by_placeholder("Daily check", exact=True)).to_have_value("typed in the builder")
            # another login: asked once for both, then from an empty page
            ctx.clear_cookies()
            p.keyboard.press("Alt+4")
            nothing("after the sign-in ended again")
            p.fill("#login-name", self.B)
            p.fill("#login-pass", self.PW)
            p.click("#login-form button[type=submit]")
            expect(dlg).to_contain_text("The template typed in the builder has changes that are not published.")
            self._asked(p, "discard", "Stay")
            expect(p.locator("#who")).to_contain_text(self.B)
            seen = p.evaluate(self.SEEN_JS, words)
            check(set(seen) <= {code, "view-colony"}, "the other login's page holds %r" % seen)
            p.keyboard.press("Alt+2")
            expect(p.locator("#template-list")).to_be_visible()
        finally:
            self.close(ctx)

    def c_login_disabled(self):
        """A member's login is disabled (ALTER ROLE ... NOLOGIN) while the page
        is open: the next save is not recorded, the page signs out and says
        why, and the entry is kept for its author."""
        ctx = self.context()
        try:
            p = self.page(ctx, "disabled")
            self.sign_in(p, self.B)
            sid = self.open_subject(p, "U5")
            self.fill_in(p, "FP all types")
            p.fill("#f-0", "8")
            p.fill("#f-label", "offboarded")
            self.sql("ALTER ROLE %s NOLOGIN" % self.B)
            p.keyboard.press("Control+s")
            p.locator("#login-form").wait_for(state="visible")
            expect(p.locator("#login-error")).to_contain_text("may no longer sign in here")
            check(self.entries_of(sid) == [], "the entry of a disabled login was recorded")
            items = self.outbox(p)
            check(len(items) == 1 and items[0]["state"] == "waiting" and items[0]["login"] == self.B, "outbox: %r" % items)
            self.sql("ALTER ROLE %s LOGIN" % self.B)
            self.sign_in(p, self.B, goto=False)
            expect(p.locator("#outbox-count")).to_have_text("0")
            check(len(self.entries_of(sid)) == 1, "the kept entry was not sent")
        finally:
            self.sql("ALTER ROLE %s LOGIN" % self.B)
            self.close(ctx)

    # ---------------------------------------------------------- the session time's range
    def c_session_time_range(self):
        """The session time takes 1990 up to, not including, 2200, by its
        instant: refused beside its box before anything is sent, in a new
        entry and in a correction, as the database would."""
        ctx = self.context()
        try:
            p = self.page(ctx, "session-range")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "U4")
            self.fill_in(p, "FP all types")
            bodies = self.submits(p)
            save = self.saver(p, sid, bodies)
            msg = p.locator("#f-occurred-range")
            sent = 0

            def refused(value):
                p.fill("#f-occurred", value)
                p.locator("#f-occurred").press("Shift+Tab")
                expect(msg).to_contain_text("The session time must lie from 1990-01-01 up to, not including, 2200-01-01, in UTC")
                p.keyboard.press("Control+s")
                expect(p.locator(".entry-actions")).to_contain_text("Fix the marked fields.")
                expect(p.locator("#f-occurred")).to_have_class(re.compile("invalid"))
                check(p.input_value("#f-occurred") == value and len(bodies) == sent and self.outbox(p) == [], "%s was sent or rewritten" % value)
            # New York is UTC-05:00 in winter
            for value, instant in (("0026-03-01T09:30", None), ("1989-12-31T18:59", None), ("1989-12-31T19:00", "1990-01-01T00:00:00.000Z"),
                                   ("2199-12-31T18:59", "2199-12-31T23:59:00.000Z"), ("2199-12-31T19:00", None), ("9999-12-31T09:30", None)):
                if instant is None:
                    refused(value)
                    continue
                check(self.sql("SELECT lab.fn_time_in_range(%s::timestamptz)", (instant,)) == [(True,)], "the database refuses " + instant)
                p.fill("#f-occurred", value)
                p.locator("#f-occurred").press("Shift+Tab")
                expect(msg).to_have_text("")
                sent += 1
                got = save("at " + value, sent)["occurred_at"]
                check(got == instant, "%s was sent as %s" % (value, got))
            p.locator(".entry-actions").get_by_role("button", name="Clear").click()
            self._asked(p, "discard")
            p.locator("#history-panel tbody tr").filter(has_text="at 1989").get_by_role("button", name="Correct").click()
            expect(p.locator("#entry-panel h2")).to_contain_text("Correct the entry")
            refused("1989-12-31T18:59")
        finally:
            self.close(ctx)

    # ---------------------------------------------------------- leaving the template builder
    def c_leave_builder(self):
        """Every way of leaving a template with unpublished changes asks,
        once; Esc stays, a change of tab asks nothing, and nothing is asked
        when nothing was changed."""
        ctx = self.context()
        try:
            p = self.page(ctx, "leave-builder")
            warned = []
            p.on("dialog", lambda d: warned.append(d.type))         # (accepted by page())
            self.sign_in(p, self.A)
            dlg, b, stay = p.locator("#dialog"), p.locator("#builder"), "Stay on the template"
            p.keyboard.press("Alt+2")
            new = p.get_by_role("button", name="New template")
            close = b.get_by_role("button", name="Close")
            label = b.get_by_placeholder("Daily check", exact=True)
            new.click()
            label.fill("x")
            label.fill("")                                          # taken back: no change
            close.click()
            expect(new).to_be_visible()
            check(not dlg.is_visible(), "an unchanged template asked")
            new.click()
            label.fill("half built")
            b.get_by_role("button", name="+ Field").click()
            for what, go in (("Close", close.click), ("Sign out", lambda: p.click("#btn-logout"))):
                go()
                try:
                    self._asked(p, "stay", stay)
                except AssertionError as e:
                    raise AssertionError("%s did not ask: %s" % (what, e))
                check(label.input_value() == "half built" and b.locator(".builder-section .builder-field").count() == 2,
                      "%s: the template lost its changes: %r, %d fields" % (what, label.input_value(), b.locator(".builder-section .builder-field").count()))
            for key in ("Alt+1", "Alt+3", "Alt+4", "Alt+2"):
                p.keyboard.press(key)
                check(not dlg.is_visible(), "%s asked" % key)
            check(label.input_value() == "half built", "a change of tab lost the changes")
            close.click()
            self._asked(p, "discard", stay)
            expect(new).to_be_visible()
            # one that exists: opened, unchanged, closed unasked; changed, asked
            row = p.locator("#template-list tr").filter(has_text=self.form("fp second"))
            row.get_by_role("button", name="Edit").click()
            close.click()
            expect(new).to_be_visible()
            row.get_by_role("button", name="Edit").click()
            b.get_by_label("Description").fill("what it is for")
            close.click()
            self._asked(p, "stay", stay)
            p.reload()
            check(warned == ["beforeunload"], "closing the page over a changed template: %r" % warned)
            p.locator("#tabs").wait_for(state="visible")
            p.keyboard.press("Alt+2")
            new.click()
            p.reload()
            check(warned == ["beforeunload"], "closing the page over an unchanged template warned")
            check(self.sql("SELECT count(*) FROM lab.form_version WHERE form_name = %s", (self.form("fp second"),)) == [(1,)], "published")
        finally:
            self.close(ctx)

    # ---------------------------------------------------------- a template changed during a project
    def _versioned(self, name, keys, moved_to=1, second=True):
        """A template of its own (FV_1, and FV_2 with SECOND) that new subjects
        KEYS use, on version MOVED_TO; its label."""
        label = "FV " + name
        self.publish(name, FV_1, label)
        for key in keys:
            sid = self.subjects[key] = "FPV%s-%s" % (key, self.tag)
            self.sql("INSERT INTO lab.subject (subject_id, project_id, species_code, sex) "
                     "VALUES (%s, %s, 'meriones_unguiculatus', 'F')", (sid, self.project_id))
            self.sf[(key, name)] = str(self.api.ok("POST", "api/subject-form/add", {
                "subject_id": sid, "form_name": self.form(name), "form_version": 1})["subject_form_id"])
        if second:
            self.publish(name, FV_2)
        for key in keys:
            if moved_to != 1:
                self.move(key, name, moved_to)
        return label

    def _version_of(self, key, name):
        return self.sql("SELECT form_version FROM lab.subject_form WHERE subject_form_id = %s", (self.sf[(key, name)],))[0][0]

    def _on_versions(self, key):
        return self.sql("SELECT session_label, form_version, field_values, note FROM lab.observation_active "
                        "WHERE subject_id = %s ORDER BY occurred_at, recorded_at", (self.subjects[key],))

    def _edit(self, p, name):
        """Open the template in the builder."""
        p.keyboard.press("Alt+2")
        p.locator("#template-list tr").filter(has_text=self.form(name)).get_by_role("button", name="Edit").click()
        expect(p.locator("#builder-problems")).to_contain_text("No problems")
        return p.locator("#builder")

    def c_publish_conflict(self):
        """A template published by someone else after it was opened here is not
        undone: nothing is published, the draft stays, what the other one changed
        is shown, and going on compares the draft with the newer version."""
        ctx = self.context()
        try:
            self._versioned("fv pub", [], second=False)
            p = self.page(ctx, "publish-conflict")
            self.sign_in(p, self.A)
            b, dlg = self._edit(p, "fv pub"), p.locator("#dialog")
            b.get_by_role("button", name="+ Field").click()
            b.locator(".builder-field").last.get_by_placeholder("variable name, e.g. probe depth").fill("fv ben")
            d = json.loads(json.dumps(FV_1))
            d["sections"][0]["fields"].append({"widget": "text", "variable": "fv ann", "label": "Ann's field"})
            self.publish("fv pub", d)
            expect(p.locator("#builder-changes")).to_contain_text("Field added: fv ben")
            p.keyboard.press("Control+s")
            expect(dlg.locator("h2")).to_have_text("The template was changed meanwhile")
            expect(dlg).to_contain_text("published version 2")
            expect(dlg).to_contain_text("Field added: Ann's field")
            latest = "SELECT version, definition::text FROM lab.form_version WHERE form_name = %s ORDER BY version DESC LIMIT 1"
            check(self.sql(latest, (self.form("fv pub"),))[0][0] == 2, "it was published over the other one's version")
            p.keyboard.press("Escape")                              # decide later: the draft stays, and it asks again
            check("fv ben" in [i.input_value() for i in b.get_by_placeholder("variable name, e.g. probe depth").all()], "the draft is gone")
            p.keyboard.press("Control+s")
            dlg.get_by_role("button", name="Go on from version 2").click()
            expect(p.locator("#builder-problems h3")).to_contain_text("Changes from v2")
            expect(p.locator("#builder-changes")).to_contain_text("Field removed: Ann's field")
            b.get_by_role("button", name="+ Field").click()
            f = b.locator(".builder-field").last
            f.locator("select").first.select_option("text")
            f = b.locator(".builder-field").last
            f.get_by_placeholder("variable name, e.g. probe depth").fill("fv ann")
            f.get_by_placeholder("label (optional)").fill("Ann's field")
            expect(p.locator("#builder-changes")).not_to_contain_text("Ann's field")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "version 3")
            now = self.sql(latest, (self.form("fv pub"),))[0]
            check(now[0] == 3 and "fv ben" in now[1] and "fv ann" in now[1], "version 3 is %r" % (now,))
        finally:
            self.close(ctx)

    def c_builder_changes(self):
        """The builder lists what the draft changes, asks before a code means
        something else or the body weight goes, and says which variables exist."""
        ctx = self.context()
        try:
            self._versioned("fv edit", [], second=False)
            p = self.page(ctx, "builder-changes")
            self.sign_in(p, self.A)
            b, dlg, changes = self._edit(p, "fv edit"), p.locator("#dialog"), p.locator("#builder-changes")
            expect(changes).to_contain_text("None: publishing stores no new version.")
            # the label alone, with a note: said for what it is
            b.get_by_placeholder("Daily check", exact=True).fill("FV relabelled")
            b.get_by_placeholder("What changed (optional)").fill("a note for nothing")
            expect(changes).to_contain_text("The template's label changes from FV fv edit to FV relabelled.")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Saved the label of %s" % self.form("fv edit"))
            check("The version note was not kept" in self.toasts(p)[-1], "the toast: %r" % self.toasts(p)[-1])
            b = self._edit(p, "fv edit")
            name = "variable name, e.g. probe depth"
            fields = b.locator(".builder-section .builder-field")
            # a variable that exists, typed and not picked
            coat = fields.nth(1)
            coat.get_by_placeholder(name).fill("fv remark")
            expect(coat.locator(".var-info")).to_contain_text("existing variable: text")
            coat.get_by_placeholder(name).fill("fv coat condition " + self.tag)
            expect(coat.locator(".var-info")).to_contain_text("new variable")
            expect(changes).to_contain_text("values already recorded stay under fv coat; from this version on they go to fv coat condition")
            # units: the remedy, and an emptied box
            weight = fields.nth(0)
            weight.get_by_placeholder("e.g. um, g").fill("mg")
            expect(p.locator("#builder-problems")).to_contain_text("such as fv weight mg")
            weight.get_by_placeholder("e.g. um, g").fill("")
            expect(weight.locator(".var-info")).to_contain_text("the field shows the variable's units, g")
            weight.get_by_placeholder("e.g. um, g").fill("g")
            weight.get_by_label("Body weight (compared with the baseline)").uncheck()
            fields.nth(2).get_by_placeholder("One option per line: value, or value | label").fill("1 | light\n2 | mild\n3 | deep")
            expect(changes.locator("li.asks")).to_have_count(2)
            expect(changes).to_contain_text('the value 2 meant "deep" up to version 1 and now means "mild"')
            expect(p.locator("#btn-publish")).to_be_enabled()
            versions = "SELECT max(version) FROM lab.form_version WHERE form_name = %s"
            p.keyboard.press("Control+s")
            expect(dlg.locator("h2")).to_have_text("Publish version 2 with this change?")
            expect(dlg.locator("li")).to_have_count(2)
            p.keyboard.press("Enter")                               # the first button goes back
            expect(dlg).to_be_hidden()
            check(self.sql(versions, (self.form("fv edit"),)) == [(1,)], "published without the answer")
            p.keyboard.press("Control+s")
            dlg.get_by_role("button", name="Publish it as it is").click()
            self.wait_toast(p, "Published %s version 2" % self.form("fv edit"))
            # what it changed, and the form as it was
            p.locator("#template-list tr").filter(has_text=self.form("fv edit")).get_by_role("button", name="Versions").click()
            t = p.locator("#versions-table tbody tr")
            expect(t).to_have_count(2)
            t.nth(0).get_by_role("button", name="What changed").click()
            expect(dlg).to_contain_text("No field is the body weight any more (it was Weight).")
            p.keyboard.press("Escape")
            t.nth(1).get_by_role("button", name="Show").click()
            expect(dlg).to_contain_text("deep")
            check(dlg.locator(".preview input:not([disabled])").count() == 0, "the preview can be typed in")
            p.keyboard.press("Escape")
            p.get_by_role("button", name="Back to the templates").click()
            # the list asked for twice is drawn once
            b = self._edit(p, "fv edit")
            slow = []
            p.route("**/api/forms", lambda r: slow.append(r))
            b.get_by_role("button", name="Close").click()
            p.keyboard.press("Alt+2")
            self.wait_until(lambda: len(slow) == 2, "the list was not asked for twice", page=p)
            for r in slow:
                r.continue_()
            expect(p.locator("#template-list tr").filter(has_text=self.form("fv edit"))).to_have_count(1)
            p.wait_for_timeout(300)
            expect(p.locator("#template-list h2", has_text="Form templates")).to_have_count(1)
        finally:
            self.close(ctx)

    def c_use_version_stale(self):
        """*Use vN* from a card that is out of date moves nothing back, and an
        earlier version can be chosen."""
        ctx = self.context()
        try:
            label = self._versioned("fv use", ["a"])
            p = self.page(ctx, "use-version")
            self.sign_in(p, self.A)
            self.open_subject(p, "a")
            self.fill_in(p, label)
            card, dlg = p.locator("#subject-card .sf"), p.locator("#dialog")
            expect(card.get_by_role("button", name="Use v2")).to_be_visible()
            d = json.loads(json.dumps(FV_2))
            d["sections"][0]["fields"].append({"widget": "text", "variable": "fv third"})
            self.publish("fv use", d)
            self.move("a", "fv use", 3)
            card.get_by_role("button", name="Use v2").click()
            expect(dlg).to_contain_text("Field removed: Remark")
            dlg.get_by_role("button", name="Use it").click()
            self.wait_toast(p, "Someone changed the version of this subject's form")
            check(self._version_of("a", "fv use") == 3, "the form went back to version %d" % self._version_of("a", "fv use"))
            expect(card).to_contain_text("v3")
            card.get_by_role("button", name="Version…").click()
            dlg.get_by_label("Version").select_option("1")
            expect(dlg).to_contain_text("What changes from version 3 to version 1")
            dlg.get_by_role("button", name="Use it").click()
            self.wait_toast(p, "uses version 1 of")
            check(self._version_of("a", "fv use") == 1, "the earlier version was not taken")
            expect(p.locator("#entry-panel")).to_contain_text("version 1 ·")
        finally:
            self.close(ctx)

    def c_versions_in_use(self):
        """After publishing, who is on which version is shown, and the ticked
        subjects are moved together: all, or none when one was moved meanwhile.
        A subject added later is asked which version, like the others."""
        ctx = self.context()
        try:
            self._versioned("fv many", ["b", "c", "d"], second=False)
            p = self.page(ctx, "versions-in-use")
            self.sign_in(p, self.A)
            b, dlg = self._edit(p, "fv many"), p.locator("#dialog")
            b.get_by_role("button", name="+ Field").click()
            b.locator(".builder-field").last.get_by_placeholder("variable name, e.g. probe depth").fill("fv extra")
            b.get_by_placeholder("What changed (optional)").fill("asks for more")
            expect(p.locator("#builder-changes")).to_contain_text("Field added: fv extra")
            expect(p.locator("#btn-publish")).to_be_enabled()
            p.keyboard.press("Control+s")
            view = p.locator("#form-versions")
            expect(view).to_contain_text("3 subject forms still use an older version")
            expect(view.locator("#versions-table")).to_contain_text("asks for more")
            check([self._version_of(k, "fv many") for k in "bcd"] == [1, 1, 1], "publishing moved a subject")
            move = p.locator("#btn-move")
            expect(move).to_be_disabled()
            view.get_by_label("All of project " + self.project).check()
            expect(move).to_have_text("Move 3 forms…")
            view.get_by_label(self.subjects["d"], exact=True).uncheck()
            expect(move).to_have_text("Move 2 forms…")
            self.move("c", "fv many", 2)                            # someone else, meanwhile
            self.move("c", "fv many", 1)
            self.move("c", "fv many", 2)
            move.click()
            expect(dlg).to_contain_text("Field added: fv extra")
            dlg.get_by_role("button", name="Move", exact=True).click()
            expect(view.locator(".alert.error")).to_contain_text("%s: version 2" % self.subjects["c"])
            check([self._version_of(k, "fv many") for k in "bcd"] == [1, 2, 1], "a part of the move was made")
            expect(move).to_have_text("Move 1 form…")                # the ticks stay; c is there already
            view.get_by_label("All of project " + self.project).check()
            move.click()
            dlg.get_by_role("button", name="Move", exact=True).click()
            self.wait_toast(p, "2 forms moved to version 2.")
            check([self._version_of(k, "fv many") for k in "bcd"] == [2, 2, 2], "not all were moved")
            # and back to the earlier one
            view.get_by_label("Version to move to").select_option("1")
            for k in "bc":
                view.get_by_label(self.subjects[k], exact=True).check()
            move.click()
            dlg.get_by_role("button", name="Move", exact=True).click()
            expect(view.locator("tr.project-row").first).to_contain_text("2 on v1, 1 on v2")
            # a subject added now: the version most of the project uses
            self.open_subject(p, "U")
            card = p.locator("#subject-card")
            card.get_by_label("Template").select_option(self.form("fv many"))
            ver = card.get_by_label("Version", exact=True)
            check(ver.input_value() == "1" and "2 subjects of this project" in ver.locator("option:checked").inner_text(),
                  "the version offered is %r" % ver.locator("option:checked").inner_text())
            ver.select_option("2")
            card.get_by_role("button", name="Add", exact=True).click()
            expect(p.locator("#entry-panel")).to_contain_text("version 2 ·")
            card.get_by_label("Template").select_option(self.form("fv many"))
            card.get_by_label("Version", exact=True).select_option("1")
            card.get_by_role("button", name="Add", exact=True).click()
            self.wait_toast(p, "has this form already, on version 2")
        finally:
            self.close(ctx)

    def c_entry_version_choice(self):
        """An entry refused because its form moved: on the form, go on with the
        version in use (a new entry, filled in; the refused one stays until it is
        saved), or save it on the version it was filled in on."""
        ctx = self.context()
        try:
            label = self._versioned("fv choice", ["e", "f"])
            p = self.page(ctx, "version-choice")
            self.sign_in(p, self.A)
            sent = []
            p.on("request", lambda r: sent.append(json.loads(r.post_data)) if r.url.endswith("api/entry/submit") else None)
            self.open_subject(p, "e")
            self.fill_in(p, label)
            p.fill("#f-0", "70.50")
            p.get_by_role("radio", name="poor").check()
            p.fill("#f-3", "calm")
            p.fill("#f-label", "moved 1")
            p.fill("#f-note", "typed once")
            self.move("e", "fv choice", 2)
            p.keyboard.press("Control+s")
            choice = p.locator("#version-choice")
            expect(choice).to_contain_text("this form is version 1, and the subject's form uses version 2 by now")
            expect(choice).to_contain_text("values already recorded stay under fv coat")
            expect(p.locator("#subject-card .sf")).to_contain_text("v2")
            expect(p.locator("#entry-panel")).not_to_contain_text("save again")
            check(not [t for t in self.toasts(p) if "Enter it again" in t], "the toast sends the person to type it again")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Choose above which version")
            p.fill("#f-0", "70.60")                                  # what is on the form goes along
            check(len(sent) == 1 and self._on_versions("e") == [], "it was sent again, or stored")
            choice.get_by_role("button", name="Continue on version 2…").click()
            expect(p.locator("#entry-panel")).to_contain_text("version 2 ·")
            check(p.input_value("#f-0") == "70.60" and p.input_value("#f-label") == "moved 1"
                  and p.input_value("#f-note") == "typed once", "the form was not filled in")
            left = p.locator("#left-over")
            expect(left).to_contain_text("Coat: poor (is not a field of this version)")
            expect(left).to_contain_text("Remark: calm")
            left.get_by_role("button", name="Add them to the note").click()
            check(p.input_value("#f-note") == "typed once\nCoat: poor\nRemark: calm", "the note is %r" % p.input_value("#f-note"))
            # left without saving: asked, and the refused entry is still there
            self._find(p, "f")
            self._asked(p, "stay")
            check([i["id"] for i in self.outbox(p)] == [sent[0]["event_id"]], "the refused entry is gone before the new one is saved")
            p.get_by_role("radio", name="good").check()
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Saved.")
            check(self.outbox(p) == [] and sent[1]["event_id"] != sent[0]["event_id"], "the outbox has %r" % self.outbox(p))
            check(self._on_versions("e") == [("moved 1", 2, {"fv weight": "70.60", "fv coat condition": "good"},
                                              "typed once\nCoat: poor\nRemark: calm")], "stored: %r" % self._on_versions("e"))
            # the other choice, once
            self.open_subject(p, "f")
            self.fill_in(p, label)
            p.fill("#f-0", "68")
            p.fill("#f-3", "restless")
            p.fill("#f-label", "moved 2")
            self.move("f", "fv choice", 2)
            p.keyboard.press("Control+s")
            choice.get_by_role("button", name="Save as version 1").click()
            self.wait_until(lambda: self._on_versions("f"), "not stored", page=p)
            check(self._on_versions("f") == [("moved 2", 1, {"fv weight": "68", "fv remark": "restless"}, None)],
                  "stored: %r" % self._on_versions("f"))
            check(self.outbox(p) == [] and sent[-1]["keep_form_version"] is True and "keep_form_version" not in sent[0], "sent: %r" % sent[-1])
            expect(p.locator("#entry-panel")).to_contain_text("version 2 ·")
        finally:
            self.close(ctx)

    def c_unsent_version_choice(self):
        """The same two choices for an entry on the Unsent tab, whichever subject
        is shown, and for an imported one; while the server cannot be reached
        they are shown and wait."""
        ctx = self.context()
        try:
            label = self._versioned("fv unsent", ["g", "h", "i"])
            p = self.page(ctx, "unsent-choice")
            flying, last = set(), [0.0]                              # requests without an answer yet; when that last changed

            def seen(change):
                return lambda r: (change(r), last.__setitem__(0, time.monotonic()))
            p.on("request", seen(flying.add))
            p.on("requestfinished", seen(flying.discard))
            p.on("requestfailed", seen(flying.discard))
            self.sign_in(p, self.A)
            down = [True]
            p.route("**/api/**", lambda r: r.abort("connectionrefused") if down[0] else r.fallback())
            sends = [True]
            p.route("**/api/entry/submit", lambda r: r.fallback() if sends[0] else r.abort("connectionrefused"))
            down[0] = False
            for key, w in (("g", "61"), ("h", "62"), ("i", "63")):
                self.open_subject(p, key)
                self.fill_in(p, label)
                p.fill("#f-0", w)
                p.fill("#f-3", "from " + key)
                p.fill("#f-label", "unsent " + key)
                down[0] = True
                p.keyboard.press("Control+s")
                self.wait_until(lambda: len(self.outbox(p)) == "ghi".index(key) + 1, "not kept", page=p)
                self.move(key, "fv unsent", 2)
                down[0] = False
                p.keyboard.press("Alt+2")                            # (a request that is answered: online again)
                expect(p.locator("#net")).to_have_text("Server reachable")
            p.keyboard.press("Alt+3")
            p.click("#btn-send-now")
            rows = p.locator("#outbox-list tbody tr")
            expect(rows.get_by_role("button", name="Continue on version 2…")).to_have_count(3)
            # (an answer still on its way would say that the server is there)
            self.wait_until(lambda: not flying and time.monotonic() - last[0] > 0.5, "the page keeps asking the server", page=p)
            down[0] = True
            p.keyboard.press("Alt+2")                                # (a request that fails; Send now has nothing to send)
            expect(p.locator("#net")).to_have_text("Server unreachable")
            p.keyboard.press("Alt+3")
            row = {k: rows.filter(has_text=self.subjects[k]) for k in "ghi"}
            expect(row["g"].get_by_role("button", name="Save as version 1")).to_be_disabled()
            expect(row["g"]).to_contain_text("choose when it answers again")
            down[0] = False
            p.click("#btn-send-now")
            keep = row["g"].get_by_role("button", name="Save as version 1")
            expect(keep).to_be_enabled(timeout=30000)
            keep.click()
            self.wait_until(lambda: len(self._on_versions("g")) == 1, "not stored", page=p)
            check(self._on_versions("g") == [("unsent g", 1, {"fv weight": "61", "fv remark": "from g"}, None)], "stored: %r" % self._on_versions("g"))
            with p.expect_download() as d:
                p.get_by_role("button", name="Download (JSON)").click()
            path = os.path.join(self.run_dir, "version-choice.json")
            d.value.save_as(path)
            # go on with one, for a subject that is not the one shown
            row["h"].get_by_role("button", name="Continue on version 2…").click()
            expect(p.locator("#subject-card h2")).to_have_text(self.subjects["h"])
            check(p.input_value("#f-0") == "62", "the form was not filled in")
            expect(p.locator("#left-over")).to_contain_text("Remark: from h")
            p.keyboard.press("Alt+3")
            expect(row["h"]).to_contain_text("It is being continued on the form")
            p.keyboard.press("Alt+1")
            down[0] = True
            p.keyboard.press("Control+s")                            # the new one waits, and the refused one with it
            self.wait_until(lambda: len(self.outbox(p)) == 3, "the outbox has %r" % self.outbox(p), page=p)
            p.keyboard.press("Alt+3")
            expect(rows.filter(has_text="It was continued in an entry that waits here")).to_have_count(1)
            down[0] = False
            p.click("#btn-send-now")
            self.wait_until(lambda: len(self.outbox(p)) == 1, "the refused entry stays: %r" % self.outbox(p), page=p, timeout=30)
            check(self._on_versions("h") == [("unsent h", 2, {"fv weight": "62"}, None)], "stored: %r" % self._on_versions("h"))
            # imported: held until its author chooses
            self._discard_from_unsent(p)
            doc = json.load(open(path, encoding="utf-8"))
            doc["items"] = [x for x in doc["items"] if x["summary"]["subject_id"] == self.subjects["i"]]
            json.dump(doc, open(path, "w", encoding="utf-8"))
            p.set_input_files("#import-file", path)
            dlg = p.locator("#dialog")
            dlg.get_by_role("button", name="Check and send yours (1)…").click()
            expect(dlg).to_contain_text("Stays held until you choose")
            expect(dlg.get_by_role("button", name="Nothing can be sent")).to_be_disabled()
            expect(dlg.get_by_role("button", name="Continue on version 2…")).to_be_visible()
            dlg.get_by_label("Save as version 1").check()
            dlg.get_by_role("button", name="Send 1").click()
            self.wait_toast(p, "1 of 1 sent.")
            check(self._on_versions("i") == [("unsent i", 1, {"fv weight": "63", "fv remark": "from i"}, None)], "stored: %r" % self._on_versions("i"))
            check(self.outbox(p) == [], "the outbox has %r" % self.outbox(p))
        finally:
            self.close(ctx)

    def c_entries_over_versions(self):
        """The list of entries has every field of the versions they were made on,
        with units, and tells a field that was not asked from a blank; a
        correction fills in a field added since, and the list, the form and the
        plot say so."""
        ctx = self.context()
        try:
            label = self._versioned("fv list", ["j"])
            sf = self.sf[("j", "fv list")]
            self.api.entry(sf, "2026-11-01T14:00:00Z", {"fv weight": "70", "fv coat": "poor", "fv sedation": "2"}, label="old one")
            self.move("j", "fv list", 2)
            self.api.entry(sf, "2026-11-02T14:00:00Z", {"fv weight": "71", "fv coat condition": "good", "fv sedation": "2",
                                                        "fv pupil": "3.1"}, label="new one")
            p = self.page(ctx, "over-versions")
            self.sign_in(p, self.A)
            self.open_subject(p, "j")
            self.fill_in(p, label)
            hist = p.locator("#history-panel")
            heads = hist.locator("th.field-head").all_inner_texts()
            check(heads == ["Weight (g)", "Coat · fv coat", "Sedation", "Remark", "Coat · fv coat condition", "Pupil (mm)"], "headings: %r" % heads)

            def row(n):
                return hist.locator("tbody tr").nth(n).locator("td").all_inner_texts()[2:8]
            check(row(0) == ["71", "not on v2", "2 mild", "not on v2", "good", "3.1"], "the new entry: %r" % row(0))
            check(row(1) == ["70", "poor", "2 deep", "", "not on v1", "not on v1"], "the old entry: %r" % row(1))
            # fill in the pupil size of the old one
            hist.locator("tbody tr").nth(1).get_by_role("button", name="Correct").click()
            later = p.locator("#later-fields")
            expect(later.locator("summary")).to_have_text("Fields added since version 1 (2)")
            check(later.get_attribute("open") is None, "the added fields are open though none is filled in")
            later.locator("summary").click()
            pupil = later.get_by_label("Pupil (mm)")
            pupil.fill("12")
            p.keyboard.press("Control+s")
            expect(later).to_contain_text("12 is above the maximum, 9")
            pupil.fill("2.90")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Correction saved")
            want = ("old one", 1, {"fv weight": "70", "fv coat": "poor", "fv sedation": "2", "fv pupil": "2.90"}, None)
            check(self._on_versions("j")[0] == want, "stored: %r" % (self._on_versions("j")[0],))
            expect(hist.locator("tbody tr").nth(1).locator(".added-later")).to_have_text("added later")
            check(row(1)[5].startswith("2.90"), "the old entry: %r" % row(1))
            # the plot: what the code meant, and what was filled in later
            p.locator("#plot-var").select_option("fv sedation")
            expect(p.locator("#plot-note")).to_contain_text('The value 2 has meant "deep" in v1 and "mild" in v2')
            p.wait_for_function("() => !document.querySelector('#plot-area.loading')")
            p.locator("#plot-area svg").focus()
            p.keyboard.press("Home")
            expect(p.locator(".plot-tip")).to_contain_text("deep (2)")
            p.keyboard.press("End")
            expect(p.locator(".plot-tip")).to_contain_text("mild (2)")
            p.locator("#plot-var").select_option("fv pupil")
            p.wait_for_function("() => document.querySelector('#plot-title').textContent.startsWith('Pupil') && !document.querySelector('#plot-area.loading') && document.querySelector('#plot-area svg')")
            p.locator("#plot-area svg").focus()
            p.keyboard.press("Home")
            expect(p.locator(".plot-tip")).to_contain_text("filled in later")
            opts = p.locator("#plot-var option").all_inner_texts()
            check(len(set(opts)) == len(opts), "two fields of the plot look the same: %r" % opts)
            # corrected again: the added value is there, and can be cleared
            hist.locator("tbody tr").nth(1).get_by_role("button", name="Correct").click()
            check(later.get_attribute("open") is not None and pupil.input_value() == "2.90", "the added value is not shown")
            pupil.fill("")
            p.keyboard.press("Control+s")
            self.wait_until(lambda: "fv pupil" not in self._on_versions("j")[0][2], "the added value was not cleared", page=p)
            # thirty fields: the list scrolls in its own frame, the actions in view
            d = json.loads(json.dumps(FV_2))
            d["sections"][0]["fields"] += [{"widget": "number", "variable": "fv n%d" % i, "label": "Number %d" % i} for i in range(30)]
            self.publish("fv list", d)
            self.move("j", "fv list", 3)
            self.api.entry(sf, "2026-11-03T14:00:00Z", {"fv n29": "1"}, label="wide")
            self.open_subject(p, "j")
            self.fill_in(p, label)
            expect(hist.locator("th.field-head")).to_have_count(36)
            size = p.evaluate("() => { const w = document.querySelector('#history-panel .table-wrap'), b = w.querySelector('tbody button'); "
                              "return [w.scrollWidth > w.clientWidth, document.documentElement.scrollWidth <= innerWidth, "
                              "b.getBoundingClientRect().right <= w.getBoundingClientRect().right + 1]; }")
            check(size == [True, True, True], "scrolls in its frame, page as wide as the window, actions in view: %r" % size)
        finally:
            self.close(ctx)

    # An instruction as typed, and the elements it is drawn as (a link's
    # target, rel and title are looked at apart).
    MARKDOWN = [
        ("Check the headcap.\nThen  weigh.\n\n\nDone.", "<p>Check the headcap.\nThen  weigh.</p><p>Done.</p>"),
        ("**b** *i* __b__ _i_ ***bi*** ~~s~~ `a *b*`",
         "<p><strong>b</strong> <em>i</em> <strong>b</strong> <em>i</em> <strong><em>bi</em></strong> <s>s</s> <code>a *b*</code></p>"),
        ("**a *b* c** *a **b** c* **a *b***",
         "<p><strong>a <em>b</em> c</strong> <em>a <strong>b</strong> c</em> <strong>a <em>b</em></strong></p>"),
        ("See [the *SOP*](https://example.org/a_(b)_c?x=1&y=2).",
         '<p>See <a href="https://example.org/a_(b)_c?x=1&amp;y=2">the <em>SOP</em></a>.</p>'),
        ("(https://example.org/a_b_c), <http://example.org/>",
         '<p>(<a href="https://example.org/a_b_c">https://example.org/a_b_c</a>), <a href="http://example.org/">http://example.org/</a></p>'),
        ("# One\n### Three\ntext\n---", "<h5>One</h5><h6>Three</h6><p>text</p><hr>"),
        ("- a\n  more\n  - b\n\n* c", "<ul><li><p>a\nmore</p><ul><li><p>b</p></li></ul></li><li><p>c</p></li></ul>"),
        # the numbers typed, unless all are the same
        ("1. a\n2. b\n4. d", '<ol><li value="1"><p>a</p></li><li value="2"><p>b</p></li><li value="4"><p>d</p></li></ol>'),
        ("1. a\n1. b", '<ol><li value="1"><p>a</p></li><li value="2"><p>b</p></li></ol>'),
        ("> said\n>\n> - x", "<blockquote><p>said</p><ul><li><p>x</p></li></ul></blockquote>"),
        ("```\n**x**  <b>\n```", "<pre><code>**x**  &lt;b&gt;</code></pre>"),
        ("\\*a\\* \\[x](https://example.org)\n\\# h\n1\\. x",
         '<p>*a* [x](<a href="https://example.org/">https://example.org</a>)\n# h\n1. x</p>'),
        # nothing taken from what is not Markdown
        ("> 80% of baseline\n>80\n+ 5 mV\n1) x", "<p>&gt; 80% of baseline\n&gt;80\n+ 5 mV\n1) x</p>"),
        ("2*3*4, 5 * 3 * 2, probe_depth_um, *.mat/*.rhd, *.*, food*, ~5 g ~6 g",
         "<p>2*3*4, 5 * 3 * 2, probe_depth_um, *.mat/*.rhd, *.*, food*, ~5 g ~6 g</p>"),
        ("\\\\nas\\_raw\\*x and C:\\data\\*.mat", "<p>\\\\nas\\_raw\\*x and C:\\data\\*.mat</p>"),
        ("**open, `open, [open](, ```", "<p>**open, `open, [open](, ```</p>"),
        # markup, images and other addresses are text
        ("<img src=x onerror=alert(1)><b>x</b>", "<p>&lt;img src=x onerror=alert(1)&gt;&lt;b&gt;x&lt;/b&gt;</p>"),
        ("[x](javascript:alert(1)) [y](data:text/html,z) [z](colony) [w](https://a:b@example.org)",
         "<p>[x](javascript:alert(1)) [y](data:text/html,z) [z](colony) [w](https://a:b@example.org)</p>"),
        ("![pic](https://example.org/a.png)",
         '<p>![pic](<a href="https://example.org/a.png">https://example.org/a.png</a>)</p>'),
    ]

    def c_markdown(self):
        """The texts of a template are read as Markdown, in the preview and in
        the form; they are stored as typed, what only looks like Markdown keeps
        every character, and a link opens in a tab of its own."""
        ctx = self.context()
        try:
            label = self._versioned("fv md", ["md"], second=False)
            p = self.page(ctx, "markdown")
            self.sign_in(p, self.A)
            b = self._edit(p, "fv md")
            b.locator(".builder-section .builder-field").first.get_by_placeholder("help text (optional)").fill("see [SOP](https://example.org/sop), *not* <b>")
            b.get_by_role("button", name="+ Instruction").first.click()
            box = b.locator(".builder-section .builder-field").last.locator("textarea")
            shown = """(want) => { const e = document.querySelector('#builder-preview .instruction').cloneNode(true);
                for (const a of e.querySelectorAll('a')) for (const k of ['target', 'rel', 'title']) a.removeAttribute(k);
                window.__md = e.innerHTML; return e.innerHTML === want; }"""
            for text, want in self.MARKDOWN:
                box.fill(text)
                try:
                    p.wait_for_function(shown, arg=want, timeout=5000)
                except Exception:
                    raise AssertionError("%r is drawn as %r, not %r" % (text, p.evaluate("window.__md"), want))
            # texts that could make the reading slow or deep
            for text in ("*a [" * 4000 + "end1", "> " * 4000 + "end2", "- " * 4000 + "end3", "[" * 8000 + "end4", "`" * 5000 + " `a" * 2000 + " end5"):
                t0 = time.monotonic()
                box.fill(text)
                p.wait_for_function("(t) => document.querySelector('#builder-preview .instruction').textContent.includes(t)", arg=text[-4:])
                check(time.monotonic() - t0 < 5, "%r... took %.1f s" % (text[:12], time.monotonic() - t0))
            typed = "Read the [protocol](https://example.org/p) **first**\n\n1. weigh\n2. connect"
            with p.expect_response("**/api/form/validate") as answer:   # (Publish waits for the check of what is typed)
                box.fill(typed)
            check(not answer.value.json()["problems"], "the template has problems: %r" % answer.value.json())
            expect(p.locator("#btn-publish")).to_be_enabled()
            p.keyboard.press("Control+s")
            self.wait_toast(p, "version 2")
            fields = self.sql("SELECT definition->'sections' FROM lab.form_version WHERE form_name = %s AND version = 2",
                              (self.form("fv md"),))[0][0]
            check(typed in [f.get("text") for s in fields for f in s["fields"]], "the text is not stored as typed: %r" % (fields,))
            self.move("md", "fv md", 2)
            self.open_subject(p, "md")
            self.fill_in(p, label)
            form = p.locator("#entry-panel")
            expect(form.locator(".instruction ol > li")).to_have_count(2)
            expect(form.locator(".instruction strong")).to_have_text("first")
            expect(form.locator(".help em")).to_have_text("not")
            expect(form.locator(".help.md a")).to_have_attribute("href", "https://example.org/sop")
            a = form.locator(".instruction a")
            check((a.get_attribute("target"), a.get_attribute("rel"), a.get_attribute("title"))
                  == ("_blank", "noopener noreferrer", "https://example.org/p"), "the link's attributes")
            ctx.route("https://example.org/**", lambda r: r.fulfill(status=200, body="sop", content_type="text/plain"))
            with ctx.expect_page() as other:
                a.click()
            check(other.value.url == "https://example.org/p", "the link opened %s" % other.value.url)
            expect(form.locator("h2")).to_contain_text(label)
        finally:
            self.close(ctx)

    def c_choice_made_text(self):
        """A field that was a choice and is a text now is still plotted."""
        ctx = self.context()
        try:
            label = self._versioned("fv text", ["k"], second=False)
            sf = self.sf[("k", "fv text")]
            self.api.entry(sf, "2026-11-01T14:00:00Z", {"fv sedation": "2"})
            d = json.loads(json.dumps(FV_1))
            d["sections"][0]["fields"][2] = {"widget": "text", "variable": "fv sedation", "label": "Sedation"}
            self.publish("fv text", d)
            self.move("k", "fv text", 2)
            for n in range(8):
                self.api.entry(sf, "2026-11-0%dT14:00:00Z" % (n + 2), {"fv sedation": "in words %d" % n})
            p = self.page(ctx, "choice-text")
            self.sign_in(p, self.A)
            self.open_subject(p, "k")
            self.fill_in(p, label)
            p.locator("#plot-var").select_option("fv sedation")
            expect(p.locator("#plot-area circle.self")).to_have_count(9)
            expect(p.locator("#plot-area")).to_contain_text("other text")
            p.locator("#plot-area svg").focus()
            p.keyboard.press("Home")
            expect(p.locator(".plot-tip")).to_contain_text("deep (2)")
            p.keyboard.press("End")
            expect(p.locator(".plot-tip")).to_contain_text("in words 7")
        finally:
            self.close(ctx)

    def c_weight_unmarked(self):
        """The newest entry is on a version without a body-weight field: the
        card says that a weight on it is not compared, beside the older one."""
        ctx = self.context()
        try:
            label = self._versioned("fv bw", ["l"])
            self.sql("SELECT lab.fn_set_variable('subject', %s, 'baseline weight', 80)", (self.subjects["l"],))
            sf = self.sf[("l", "fv bw")]
            self.api.entry(sf, "2026-11-01T14:00:00Z", {"fv weight": "78"})
            p = self.page(ctx, "weight-unmarked")
            self.sign_in(p, self.A)
            self.open_subject(p, "l")
            self.fill_in(p, label)
            expect(p.locator("#weight-line")).to_contain_text("97.5% of baseline")
            expect(p.locator("#weight-unmarked")).to_have_count(0)
            self.move("l", "fv bw", 2)
            self.api.entry(sf, "2026-11-02T14:00:00Z", {"fv weight": "62"})
            self.open_subject(p, "l")
            self.fill_in(p, label)
            expect(p.locator("#weight-unmarked")).to_contain_text("version 2 of that form has no body-weight field")
            expect(p.locator(".header-card")).to_contain_text("has no body-weight field")
        finally:
            self.close(ctx)

    def c_moved_on_return(self):
        """A page shown again says that the subject's form was moved meanwhile:
        an untouched form is drawn on the version in use, one being filled in
        stays and says what saving it will ask."""
        ctx = self.context(clock=True)
        try:
            label = self._versioned("fv back", ["m"])
            p = self.page(ctx, "moved-on-return")
            self.sign_in(p, self.A)
            self.open_subject(p, "m")
            self.fill_in(p, label)
            expect(p.locator("#entry-panel")).to_contain_text("version 1 ·")
            self.move("m", "fv back", 2)
            back = "() => { window.dispatchEvent(new Event('focus')); }"
            p.clock.fast_forward(20000)
            p.evaluate(back)
            expect(p.locator("#entry-panel")).to_contain_text("version 2 ·")
            p.fill("#f-0", "66")
            self.move("m", "fv back", 1)
            p.clock.fast_forward(20000)
            p.evaluate(back)
            expect(p.locator("#form-moved")).to_contain_text("uses version 1 by now, and this form is version 2")
            expect(p.locator("#subject-card .sf")).to_contain_text("v1")
            check(p.input_value("#f-0") == "66", "what was typed is gone")
        finally:
            self.close(ctx)

    # ---------------------------------------------------------- shortcuts over a dialog
    def c_shortcuts_keep_dialog(self):
        """No shortcut discards a dialog: the shortcut list opens over it and
        closes again by itself, and the shortcuts of the page behind do
        nothing while it is open."""
        ctx = self.context()
        try:
            p = self.page(ctx, "dialog-shortcuts")
            self.sign_in(p, self.A)
            self.open_subject(p, "K")
            self.fill_in(p, "FP all types")
            dlg, help_ = p.locator("#dialog"), p.locator("dialog").filter(has=p.get_by_role("heading", name="Keyboard shortcuts"))

            def held(what, box, view):
                box.fill("typed " + what)
                p.keyboard.press("Control+Shift+Slash")
                expect(help_).to_be_visible()
                p.keyboard.press("Control+Shift+Slash")
                expect(help_).to_have_count(1)
                expect(box).to_have_value("typed " + what)
                p.keyboard.press("Escape")
                expect(help_).to_have_count(0)
                for key in ("Control+k", "Control+o", "Control+e", "Alt+p", "Alt+1", "Alt+2", "Alt+3", "Alt+4"):
                    box.focus()
                    p.keyboard.press(key)
                    expect(dlg).to_be_visible()
                    check(box.input_value() == "typed " + what, "%s took what was typed in %s" % (key, what))
                    expect(p.locator("#view-" + view)).to_be_visible()
                p.keyboard.press("Escape")
                expect(dlg).to_be_hidden()
            p.locator("#history-panel tbody tr").first.focus()
            p.keyboard.press("Control+e")
            held("a note", dlg.locator("textarea"), "enter")
            p.keyboard.press("Alt+4")
            p.locator("#colony-body").get_by_role("button", name="Add pair…").click()
            held("a pair", dlg.locator("input").nth(0), "colony")
            p.keyboard.press("Alt+3")            # and they work again
            expect(p.locator("#view-outbox")).to_be_visible()
        finally:
            self.close(ctx)

    def c_pup_ids(self):
        """The pups' ids are the database's next ones (lab.fn_next_pup_ids):
        an id written with three digits counts, and they go on past four."""
        pair, litter = "FPQ-" + self.tag, "FPQL-" + self.tag
        self.sql("INSERT INTO lab.breeder_pair (pair_code) VALUES (%s)", (pair,))
        self.sql("INSERT INTO lab.litter (litter_id, pair_code, born_on) VALUES (%s, %s, '2026-05-01')", (litter, pair))
        ctx = self.context()
        try:
            p = self.page(ctx, "pup-ids")
            self.sign_in(p, self.A)
            dlg = p.locator("#dialog")
            for taken, following in (("SUBJ-ID-597", ["SUBJ-ID-0598", "SUBJ-ID-0599"]), ("SUBJ-ID-9998", ["SUBJ-ID-9999", "SUBJ-ID-10000"])):
                self.sql("INSERT INTO lab.subject (subject_id, project_id) VALUES (%s, %s)", (taken, self.project_id))
                p.keyboard.press("Alt+4")
                row = p.locator("#colony-body .card").filter(has=p.get_by_role("heading", name="Litters", exact=True)) \
                    .locator("tr").filter(has=p.get_by_text(litter, exact=True))
                row.get_by_role("button", name="Add pups…").click()
                dlg.get_by_label("How many to register").fill("2")
                got = [dlg.get_by_label("Subject id of pup %d" % k).input_value() for k in (1, 2)]
                check(got == following, "after %s the page gives %r" % (taken, got))
                p.keyboard.press("Escape")
        finally:
            self.close(ctx)

    def c_field_date_range(self):
        """A date and a date-and-time field take 1990 up to, not including,
        2200 (a date and time by its instant, in UTC), refused beside the
        field before anything is sent; the page and the database agree."""
        ctx = self.context()
        try:
            p = self.page(ctx, "date-range")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "T4")
            self.fill_in(p, "FP all types")
            bodies = self.submits(p)
            save = self.saver(p, sid, bodies)
            n = len(self.entries_of(sid))
            check(n == 0, "setup: %d entries" % n)
            form = self.sql("SELECT form_name, form_version FROM lab.subject_form WHERE subject_form_id = %s",
                            (self.sf[("T4", "fp all")],))[0]
            # (what is typed, what is sent, whether it is taken); New York is UTC-05:00 in winter
            cases = {"#f-6": ("fp day", [("0026-03-01", None, False), ("1989-12-31", None, False), ("1990-01-01", None, True),
                                         ("2199-12-31", None, True), ("2200-01-01", None, False), ("2201-06-01", None, False),
                                         ("9999-12-31", None, False)]),
                     "#f-8": ("fp moment", [("0026-03-01T09:30", "0026-03-01T09:30-05:00", False),
                                            ("1989-12-31T18:59", "1989-12-31T18:59-05:00", False),
                                            ("1989-12-31T19:00", "1989-12-31T19:00-05:00", True),
                                            ("2199-12-31T18:59", "2199-12-31T18:59-05:00", True),
                                            ("2199-12-31T19:00", "2199-12-31T19:00-05:00", False),
                                            ("2201-06-01T09:30", "2201-06-01T09:30-04:00", False),
                                            ("9999-12-31T09:30", "9999-12-31T09:30-05:00", False)])}
            sent = 0
            for box, (var, rows) in cases.items():
                msg = p.locator(".field", has=p.locator(box)).locator(".msg:not(.warn)")
                for typed, value, ok in rows:
                    value = value or typed
                    p.fill(box, typed)
                    p.locator(box).press("Shift+Tab")
                    db = self.api.ok("POST", "api/entry/check", {"form_name": form[0], "form_version": form[1],
                                                                 "values": {var: value}})["problems"]
                    check(bool(db) != ok, "the database says %r of %s" % (db, value))
                    if ok:
                        sent += 1
                        expect(msg).to_have_text("")
                        got = save("%s %d" % (var, sent), sent)["values"]
                        check(got == {"fp volume": "1", var: value}, "%s was sent as %r" % (typed, got))
                    else:
                        expect(msg).to_contain_text("must lie from 1990-01-01 up to, not including, 2200-01-01")
                        p.keyboard.press("Control+s")
                        expect(p.locator(".entry-actions")).to_contain_text("Fix the marked fields.")
                        check(p.input_value(box) == typed and len(bodies) == sent, "%s was sent, or rewritten" % typed)
                        p.fill(box, "")
            check(len(self.entries_of(sid)) == sent == 4, "stored: %r" % self.entries_of(sid))
        finally:
            self.close(ctx)

    def c_withdraw_keeps_form(self):
        """Withdrawing an entry does not empty the form being filled in."""
        self.api.entry(self.sf[("S6", "fp all")], "2026-11-08T14:00:00Z", {"fp volume": "1"}, label="wrong one")
        ctx = self.context()
        try:
            p = self.page(ctx, "withdraw")
            self.sign_in(p, self.A)
            self._next_animal(p, "S6")
            row = p.locator("#history-panel tbody tr").filter(has_text="wrong one")
            row.get_by_role("button", name="Withdraw").click()
            p.locator("#dialog input").fill("entered twice")
            p.locator("#dialog").get_by_role("button", name="Withdraw").click()
            self.wait_toast(p, "Entry withdrawn")
            expect(row).to_have_count(0)
            p.wait_for_timeout(500)
            self._still_typed(p, "S6")
        finally:
            self.close(ctx)

    def c_csv_folder_stalled(self):
        """A save does not wait for the CSV folder: with its lock held (as a
        slow share holds it) the page says Saved, and the file follows."""
        ctx = self.context()
        try:
            p = self.page(ctx, "csv-stalled")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "S3")
            self.fill_in(p, "FP all types")
            p.fill("#f-0", "9.25")
            with csv_export.root_lock(self.csv_root):
                t0 = time.monotonic()
                p.keyboard.press("Control+s")
                self.wait_toast(p, "Saved.", timeout=4000)
                took = time.monotonic() - t0
                expect(p.locator("#history-panel tbody")).to_contain_text("9.25", timeout=4000)
                check(p.locator("#entry-panel").get_by_text("waiting to be rewritten").count() == 0,
                      "a CSV file queued a moment ago is reported as a problem")
                time.sleep(3)
            check(took < 3, "the save took %.1f s" % took)
            self.csv_wait(sid, lambda rows: any("9.25" in r for r in rows), "the CSV was not written afterwards")
        finally:
            self.close(ctx)

    def c_csv_locked(self):
        """The subject's CSV file locked as Excel locks it: the page says it is waiting; the server rewrites it later."""
        if os.name != "nt":
            raise Skip("only Windows locks an open file against being replaced")
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        ctx = self.context()
        h = None
        try:
            p = self.page(ctx, "csv-lock")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "L")
            self.fill_in(p, "FP all types")
            p.fill("#f-0", "1")
            p.fill("#f-label", "L1")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "Saved.")
            self.csv_wait(sid, lambda rows: len(rows) == 2, "the CSV was not written")
            path = glob.glob(os.path.join(self.csv_root, "**", sid + ".csv"), recursive=True)[0]
            # GENERIC_READ, share read only (no write, no delete), OPEN_EXISTING
            h = k32.CreateFileW(path, 0x80000000, 0x1, None, 3, 0, None)
            check(h not in (None, wintypes.HANDLE(-1).value), "could not lock the CSV file")
            p.fill("#f-0", "2")
            p.fill("#f-label", "L2")
            p.keyboard.press("Control+s")
            self.wait_until(lambda: len(self.entries_of(sid)) == 2, "the second entry was not stored", page=p)
            # the server tried once it had answered: the page learns of it with the form, and at the next save
            self.wait_until(lambda: (p.evaluate(GET_JS, "api/context?subject_form=" + self.sf[("L", "fp all")])["data"]["csv"]
                                     or {}).get("status") == "pending", "the locked file is not reported", page=p)
            p.fill("#f-0", "3")
            p.fill("#f-label", "L3")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "could not be updated")
            expect(p.locator("#entry-panel")).to_contain_text("CSV file is waiting to be rewritten")
            check(len(self.csv_of(sid)) == 2, "the locked file was written")
            k32.CloseHandle(h)
            h = None
            self.wait_until(lambda: len(self.csv_of(sid)) == 4,
                            "the CSV was not rewritten within 75 s of being closed", timeout=75)
        finally:
            if h:
                k32.CloseHandle(h)
            self.close(ctx)

    def c_network_back_autosend(self):
        """The browser's network drops (the server keeps running, so the
        sign-in holds): a save is kept; when the network is back the page
        sends it by itself, once."""
        ctx = self.context()
        try:
            p = self.page(ctx, "network")
            self.sign_in(p, self.A)
            sid = self.open_subject(p, "V")
            self.fill_in(p, "FP all types")
            ctx.set_offline(True)
            p.fill("#f-0", "6")
            p.fill("#f-label", "V1")
            p.keyboard.press("Control+s")
            self.wait_toast(p, "The server could not be reached")
            expect(p.locator("#outbox-count")).to_have_text("1")
            expect(p.locator("#net")).to_have_text("Server unreachable")
            check(self.entries_of(sid) == [], "stored while offline")
            ctx.set_offline(False)
            expect(p.locator("#outbox-count")).to_have_text("0", timeout=20000)
            rows = self.entries_of(sid)
            check(len(rows) == 1 and rows[0][2] == {"fp volume": "6"}, "after the network came back: %r" % rows)
        finally:
            self.close(ctx)

    def c_console_selftest(self):
        """The console check is able to fail: a style attribute set on the
        page breaks its CSP (style-src 'self'), and the violation is caught."""
        n = len(self.console)
        ctx = self.context()
        try:
            p = self.page(ctx, "csp-selftest")
            p.goto(BASE)
            p.locator("#login-form").wait_for(state="visible")
            p.evaluate("() => { const s = document.createElement('style'); s.textContent = 'body{}'; document.head.appendChild(s); }")
            p.wait_for_timeout(500)
        finally:
            self.close(ctx)
        caught = [c for c in self.console[n:] if "CSP" in c[2] or "Content Security Policy" in c[2]]
        del self.console[n:]
        check(caught, "an inline style (a CSP violation) was not seen on the console")

    def c_integrity(self):
        rows = self.sql("SELECT severity, check_name, subject, detail FROM lab.fn_check_integrity() "
                        "WHERE check_name = 'observation_invalid'")
        check(not rows, "fn_check_integrity: %r" % rows[:3])

    def c_console_clean(self):
        # "Failed to load resource" is the browser's line for every answer of
        # 4xx/5xx and every request that could not connect (the checks make
        # many on purpose); the SW warning is Playwright's, where this script
        # blocks service workers. Anything else -- a script error, a CSP
        # violation, a warning of the page -- fails.
        bad = [c for c in self.console if not c[2].startswith("Failed to load resource")
               and "Service Worker registration blocked by Playwright" not in c[2]]
        check(not bad, "console: %s" % "; ".join("[%s %s] %s" % c for c in bad[:8]))

    def c_server_log_clean(self):
        """No traceback in the server's log. A browser that went away while
        the server answered is one plain line there, not a failure."""
        with open(self.server.log_path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        blocks = [b for b in re.split(r"\n(?=\[[0-9T:-]+\] |-{20,})", text) if "Traceback" in b]
        check(not blocks, "the forms server logged a traceback: %s"
              % (" ".join(blocks[0].split())[:700] if blocks else ""))

    CHECKS = [
        ("signin_signout", "c_signin_signout"),
        ("builder_publish", "c_builder_publish"),
        ("add_subject_form_ui", "c_add_subject_form_ui"),
        ("entry_field_types", "c_entry_field_types"),
        ("csv_written", "c_csv_written"),
        ("number_1e3_refused", "c_number_1e3_refused"),
        ("formula_refused", "c_formula_refused"),
        ("tags", "c_tags"),
        ("tags_ascii_fold_only", "c_tags_ascii"),
        ("note_changed_meanwhile", "c_note_conflict"),
        ("repeated_hour", "c_repeated_hour"),
        ("repeated_hour_field", "c_repeated_hour_field"),
        ("skipped_hour", "c_skipped_hour"),
        ("locked_project", "c_locked_project"),
        ("baseline_stale_409", "c_baseline_409"),
        ("colony", "c_colony"),
        ("colony_master_log", "c_colony_master_log"),
        ("litter", "c_litter"),
        ("weight_colours", "c_weight_colours"),
        ("plot", "c_plot"),
        ("keyboard_shortcuts", "c_keyboard_shortcuts"),
        ("help_links", "c_help_links"),
        ("discard_while_send_fails", "c_discard_while_send_fails"),
        ("discard_while_send_succeeds", "c_discard_while_send_succeeds"),
        ("failed_send_keeps_removal", "c_failed_send_keeps_removal"),
        ("sent_keeps_replacement", "c_sent_keeps_replacement"),
        ("stale_subject_answer", "c_stale_subject_answer"),
        ("stale_subject_form_answer", "c_stale_subject_form_answer"),
        ("send_hang_timeout", "c_send_hang_timeout"),
        ("correction_keeps_stored_times", "c_correction_keeps_stored_times"),
        ("other_tab_signin", "c_other_tab_signin"),
        ("offline", "c_offline"),
        ("offline_stated_login", "c_offline_stated_login"),
        ("send_now_after_network_error", "c_send_now_after_network_error"),
        ("import_json", "c_import_json"),
        ("double_save", "c_double_save"),
        ("empty_entry_asked", "c_empty_entry_asked"),
        ("refused_then_saved", "c_refused_then_saved"),
        ("moved_on_saved", "c_moved_on_saved"),
        ("moved_on_refused", "c_moved_on_refused"),
        ("correction_changed_meanwhile", "c_correction_conflict"),
        ("tags_changed_meanwhile", "c_tags_conflict"),
        ("withdrawn_meanwhile", "c_withdrawn_meanwhile"),
        ("field_date_range", "c_field_date_range"),
        ("leave_form_asked", "c_leave_form"),
        ("leave_form_slow_answer", "c_leave_form_slow"),
        ("leave_form_other_login", "c_leave_form_other_login"),
        ("withdraw_keeps_form", "c_withdraw_keeps_form"),
        ("leave_builder_asked", "c_leave_builder"),
        ("session_time_range", "c_session_time_range"),
        ("approved_numbers_per_species", "c_approved_numbers"),
        ("publish_conflict", "c_publish_conflict"),
        ("builder_changes", "c_builder_changes"),
        ("use_version_stale", "c_use_version_stale"),
        ("versions_in_use", "c_versions_in_use"),
        ("entry_version_choice", "c_entry_version_choice"),
        ("unsent_version_choice", "c_unsent_version_choice"),
        ("entries_over_versions", "c_entries_over_versions"),
        ("choice_made_text", "c_choice_made_text"),
        ("markdown", "c_markdown"),
        ("weight_unmarked", "c_weight_unmarked"),
        ("moved_on_return", "c_moved_on_return"),
        ("shortcuts_keep_dialog", "c_shortcuts_keep_dialog"),
        ("outbox_steps_aside", "c_outbox_steps_aside"),
        ("outbox_stops_when_busy", "c_outbox_stops_when_busy"),
        ("signed_out_shows_nothing", "c_signed_out_shows_nothing"),
        ("login_disabled", "c_login_disabled"),
        ("pup_ids", "c_pup_ids"),
        ("csv_folder_stalled", "c_csv_folder_stalled"),
        ("csv_locked", "c_csv_locked"),
        ("network_back_autosend", "c_network_back_autosend"),
        ("integrity_no_observation_invalid", "c_integrity"),
        ("console_selftest_catches_csp", "c_console_selftest"),
        ("console_clean", "c_console_clean"),
        ("server_log_clean", "c_server_log_clean"),
    ]

    def report(self, status, name, why=""):
        self.results.append((status, name, why))
        line = {"ok": "ok   %s" % name, "FAIL": "FAIL %s: %s" % (name, why), "SKIP": "SKIP %s: %s" % (name, why)}[status]
        print(line, flush=True)

    def run_checks(self):
        only = set(self.args.only.split(",")) if self.args.only else None
        with sync_playwright() as pw:
            self.pw = pw
            self.browser = pw.chromium.launch(channel=self.args.channel or None,
                                              headless=not self.args.visible)
            try:
                for name, meth in self.CHECKS:
                    if only and name not in only:
                        continue
                    t0 = time.monotonic()
                    try:
                        if getattr(self, meth)() != "reported":
                            self.report("ok", name)
                    except Skip as e:
                        self.report("SKIP", name, str(e))
                    except AssertionError as e:
                        self.report("FAIL", name, " ".join(str(e).split())[:600])
                    except Exception as e:
                        self.report("FAIL", name, "%s: %s" % (type(e).__name__, " ".join(str(e).split())[:500]))
                        if self.args.verbose:
                            traceback.print_exc()
                    if self.args.verbose:
                        print("     (%.1f s)" % (time.monotonic() - t0), flush=True)
            finally:
                self.browser.close()


def main():
    global BASE
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", default="")
    ap.add_argument("--channel", default="")
    ap.add_argument("--visible", action="store_true")
    ap.add_argument("--forms-js", default="")
    ap.add_argument("--work-dir", default="")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    known = [name for name, _ in Run.CHECKS]
    unknown = [n for n in args.only.split(",") if n and n not in known]
    if unknown:
        ap.error("no check named %s; the checks are: %s" % (", ".join(unknown), ", ".join(known)))
    # a request a route held, and the page gave up on, leaves Playwright a
    # pending task that asyncio reports when it is collected: not a result
    logging.getLogger("asyncio").setLevel(logging.CRITICAL)
    if args.forms_js:
        args.forms_js = os.path.abspath(args.forms_js)
    temporary = not args.work_dir
    args.work_dir = os.path.abspath(args.work_dir) if args.work_dir else tempfile.mkdtemp(prefix="forms-page-check-")
    os.makedirs(args.work_dir, exist_ok=True)
    args.port = free_port()
    BASE = "http://127.0.0.1:%d/" % args.port
    run = Run(args)
    started = False
    try:
        try:
            run.setup()
            started = True
        except Exception as e:
            print("FAIL setup: %s: %s" % (type(e).__name__, " ".join(str(e).split())[:600]), flush=True)
            if args.verbose:
                traceback.print_exc()
        else:
            run.run_checks()
    finally:
        if run.server:
            run.server.stop()
        run.drop_logins()
    n = {k: sum(1 for r in run.results if r[0] == k) for k in ("ok", "FAIL", "SKIP")}
    counts = "%d ok, %d failed, %d skipped" % (n["ok"], n["FAIL"], n["SKIP"])
    if args.forms_js:
        counts += "; forms.js: " + args.forms_js
    if started and not n["FAIL"]:
        if temporary:
            shutil.rmtree(args.work_dir, ignore_errors=True)
        print("check_forms_page: OK (%s)" % counts, flush=True)
        sys.exit(0)
    print("check_forms_page: FAILED (%s); the server's log and the CSV files are in %s"
          % (counts if started else "it could not start", args.work_dir), flush=True)
    sys.exit(1 if started else 2)


if __name__ == "__main__":
    main()

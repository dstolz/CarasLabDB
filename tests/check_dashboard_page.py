#!/usr/bin/env python3
"""The dashboards' help links, and a form changed during a project, in a
headless browser.

    python tests/check_dashboard_page.py [--channel msedge] [--page FILE] [--live FILE]

No database: the offline page is opened from a local server, and the live
page is served with a stand-in for /api/data that answers the offline page's
own data, with help_url as server.py states it (--help-url), or an error.
Checked: the header's link follows the tab and the page shown; headings and
dialogs link their topic; F1 opens it in a new tab and leaves the page; another
base is used and "" hides every link; the live page's "could not load" notice
links its help. A subject whose newest entry is on a form version without a
body-weight field is said to be, where its older weight is judged; two variables
of one label are told apart in "Variables over time"; and the demo's daily check
is on two versions. A locked project has a padlock, with who locked it and why,
beside its name; a project that is not locked has nothing; so in its export. The Backups page and its line on the Overview: a good word
only for a backup task whose latest run ended ok in time; a failed or overdue
one is named and loses its word; details of another run are said to be; a set
with fewer rows is shown as that; what a detail file says is shown as text,
never as markup; without the status the line says so. The export of a project (Export data…): the
rows of each table are the ones worked out here from the same data, with and
without dates, subjects, event types, roles, variables, tags and history; the
Excel workbook, the zipped CSV files and the one CSV hold every value as stored;
what a spreadsheet would run is text; what Excel cannot hold is refused, never cut
short; the report shows data as text. Nothing leaves the computer.

--page FILE and --live FILE serve FILE in place of the offline and the live
page (a negative control: the file before a change).

It needs Playwright (and `playwright install chromium`, or --channel). Prints
"check_dashboard_page: OK" and exits 0, or what failed and exits 1.
"""
import argparse
import csv
import datetime
import io
import json
import os
import re
import sys
import threading
import xml.etree.ElementTree as ET
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from playwright.sync_api import expect, sync_playwright

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIKI = "https://github.com/dstolz/CarasLabDB/wiki/"
OTHER = "https://help.example/lab/wiki/"


def check(ok, what):
    if not ok:
        raise AssertionError(what)


def serve(pages, api):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/api/data":
                status, body, kind = api["status"], api["body"], "application/json"
            elif path in pages:
                status, body, kind = 200, pages[path], "text/html; charset=utf-8"
            else:
                status, body, kind = 404, b"", "text/plain"
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, "http://127.0.0.1:%d" % httpd.server_address[1]


# ---- the export of a project -------------------------------------------------
ZONE = "Etc/GMT+5"                 # the browser's zone in the export's checks: always UTC-5
MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def day(iso):
    """The calendar day of a stored time in ZONE."""
    return str((datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")) - datetime.timedelta(hours=5)).date())


def read_xlsx(raw):
    """{sheet: [row, ...]}, a row {column: value}: a text as str, a number as int or float."""
    out = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        check(z.testzip() is None, "the workbook's zip is damaged")
        for name in z.namelist():
            ET.fromstring(z.read(name))
        sheets = ET.fromstring(z.read("xl/workbook.xml")).iter(MAIN + "sheet")
        for n, sheet in enumerate(sheets, 1):
            name = sheet.get("name")
            check(len(name) <= 31 and not re.search(r"[\[\]:*?/\\]", name), "a sheet is called %r" % name)
            check(name.lower() not in {x.lower() for x in out}, "two sheets are called %r" % name)
            rows = []
            for row in ET.fromstring(z.read("xl/worksheets/sheet%d.xml" % n)).iter(MAIN + "row"):
                got = {}
                for c in row.iter(MAIN + "c"):
                    check(c.find(MAIN + "f") is None, "the workbook has a formula")
                    if c.get("t") == "inlineStr":
                        value = "".join(x.text or "" for x in c.iter(MAIN + "t"))
                        value = re.sub(r"_x([0-9A-Fa-f]{4})_", lambda m: chr(int(m.group(1), 16)), value)
                    else:
                        value = json.loads(c.find(MAIN + "v").text)
                    got[re.sub(r"\d", "", c.get("r"))] = value
                rows.append(got)
            head = rows[0]
            check(len(set(head.values())) == len(head), "%s has a column twice" % name)
            out[name] = [{head[k]: r.get(k, "") for k in head} for r in rows[1:]]
    return out


def read_csv(text):
    return list(csv.DictReader(io.StringIO(text, newline="")))


def check_export(browser, open_page, api, data):
    """The export dialog against the rows worked out here from the same data."""
    data = json.loads(json.dumps(data))
    pid = next(f["project_id"] for f in data["subjectForms"]      # a project with a guest subject
               if next(s for s in data["subjects"] if s["subject_id"] == f["subject_id"])["project_id"] != f["project_id"])
    own = [s["subject_id"] for s in data["subjects"] if s["project_id"] == pid]
    form_ids = {f["subject_form_id"] for f in data["subjectForms"] if f["project_id"] == pid}
    guests = {f["subject_id"] for f in data["subjectForms"] if f["project_id"] == pid} - set(own)
    mine = [s for s in data["sessions"] if s["subject_id"] in own]
    events = [e for e in data["events"] if e["subject_id"] in own or e["detail"].get("subject_form_id") in form_ids]
    files = [a for a in data["artifacts"] if a["subject_id"] in own]
    # texts and numbers that are easily changed on their way into a file
    odd = {"formula": '=HYPERLINK("http://x","y")', "minus": "-2+3", "at": "@SUM(1)", "coded": "_x0041_ & <b id=planted>\"q\"</b>",
           "control": "a\u0001b", "lines": " two\r\nlines, \u03bcV \U0001f42d ", "number": "-1.50"}
    noted = sorted(events, key=lambda e: e["event_id"])[:len(odd)]
    for e, text in zip(noted, odd.values()):
        e["notes"] = text
    weighed = next(e for e in events if e["event_type"] == "husbandry" and e["detail"].get("weight_g"))
    weighed["detail"]["weight_g"] = "70.10"
    recorded = next(e for e in events if e["event_type"] == "recording")
    recorded["detail"]["sample_rate_hz"] = "24414.0625000000000001"
    recorded["detail"]["hardware_config"] = '{"gain": 1.50}'
    mine[0]["started_at"] = None                                      # a session without a start
    mine[1].update(started_at="2026-03-02T15:00:00.000001Z", ended_at="2026-03-02T15:20:34.500004Z")
    days = sorted(day(e["occurred_at"]) for e in events)
    first, last = days[len(days) // 4], days[3 * len(days) // 4]
    # late in the evening of the last day chosen, which is the next day in UTC
    late = next(e for e in events if e["event_type"] == "husbandry" and e is not weighed)
    late["occurred_at"] = str(datetime.date.fromisoformat(last) + datetime.timedelta(days=1)) + "T03:30:00.000000Z"
    project = next(p for p in data["projects"] if p["project_id"] == pid)
    project["name"] = 'A/B </style><img src=x id=planted> "study"'
    old_e = {e["supersedes"] for e in data["events"]} | {r["entity_id"] for r in data["retractions"] if r["entity_kind"] == "event"}
    old_a = {a["supersedes"] for a in data["artifacts"]} | {r["entity_id"] for r in data["retractions"] if r["entity_kind"] == "artifact"}
    check(any(e["event_id"] in old_e for e in events), "the demo's project has no corrected or withdrawn event")
    by_id = {e["event_id"]: e for e in data["events"]}
    after = {e["supersedes"]: e["event_id"] for e in data["events"] if e["supersedes"]}

    def dated(a):                  # a file is dated by its event, as corrected
        eid = a["produced_by_event_id"]
        while eid in after:
            eid = after[eid]
        return by_id[eid]["occurred_at"]

    # this project is locked, late in the evening by the viewer's clock, and no other
    who = data["people"][0]
    data["projectLocks"] = [{"project_id": pid, "note": '=1+1 <i id=planted>"final"</i>', "locked_at": "2026-06-02T03:04:05.000006Z",
                             "locked_by": who["person_id"], "locked_login": "a_login"}]
    api.update(status=200, body=json.dumps(data).encode("utf-8"))
    ctx, p = open_page(browser, "/live", timezone_id=ZONE)
    p.locator("#live-status.ok").wait_for()
    p.evaluate("h => { location.hash = h; }", "page=project:" + pid)
    p.locator(".pg-export [data-export-project]").click()
    go, status = p.locator("#ex-go"), p.locator("#ex-status")

    def save(kind):
        p.locator('#ex-formats input[value="%s"]' % kind).check()
        with p.expect_download() as got:
            go.click()
        with open(got.value.path(), "rb") as fh:
            raw = fh.read()
        expect(status).to_contain_text("Exported.")
        return raw, got.value.suggested_filename

    def ids(rows, key):
        return sorted(r[key] for r in rows)

    def same(book, sessions, evs, arts, what):
        for sheet, key, want in (("Sessions", "session_id", sessions), ("Events", "event_id", evs), ("Files", "artifact_id", arts)):
            check(ids(book[sheet], key) == ids(want, key), "%s: %s has %d rows, not the %d expected" % (
                what, sheet, len(book[sheet]), len(want)))

    # everything
    raw, name = save("xlsx")
    check(re.fullmatch(r"[a-z0-9-]+_export_2026-07-02\.xlsx", name) is not None, "the workbook is called %r" % name)
    book = read_xlsx(raw)
    same(book, mine, events, files, "everything")
    check(ids(book["Subjects"], "subject_id") == sorted(set(own) | guests), "the subjects are not the project's")
    about = {r["item"]: r["value"] for r in book["About"]}
    check(about["Source"] == "the lab\u2019s live database" and about["Chosen: dates"] == "all", "About says %r" % about)
    lock, = data["projectLocks"]
    row, = book["Project"]
    check(row["locked_at"] == lock["locked_at"] and row["locked_local"][:19] == "2026-06-01 22:04:05" and row["locked_by"] == who["full_name"]
          and row["locked_login"] == "a_login" and row["lock_note"] == lock["note"], "the lock is written as %r" % row)
    check(about["Project lock"].startswith("Locked by " + who["full_name"]) and about["Project lock"].endswith(": " + lock["note"]),
          "About does not say the lock: %r" % about)
    rows = {r["event_id"]: r for r in book["Events"]}
    for e in events:
        r = rows[e["event_id"]]
        check(r["occurred_at"] == e["occurred_at"] and r["notes"] == (e["notes"] or "") and r["occurred_local"][:10] == day(e["occurred_at"]),
              "event %s is written as %r" % (e["event_id"], r))
        check((r["state"] == "active") == (e["event_id"] not in old_e), "event %s has the state %s" % (e["event_id"], r["state"]))
    lasts = {r["session_id"]: r for r in book["Sessions"]}
    for s in mine:
        check(all(lasts[s["session_id"]][k] == (s[k] or "") for k in ("started_at", "ended_at")),
              "session %s is written as %r" % (s["session_id"], lasts[s["session_id"]]))
    check(str(lasts[mine[1]["session_id"]]["duration_s"]) == "1234.500003", "a duration is %r" % lasts[mine[1]["session_id"]]["duration_s"])
    # each detail field of each event, as stored, in the table of its type or form
    details = {r["event_id"]: r for sheet, rs in book.items() for r in rs
               if sheet not in ("Events", "Files", "Event inputs") and "event_id" in r}
    check(set(details) == set(rows), "an event has no detail row")
    for e in events:
        for k, v in e["detail"].items():
            want = "" if v is None else str(v).lower() if isinstance(v, bool) else v
            check(details[e["event_id"]][k] == want, "%s of event %s is %r, not %r" % (k, e["event_id"], details[e["event_id"]][k], want))
    check(details[weighed["event_id"]]["weight_g"] == "70.10", "a weight lost its last digit")
    for a, r in zip(sorted(files, key=lambda a: a["artifact_id"]), sorted(book["Files"], key=lambda r: r["artifact_id"])):
        check(all(r[k] == (a[k] if a[k] is not None else "") for k in ("relative_path", "checksum", "size_bytes", "created_at"))
              and r["occurred_at"] == dated(a), "file %s is written as %r" % (a["artifact_id"], r))
    # the current values: the newest row per entity and variable, if it sets one
    newest = {}
    for v in sorted(data["variableValues"], key=lambda v: v["value_id"]):
        newest[v["entity_kind"], v["entity_id"], v["variable"]] = v
    members = {"project": {pid}, "subject": set(own) | guests, "session": {s["session_id"] for s in mine},
               "event": set(rows), "artifact": {a["artifact_id"] for a in files}}
    values = {k: v["value"] for k, v in newest.items() if v["op"] == "set" and k[1] in members[k[0]]}
    got = {(r["entity_kind"], r["entity_id"], r["variable"]): r["value"] for r in book["Variables"]}
    check(values and got == values, "the variables are not the current values")
    units = {v["name"]: v["units"] for v in data["variables"]}
    for (kind, eid, var), value in values.items():                   # and a column each in the entity's own table
        if kind == "event":
            col = "variable: " + var + (" (%s)" % units[var] if units[var] else "")
            check(details[eid][col] == value, "%s of event %s is %r in its row" % (var, eid, details[eid].get(col)))
    history = [v for v in data["variableValues"] if v["entity_id"] in members[v["entity_kind"]] and v["entity_kind"] in members]
    check(ids(book["Variable history"], "value_id") == ids(history, "value_id"), "the variable history is not whole")

    # the same tables as CSV files, and in one file
    raw, name = save("zip")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        check(z.testzip() is None and "about.csv" in z.namelist(), "the zip holds %r" % z.namelist())
        flat = {r["event_id"]: r for r in read_csv(z.read("events.csv").decode("utf-8-sig"))}
        check(set(flat) == set(rows), "events.csv has other events than the workbook")
        for e, (kind, text) in zip(noted, odd.items()):
            want = "'" + text if kind in ("formula", "minus", "at") else text
            check(flat[e["event_id"]]["notes"] == want, "a note is %r in the CSV, not %r" % (flat[e["event_id"]]["notes"], want))
        husbandry = {r["event_id"]: r for r in read_csv(z.read("events_husbandry.csv").decode("utf-8-sig"))}
        check(husbandry[weighed["event_id"]]["weight_g"] == "70.10", "a weight is changed in the CSV")
        row, = read_csv(z.read("project.csv").decode("utf-8-sig"))
        check(row["locked_at"] == lock["locked_at"] and row["lock_note"] == "'" + lock["note"], "the lock is %r in the CSV" % row)
    raw, name = save("csv")
    text = raw.decode("utf-8-sig")
    check("# Events (%d)\r\n" % len(events) in text and "# Files (%d)\r\n" % len(files) in text, "the one CSV lacks a table")

    # dates, by the viewer's day, both ends included; the session without a start is left out and said to be
    def within(iso):
        return iso is not None and first <= day(iso) <= last
    p.locator("#ex-from").fill(first)
    p.locator("#ex-to").fill(last)
    expect(status).to_contain_text("1 session without a start time is left out")
    book = read_xlsx(save("xlsx")[0])
    same(book, [s for s in mine if within(s["started_at"])], [e for e in events if within(e["occurred_at"])],
         [a for a in files if within(dated(a))], "dates")
    check(first + " to " + last in {r["item"]: r["value"] for r in book["About"]}["Chosen: dates"], "About does not say the dates")
    check(0 < len(book["Events"]) < len(events), "the dates narrowed nothing")
    # current rows only
    p.locator("#ex-history").uncheck()
    book = read_xlsx(save("xlsx")[0])
    same(book, [s for s in mine if within(s["started_at"])], [e for e in events if within(e["occurred_at"]) and e["event_id"] not in old_e],
         [a for a in files if within(dated(a)) and a["artifact_id"] not in old_a], "current rows")
    check("Variable history" not in book, "the history is exported though it was left out")
    # dates that make no range
    p.locator("#ex-to").fill("2001-01-01")
    expect(status).to_have_text("From is later than To.")
    expect(go).to_be_disabled()
    p.locator("#ex-from").fill("")
    p.locator("#ex-to").fill("")
    expect(go).to_be_enabled()

    # one subject, one event type, one role, one variable, a tag, fewer tables
    animal = recorded["subject_id"]
    p.locator('#ex-subjects [data-all=""]').click()
    p.locator("#ex-subjects input[type=search]").fill(animal.lower())
    p.locator('#ex-subjects [data-all="1"]').click()
    expect(p.locator("#ex-subjects .ex-n")).to_contain_text("1 of ")
    p.locator('#ex-types [data-all=""]').click()
    p.locator('#ex-types input[value="recording"]').check()
    p.locator('#ex-roles [data-all=""]').click()
    p.locator('#ex-roles input[value="raw"]').check()
    p.locator('#ex-vars [data-all=""]').click()
    p.locator('#ex-vars input[value="probe depth"]').check()
    p.locator('#ex-tables input[value="members"]').uncheck()
    p.locator('#ex-tables input[value="tags"]').uncheck()
    p.locator("#ex-tags").fill("-qc:fail")
    p.locator("#ex-tags").press("Enter")
    book = read_xlsx(save("xlsx")[0])
    tagged = {}
    for r in sorted(data["tagAssignments"], key=lambda r: r["assignment_id"]):
        tagged[r["entity_id"], r["tag"]] = r["op"]
    same(book, [s for s in mine if s["subject_id"] == animal],
         [e for e in events if e["subject_id"] == animal and e["event_type"] == "recording" and e["event_id"] not in old_e],
         [a for a in files if a["subject_id"] == animal and a["role"] == "raw" and a["artifact_id"] not in old_a
          and tagged.get((a["artifact_id"], "qc:fail")) != "add"], "one subject")
    check(ids(book["Subjects"], "subject_id") == [animal], "another subject is exported")
    check({r["variable"] for r in book["Variables"]} == {"probe depth"}, "another variable is exported")
    check("Members" not in book and "Tags" not in book and "tags" not in book["Sessions"][0], "a table not chosen is exported")
    about = {r["item"]: r["value"] for r in book["About"]}
    check(about["Chosen: subjects"] == animal and about["Chosen: tags"] == "-qc:fail on files", "About says %r" % about)
    ctx.close()

    # a text longer than an Excel cell is refused, and the CSV has all of it
    noted[0]["notes"] = "x" * 32768
    api.update(status=200, body=json.dumps(data).encode("utf-8"))
    ctx, p = open_page(browser, "/live", timezone_id=ZONE)
    p.locator("#live-status.ok").wait_for()
    p.keyboard.press("2")
    p.locator("#projects-export").click()
    p.locator("#ex-project").select_option(pid)
    go, status = p.locator("#ex-go"), p.locator("#ex-status")
    go.click()
    expect(status).to_contain_text("Not exported.")
    expect(status).to_contain_text("32,768 characters")
    check("x" * 32768 in save("csv")[0].decode("utf-8-sig"), "the CSV cut a text short")
    # the report: the data as text, never as markup
    p.locator('#ex-formats input[value="pdf"]').check()
    ctx.add_init_script("window.print = () => { document.documentElement.dataset.printed = '1'; }")
    with ctx.expect_page() as new:
        go.click()
    r = new.value
    expect(r.locator("h1")).to_have_text(project["name"])
    check(r.locator("#planted").count() == 0, "a text of the data became markup in the report")
    expect(r.locator("#s-events .ct")).to_have_text(format(len(events), ","))
    expect(r.locator("#s-events + table tbody tr")).to_have_count(len(events))
    expect(r.locator("#s-files + table tbody tr")).to_have_count(len(files))
    expect(r.locator("#s-events + table")).to_contain_text("70.10")
    check(r.locator(".demo").count() == 0, "the live data are called synthetic")
    expect(r.locator("#lock")).to_contain_text("Locked by " + who["full_name"])
    expect(r.locator("#lock")).to_contain_text(lock["note"])
    check("a_login" not in r.locator("#lock").inner_text(), "the report holds a login")
    # another project, which is not locked: the same columns, empty, and nothing is said of it
    other = next(q for q in data["projects"] if q["project_id"] != pid)
    p.locator("#ex-project").select_option(other["project_id"])
    book = read_xlsx(save("xlsx")[0])
    row, = book["Project"]
    check(row["name"] == other["name"] and all(row[k] == "" for k in ("locked_at", "locked_local", "locked_by", "locked_login", "lock_note")),
          "a project that is not locked is written as %r" % row)
    check("Project lock" not in {q["item"] for q in book["About"]}, "About speaks of a lock that is not there")
    ctx.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--channel", default="")
    ap.add_argument("--page", default=os.path.join(REPO, "web", "lab-dashboard.html"))
    ap.add_argument("--live", default=os.path.join(REPO, "web", "live", "lab-dashboard-live.html"))
    args = ap.parse_args()
    with open(os.path.join(REPO, "wiki", "help-topics.json"), encoding="utf-8") as fh:
        topics = json.load(fh)["topics"]

    def url(topic, base=WIKI):
        t = topics[topic]
        return base + t["page"] + ("#" + t["anchor"] if t["anchor"] else "")

    pages = {}
    for name, path in (("/", args.page), ("/live", args.live)):
        with open(path, "rb") as fh:
            pages[name] = fh.read()
    api = {"status": 200, "body": b"{}"}
    httpd, site = serve(pages, api)
    errors = []

    def open_page(browser, path, **context):
        ctx = browser.new_context(**context)
        ctx.set_default_timeout(10000)
        # nothing leaves the computer: the chart library is refused, the help answered here
        ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith(site)
                  else r.fulfill(status=200, body="help", content_type="text/plain")
                  if r.request.url.startswith((WIKI, OTHER)) else r.abort())
        p = ctx.new_page()
        p.on("pageerror", lambda e: errors.append(str(e)))
        p.goto(site + path)
        return ctx, p

    def f1(ctx, p, want):
        here = p.url
        with ctx.expect_page(timeout=5000) as new:
            p.keyboard.press("F1")
        got = new.value
        got.wait_for_load_state()
        check(got.url == want, "F1 opened %s, not %s" % (got.url, want))
        got.close()
        check(p.url == here, "F1 navigated the page away to %s" % p.url)

    def links(p, base):
        top = p.locator("#help-top")
        expect(top).to_be_visible()
        expect(top).to_have_attribute("href", url("dashboard", base))
        expect(top).to_have_attribute("target", "_blank")
        expect(top).to_have_attribute("rel", "noopener noreferrer")

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel=args.channel or None)

            # the offline page
            ctx, p = open_page(browser, "/")
            top = p.locator("#help-top")
            links(p, WIKI)
            f1(ctx, p, url("dashboard"))
            for sel, topic in (("#attention-card .attn-head a", "dashboard.needs-attention"),
                               ("#status-card > a.help-link", "dashboard.system-status"),
                               ("#integrity-card > a.help-link", "dashboard.integrity"),
                               (".filters > a.help-link", "dashboard.filters")):
                expect(p.locator(sel)).to_have_attribute("href", url(topic))
            for topic in ("dashboard.needs-attention.weight", "dashboard.needs-attention.protocols"):
                expect(p.locator('#attention-body a[data-help="%s"]' % topic)).to_have_attribute("href", url(topic))
            for key, topic in (("2", "dashboard.tabs"), ("8", "dashboard.colony"), ("1", "dashboard")):
                p.keyboard.press(key)
                expect(top).to_have_attribute("href", url(topic))
            dialog = p.locator("#modal-help")
            p.keyboard.press("?")
            expect(p.locator("#modal-body")).to_contain_text("F1")
            expect(dialog).to_have_attribute("href", url("dashboard.shortcuts"))
            f1(ctx, p, url("dashboard.shortcuts"))
            p.keyboard.press("Escape")
            # a quick look, then the pages
            p.keyboard.press("5")
            p.locator("#view-events tbody tr").first.click()
            expect(dialog).to_have_attribute("href", url("dashboard.dialogs"))
            f1(ctx, p, url("dashboard.dialogs"))
            p.keyboard.press("Escape")
            sid = p.evaluate("() => window.LAB_DATA.subjects[0].subject_id")
            pid = p.evaluate("() => window.LAB_DATA.projects[0].project_id")
            for page_id, topic in (("subject:%s" % sid, "dashboard.subject-page"),
                                   ("project:%s" % pid, "dashboard.project-page"),
                                   ("activity", "dashboard.activity"),
                                   ("backups", "dashboard.backups")):
                p.evaluate("h => { location.hash = h; }", "page=" + page_id)
                expect(top).to_have_attribute("href", url(topic))
                expect(p.locator(".pg-kind a.help-link")).to_have_attribute("href", url(topic))
                f1(ctx, p, url(topic))
                if topic not in ("dashboard.activity", "dashboard.backups"):
                    expect(p.locator("#pg-sec-plot a.help-link")).to_have_attribute("href", url("dashboard.plot"))
                if topic == "dashboard.project-page":
                    expect(p.locator('.pg-export a[data-help="dashboard.export"]')).to_have_attribute(
                        "href", url("dashboard.export"))
            data = json.loads(p.evaluate("() => JSON.stringify(window.LAB_DATA)"))

            # a locked project has a padlock beside its name wherever it is named;
            # one that is not locked has no icon and no word about it
            lock, = data["projectLocks"]
            names = {q["project_id"]: q["name"] for q in data["projects"]}
            locked = names[lock["project_id"]]
            unlocked = names[pid]
            check(locked != unlocked, "the demo's first project is locked")

            def padlocks(scope, said=lock["note"]):
                icons = scope.locator(".plock")
                expect(icons).to_have_count(1)
                expect(icons).to_have_attribute("title", re.compile("^Locked by .*: " + re.escape(said) + "$"))
                return icons

            for where in ("#proj-links .proj-link", "#view-projects tbody tr"):
                p.evaluate("h => { location.hash = h; }", "" if "links" in where else "tab=projects")
                rows = p.locator(where)
                expect(rows.first).to_be_visible()
                padlocks(rows.filter(has_text=locked))
                expect(rows.locator(".plock")).to_have_count(1)
                check("nlocked" not in rows.filter(has_text=unlocked).inner_text(), "a project is said to be unlocked")
            p.locator("#view-projects tbody tr").filter(has_text=locked).click()
            padlocks(p.locator("#modal-title"))
            p.keyboard.press("Escape")
            p.fill("#goto", locked)
            padlocks(p.locator(".finder-item"))
            p.fill("#goto", unlocked)
            expect(p.locator(".finder-item .plock")).to_have_count(0)
            p.keyboard.press("Escape")
            for project, n in ((lock["project_id"], 1), (pid, 0)):
                p.evaluate("h => { location.hash = h; }", "page=project:" + project)
                expect(p.locator("#entity-page h2").first).to_contain_text(names[project])
                expect(p.locator("#entity-page h2 .plock")).to_have_count(n)
                expect(p.locator("#entity-page .pg-sub").first).to_contain_text(
                    "locked by " if n else "started ")
                check(n or "ocked" not in p.locator(".pg-head").inner_text(), "an open project's page speaks of a lock")

            # the Backups page, and its line on the Overview (the demo: every
            # backup task ok)
            p.evaluate("() => { location.hash = ''; }")
            strip = p.locator("#backup-strip")
            expect(strip).to_have_class("card bk-strip good")
            for said in ("Last backup ", "read back to its end", "second copy checked ",
                         "restore tested ", "changes archived continuously"):
                expect(strip).to_contain_text(said)
            expect(strip.locator("a")).to_have_attribute("href", "#page=backups")
            p.keyboard.press("b")
            check(p.evaluate("() => location.hash") == "#page=backups", "b did not open the Backups page")
            expect(p.locator("#entity-page h2")).to_have_text("Backups")
            expect(p.locator("#entity-page .bk-verdict")).to_contain_text("Every backup task")
            for sec in ("reported", "sets", "pitr", "notin", "tasks"):
                expect(p.locator("#pg-sec-" + sec)).to_have_count(1)
            newest = next(d for d in data["status"]["tasks"]["details"] if d["task"] == "backup")["detail"]["facts"]
            expect(p.locator("#pg-sec-reported")).to_contain_text(newest["set"])
            expect(p.locator("#pg-sec-sets tbody tr")).to_have_count(len(newest["sets"]))
            expect(p.locator("#pg-sec-pitr tbody tr")).to_have_count(2)
            check(not p.locator(".filters").is_visible(), "the filters show on the Backups page")
            p.go_back()
            expect(strip).to_be_visible()
            ctx.close()

            def with_status(change):
                """The demo's data with CHANGE made to (a copy of) its status."""
                body = json.loads(json.dumps(data))
                change(body)
                api.update(status=200, body=json.dumps(body).encode("utf-8"))
                ctx, p = open_page(browser, "/live")
                p.locator("#live-status.ok").wait_for()
                return ctx, p

            def task_file(body, task):
                return next(f for f in body["status"]["tasks"]["files"] if f["task"] == task)

            def task_detail(body, task):
                return next(d for d in body["status"]["tasks"]["details"] if d["task"] == task)["detail"]

            def failed(body):          # the backup failed: an append-only table has fewer rows
                st = task_file(body, "backup")["status"]
                st.update(exit_code=1, ok=False, summary="ERROR: fewer rows than in lab_x")
                task_detail(body, "backup")["facts"].update(
                    compared_with="lab_20260701_033100",
                    fewer_rows=[{"table": "event", "before": 120, "now": 3}])
            ctx, p = with_status(failed)
            strip = p.locator("#backup-strip")
            expect(strip).to_have_class("card bk-strip bad")
            expect(strip).to_contain_text("1 item needs attention")
            expect(strip).to_contain_text("Database backup")
            check("Last backup" not in strip.inner_text(), "a failed backup is still called the last backup")
            expect(strip).to_contain_text("restore tested ")
            p.locator("#backup-strip a").click()
            expect(p.locator("#entity-page .bk-verdict")).to_contain_text("1 item needs attention")
            expect(p.locator("#pg-sec-reported .bk-warn")).to_contain_text("lab.event 120 → 3")
            ctx.close()

            def overdue(body):         # the restore drill last ran long ago
                st = task_file(body, "restore_drill")["status"]
                st.update(started_at="2026-01-01T05:00:00.000000+00:00", finished_at="2026-01-01T05:02:00.000000+00:00")
            ctx, p = with_status(overdue)
            strip = p.locator("#backup-strip")
            expect(strip).to_have_class("card bk-strip warn")
            check("restore tested" not in strip.inner_text(), "an overdue restore drill is still called tested")
            expect(strip).to_contain_text("Last backup ")
            p.keyboard.press("b")
            expect(p.locator("#pg-sec-reported")).to_contain_text("These details are of the run that wrote them")
            ctx.close()

            def markup(body):          # what a file says is text
                task_detail(body, "backup")["facts"]["set"] = "<img src=x id=planted>"
                task_file(body, "backup")["status"]["summary"] = "<b id=planted2>as written</b>"
            ctx, p = with_status(markup)
            p.keyboard.press("b")
            expect(p.locator("#pg-sec-reported")).to_contain_text("<img src=x id=planted>")
            expect(p.locator("#pg-sec-tasks")).to_contain_text("<b id=planted2>as written</b>")
            check(p.locator("#planted, #planted2").count() == 0, "a detail file's text became markup")
            ctx.close()

            def no_details(body):      # tasks that left no detail files
                body["status"]["tasks"]["details"] = []
            ctx, p = with_status(no_details)
            expect(p.locator("#backup-strip")).to_have_class("card bk-strip good")
            p.keyboard.press("b")
            expect(p.locator("#pg-sec-sets")).to_contain_text("has left no details")
            ctx.close()

            def locks(body):           # the live data's own locks: none, and a note that is markup
                body["projectLocks"] = [dict(lock, project_id=pid, locked_by=None, locked_login="a_login",
                                             note='<b id="planted3">"x"</b>')]
            ctx, p = with_status(locks)
            rows = p.locator("#proj-links .proj-link")
            expect(padlocks(rows.filter(has_text=unlocked), '<b id="planted3">"x"</b>')).to_have_attribute(
                "title", re.compile("^Locked by a_login, "))
            expect(rows.locator(".plock")).to_have_count(1)
            check(p.locator("#planted3").count() == 0, "a lock's note became markup")
            ctx.close()
            ctx, p = with_status(lambda body: body.pop("projectLocks"))
            expect(p.locator("#proj-links .proj-link").first).to_be_visible()
            check(p.locator(".plock").count() == 0, "a lock without the data")
            ctx.close()

            for change, said in ((lambda body: body.pop("status"), "not part of this data"),
                                 (lambda body: body["status"]["tasks"].update(configured=False, files=[], details=[]),
                                  "not configured")):
                ctx, p = with_status(change)
                strip = p.locator("#backup-strip")
                expect(strip).to_have_class("card bk-strip")
                expect(strip).to_contain_text(said)
                check("Last backup" not in strip.inner_text(), "a good word without a status")
                p.keyboard.press("b")
                expect(p.locator("#entity-page .bk-verdict")).to_contain_text(said)
                ctx.close()

            check_export(browser, open_page, api, data)

            # a form changed during a project: the demo has two versions of the daily check
            entries = [e for e in data["events"] if e["event_type"] == "observation"
                       and e["detail"]["form_name"] == "daily check"]
            check({e["detail"]["form_version"] for e in entries} == {"1", "2"}, "the demo's daily check has one version")
            # ... and the same data once version 2 had lost the mark, and its new
            # field were called what another one is
            changed = json.loads(json.dumps(data))
            changed["bodyWeightFields"] = [r for r in data["bodyWeightFields"] if r["form_version"] == 1]
            ended = {e["subject_id"] for e in data["events"] if e["event_type"] == "endpoint"}
            newest = max((e for e in entries if e["detail"]["form_version"] == "2" and e["subject_id"] not in ended),
                         key=lambda e: e["occurred_at"])
            animal = newest["subject_id"]
            changed["events"] = [e for e in changed["events"]
                                 if not (e["event_type"] == "husbandry" and e["subject_id"] == animal
                                         and e["occurred_at"] >= newest["occurred_at"])]
            next(v for v in changed["variables"] if v["name"] == "pupil size")["label"] = "Body weight"
            for name, body in (("changed", changed), ("as it is", data)):
                api.update(status=200, body=json.dumps(body).encode("utf-8"))
                ctx, p = open_page(browser, "/live")
                p.locator("#live-status.ok").wait_for()
                note = p.locator("#attention-body .attn-unmarked")
                if name == "changed":
                    expect(note).to_contain_text("version 2 of that form has no body-weight field")
                    expect(note).to_contain_text(animal)
                else:
                    expect(note).to_have_count(0)
                p.evaluate("h => { location.hash = h; }", "page=subject:" + animal)
                expect(p.locator(".wt-banner.wt-unmarked")).to_have_count(1 if name == "changed" else 0)
                if name == "changed":
                    opts = p.locator("#pg-sec-plot select option").all_inner_texts()
                    twice = [o for o in opts if o.startswith("Body weight")]
                    check(len(twice) >= 2 and len(set(twice)) == len(twice), "the plot's choices are %r" % opts)
                ctx.close()

            # the live page: the server's base, another one, none, and no data
            for base in (WIKI, OTHER, ""):
                api.update(status=200, body=json.dumps(dict(data, help_url=base.rstrip("/"))).encode("utf-8"))
                ctx, p = open_page(browser, "/live")
                p.locator("#live-status.ok").wait_for()
                if base:
                    links(p, base)
                    f1(ctx, p, url("dashboard", base))
                else:
                    check(p.locator("a.help-link:visible").count() == 0, "a help link shows with help_url ''")
                    check(p.locator("a.help-link[href]").count() == 0, "a help link has an address with help_url ''")
                    p.keyboard.press("?")
                    expect(p.locator("#modal-title")).to_have_text("Keyboard shortcuts")
                    check("F1" not in p.locator("#modal-body").inner_text(), "F1 is listed with help off")
                    p.keyboard.press("Escape")
                    n = len(ctx.pages)
                    p.keyboard.press("F1")
                    p.wait_for_timeout(500)
                    check(len(ctx.pages) == n, "F1 opened a page with help_url ''")
                ctx.close()
            for base in (WIKI, OTHER, ""):
                api.update(status=503, body=json.dumps({"error": "no", "help_url": base.rstrip("/")}).encode("utf-8"))
                ctx, p = open_page(browser, "/live")
                p.locator(".boot-card.err").wait_for()
                notice = p.locator('.boot-card a[data-help="dashboard.not-loading"]')
                if base:
                    expect(notice).to_have_attribute("href", url("dashboard.not-loading", base))
                else:
                    check(p.locator(".boot-card a").count() == 0, "the notice links help with help_url ''")
                ctx.close()
            browser.close()
        check(not errors, "a script error: %s" % "; ".join(errors[:3]))
    except Exception as e:
        print("check_dashboard_page: FAILED: %s: %s" % (type(e).__name__, " ".join(str(e).split())[:700]))
        sys.exit(1)
    finally:
        httpd.shutdown()
    print("check_dashboard_page: OK")


if __name__ == "__main__":
    main()

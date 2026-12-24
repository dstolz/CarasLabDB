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
beside its name; a project that is not locked has nothing. The Backups page and its line on the Overview: a good word
only for a backup task whose latest run ended ok in time; a failed or overdue
one is named and loses its word; details of another run are said to be; a set
with fewer rows is shown as that; what a detail file says is shown as text,
never as markup; without the status the line says so. Nothing leaves the
computer.

--page FILE and --live FILE serve FILE in place of the offline and the live
page (a negative control: the file before a change).

It needs Playwright (and `playwright install chromium`, or --channel). Prints
"check_dashboard_page: OK" and exits 0, or what failed and exits 1.
"""
import argparse
import json
import os
import re
import sys
import threading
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

    def open_page(browser, path):
        ctx = browser.new_context()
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

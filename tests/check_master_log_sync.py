#!/usr/bin/env python3
"""End-to-end check of tools/sync_master_log.py (check, sync, verify) against PostgreSQL.

Run against a database that has schema.sql and grants.sql applied, holds no
data and that this check may write to (it commits rows; a database of its own,
new each time), as a superuser (it creates throw-away logins):

    createdb lab_mlog
    psql -X -q -d lab_mlog -f design_docs/schema.sql -f design_docs/grants.sql
    PGDATABASE=lab_mlog python tests/check_master_log_sync.py

The log is synthetic (class Book: a few dozen gerbils), written in the shape
of the Sheets API's answer with every case the real one showed. Google is a
small HTTP server in this file: it checks the signature of the service
account's request with a key pair made here, hands out a token and serves the
log. No request leaves the computer. The tool runs as a process of its own, as
a user would run it; where a rule is the point, it is run once more with the
rule taken out (``patch``), and the check requires that the outcome is then
the wrong one.

Needs psycopg and cryptography. Exits non-zero with a message on the first
failure; prints ``check_master_log_sync: OK``.
"""
import base64
import copy
import csv
import datetime
import http.server
import json
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, "..", "tools")
TOOL = os.path.join(TOOLS, "sync_master_log.py")
sys.path.insert(0, TOOLS)

import psycopg  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa  # noqa: E402
from master_log import database as database_module  # noqa: E402
from master_log import google as google_module  # noqa: E402
from master_log import log as log_module  # noqa: E402
from master_log import snapshot as snapshot_module  # noqa: E402
from master_log.engine import event_id  # noqa: E402

TAG = uuid.uuid4().hex[:8]
SYNC, MEMBER, READER = "mlog_sync_" + TAG, "mlog_member_" + TAG, "mlog_reader_" + TAG
PASSWORD = "check-" + TAG
SHEET_ID = "synthetic-sheet-id-" + TAG
ACCOUNT = "reader-%s@example.iam.gserviceaccount.com" % TAG
TITLE = "Synthetic master log"
SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
N_ASSERTS = 0

conn = psycopg.connect(autocommit=True)
OWNER = (conn.info.user, os.environ.get("PGPASSWORD", ""))
TMP = tempfile.mkdtemp(prefix="check_master_log_")


def fail(msg):
    sys.exit("check_master_log_sync: " + msg)


def check(cond, msg):
    global N_ASSERTS
    N_ASSERTS += 1
    if not cond:
        fail(msg)


def q(sql, params=()):
    return conn.execute(sql, params).fetchall()


def q1(sql, params=()):
    row = conn.execute(sql, params).fetchone()
    return None if row is None else row[0]


def folder(name):
    path = os.path.join(TMP, name)
    os.makedirs(path, exist_ok=True)
    return path


# --------------------------------------------------------------------------- the synthetic log
ZERO = datetime.date(1899, 12, 30)
MON = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def text(value):
    v = {"stringValue": value}
    return {"userEnteredValue": v, "effectiveValue": v, "formattedValue": value}


def number(value, shown=None):
    v = {"numberValue": value}
    return {"userEnteredValue": v, "effectiveValue": v,
            "formattedValue": str(value) if shown is None else shown}


def day(iso, form="iso"):
    d = datetime.date.fromisoformat(iso)
    shown = {"iso": "%04d-%s-%02d" % (d.year, MON[d.month - 1], d.day),
             "us": "%d/%d/%d" % (d.month, d.day, d.year),
             "short": "%d/%d/%02d" % (d.month, d.day, d.year % 100)}[form]
    return number((d - ZERO).days, shown)


def formula(cell):
    """CELL as a formula gives it."""
    return dict(cell, userEnteredValue={"formulaValue": "=ARRAYFORMULA(...)"})


def spill(cell):
    """CELL as a formula in another cell fills it: a value, nothing entered."""
    return {k: v for k, v in cell.items() if k != "userEnteredValue"}


def error(shown):
    return {"userEnteredValue": {"formulaValue": "=VLOOKUP(...)"},
            "effectiveValue": {"errorValue": {"type": "N_A", "message": "not found"}},
            "formattedValue": shown}


LITTERS = (     # pair, number, born on, pups in the count, animals
    ("A", 1, "2024-03-02", 5, 5), ("A", 2, "2024-06-10", 4, 6), ("B", 1, "2024-07-01", 7, 5),
    ("B", 2, "2024-10-21", None, 6), ("A", 3, "2025-01-15", 6, 6), ("C", 1, "2025-02-03", 3, 3),
    ("C", 2, "2025-05-30", 4, 4), ("B", 3, "2025-08-11", 5, 0))


class Book:
    """The log as rows of {column number: cell}, with what it derives derived when asked."""

    def __init__(self):
        self.pairs = [["A", "BF-1", "BM-1", "2023-11-02", "2025-03-01", "from the vendor"],
                      ["B", "BF-2", "BM-2", "2024-02-14", None, None],
                      ["C", "BF-3", "BM-3", "2024-09-09", None, "quiet\npair"]]
        self.people = [["Ada Example", "Professor"], ["Ben Sample", "Student"],
                       ["Cleo Muster", "Technician"], ["Dan Space ", "Student"]]
        self.probes = [["Example 4x8 silicon", 32], ["Example tetrode", 4]]
        self.viruses = [["AAV9 Example-GFP [lot #1]"], ["AAV1 example mCherry (1:10)"], [None],
                        ["Rabies Example dG"]]                          # an empty cell is no row
        self.rigs = [["Booth 1"], ["Booth 2"]]
        self.protocols = [["P-TEST-01", "Hearing in gerbils", "First line\nsecond line",
                           "June 26, 2022", "June 26, 2025"],
                          ["P-TEST-02", "Hearing in gerbils, renewed", None, "June 27, 2025",
                           "June 27, 2028"]]
        self.projects = [["Tone detection", number(1)], ["Practice breaks ", number(2)],
                         ["Tract tracing", text("N/A")], ["Never used", number(3)]]
        self.litters = [{"pair": p, "id": "LITTER-ID-%d" % i, "number": n, "born": b, "pups": c,
                         "wean": (datetime.date.fromisoformat(b)
                                  + datetime.timedelta(days=30)).isoformat(),
                         "claimed": None, "notes": None}
                        for i, (p, n, b, c, _a) in enumerate(LITTERS, 1)]
        self.litters[1]["claimed"] = "Ben Sample"
        self.litters[7]["claimed"] = "Dan Space "               # a name ending in a space
        self.litters[2]["notes"] = "two fostered "
        self.animals = []
        for litter, (*_rest, animals) in zip(self.litters, LITTERS):
            for _ in range(animals):
                n = len(self.animals) + 1
                self.animals.append({
                    "id": "SUBJ-ID-%d" % n, "litter": litter["id"], "sex": "FM"[n % 2],
                    "marking": ("Left", "Right", "None", None)[n % 4],
                    "protocol": "P-TEST-02" if n > 25 else "P-TEST-01",
                    "member": ("Ada Example", None, "Ben Sample ")[n % 3],
                    "project": ("Tone detection", None, "Tract tracing")[n % 3],
                    "died": None, "form": "iso", "manner": None, "box": None, "housed": None,
                    "notes": None})
        a = self.animal
        for n in range(1, 13):
            a(n).update(died="2025-01-%02d" % n, manner="Perfusion", box="Box #%d" % n)
        a(3).update(form="us")                                  # the other date format
        a(4).update(died="2025-08-11", form="short")            # a two-digit year
        a(5).update(manner=None)                                # a death without a manner
        a(6).update(project="Practice breaks ")                 # a title ending in a space
        a(7).update(project="Practice breaks ", housed=number(208))
        a(8).update(protocol="Protocol Number")                 # the header's own text
        a(9).update(housed="   ")                               # a cell of blanks
        a(10).update(notes="caf\u00e9 au lait coat ")           # not ASCII, a trailing space
        a(11).update(notes="line one\nline two\r\nline three")
        a(12).update(protocol=None, project="Unlisted pilot")   # not in the Experiments tab
        a(13).update(housed="208-211, 5")
        self.frozen = True
        self.headers = {tab: [h for h, _f, _r in columns]
                        for tab, columns in log_module.COLUMNS.items()}
        self.extra = {}                                         # (tab, row, column) -> cell

    def animal(self, n):
        return next(x for x in self.animals if x["id"] == "SUBJ-ID-%d" % n)

    def litter(self, n):
        return next(x for x in self.litters if x["id"] == "LITTER-ID-%d" % n)

    def tabs(self):
        def t(value):
            return None if value is None else value if isinstance(value, dict) else text(value)

        def d(value, form="iso"):
            return None if value is None else value if isinstance(value, dict) else day(value, form)

        def derived(cells):
            """The first of a column is the formula; it fills the others."""
            seen = False
            for cell in cells:
                if cell is None:
                    yield None
                else:
                    yield spill(cell) if seen else formula(cell)
                    seen = True

        def ids(values):
            return [t(v) for v in values] if self.frozen else list(derived(t(v) for v in values))

        litters = {x["id"]: x for x in self.litters}
        pairs = {p[0]: p for p in self.pairs}
        out = {}
        of = [litters.get(a["litter"]) for a in self.animals]
        columns = [
            ids(a["id"] for a in self.animals),
            [t(a["litter"]) for a in self.animals],
            derived(t(x["pair"]) if x else error("#N/A") for x in of),
            derived(number(x["number"]) if x else error("#N/A") for x in of),
            derived(d(x["born"]) if x else error("#N/A") for x in of),
            [t(a["sex"]) for a in self.animals], [t(a["marking"]) for a in self.animals],
            [t(a["protocol"]) for a in self.animals], [t(a["member"]) for a in self.animals],
            [t(a["project"]) for a in self.animals],
            derived(number(1) if a["project"] else None for a in self.animals),
            derived(number(1098, "1,098") for _a in self.animals),
            [d(a["died"], a["form"]) for a in self.animals],
            [t(a["manner"]) for a in self.animals], [t(a["box"]) for a in self.animals],
            [t(a["housed"]) for a in self.animals], [t(a["notes"]) for a in self.animals]]
        out[log_module.ANIMALS] = list(zip(*map(list, columns)))
        columns = [
            [t(x["pair"]) for x in self.litters], ids(x["id"] for x in self.litters),
            derived(t(pairs[x["pair"]][1]) for x in self.litters),
            derived(t(pairs[x["pair"]][2]) for x in self.litters),
            derived(number(x["number"]) for x in self.litters),
            [d(x["born"], "us") for x in self.litters],
            derived(number(12) for _x in self.litters),
            [None if x["pups"] is None else t(str(x["pups"])) for x in self.litters],
            [d(x["wean"], "us") for x in self.litters], [t(x["claimed"]) for x in self.litters],
            [t(x["notes"]) for x in self.litters]]
        out[log_module.LITTERS] = list(zip(*map(list, columns)))
        out[log_module.PAIRS] = list(zip(
            [t(p[0]) for p in self.pairs], ids(p[1] for p in self.pairs),
            ids(p[2] for p in self.pairs), [d(p[3]) for p in self.pairs],
            [d(p[4]) for p in self.pairs], [t(p[5]) for p in self.pairs]))
        out[log_module.PROTOCOLS] = [[t(c) for c in p] for p in self.protocols]
        out[log_module.PEOPLE] = [[t(c) for c in p] for p in self.people]
        out[log_module.PROBES] = [[t(n), number(c)] for n, c in self.probes]
        out[log_module.VIRUSES] = [[t(n)] for n, in self.viruses]
        out[log_module.RIGS] = [[t(n)] for n, in self.rigs]
        out[log_module.PROJECTS] = [[t(n), c] for n, c in self.projects]
        return out

    def response(self):
        """The bytes of the Sheets API's answer."""
        sheets = []
        for tab, rows in self.tabs().items():
            grid = [[None if h is None else text(h) for h in self.headers[tab]]]
            grid += [list(row) for row in rows]
            for (where, r, c), cell in self.extra.items():
                if where == tab:
                    while len(grid) < r:
                        grid.append([])
                    grid[r - 1] += [None] * (c + 1 - len(grid[r - 1]))
                    grid[r - 1][c] = cell
            sheets.append({"properties": {"title": tab}, "data": [{"rowData": [
                {"values": [cell or {} for cell in row]} for row in grid]}]})
        return json.dumps({"properties": {"title": TITLE}, "sheets": sheets}).encode("utf-8")

    def copy(self):
        return copy.deepcopy(self)


# --------------------------------------------------------------------------- the stand-in for Google
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


# What Google answers, as the real service was seen to (a made-up account and id,
# no credentials) or, where only a real account can get the answer, as Google's
# error format has it (marked "documented").
def token_error(error, said):
    return {"error": error, "error_description": said}


def api_error(code, status, message, reason=None):
    error = {"code": code, "message": message, "status": status}
    if reason:
        error["details"] = [{"@type": "type.googleapis.com/google.rpc.ErrorInfo",
                             "reason": reason, "domain": "googleapis.com",
                             "metadata": {"service": "sheets.googleapis.com"}}]
    return {"error": error}


TIMEFRAME = ("Invalid JWT: Token must be a short-lived token (60 minutes) and in a reasonable "
             "timeframe. Check your iat and exp values in the JWT claim.")           # documented
TOKEN_ANSWERS = {   # mode -> (status, body)
    "account-unknown": (400, token_error("invalid_grant", "Invalid grant: account not found")),
    "bad-signature": (400, token_error("invalid_grant", "Invalid JWT Signature.")),  # documented
    "clock": (400, token_error("invalid_grant", TIMEFRAME)),                         # documented
    "clock-unsaid": (400, token_error("invalid_grant", "Invalid JWT")),
    "other-grant": (400, token_error("invalid_scope", "Invalid OAuth scope")),
    "token-shape": (200, {"expires_in": 3599, "token_type": "Bearer"}),
}
GET_ANSWERS = {
    "401": (401, api_error(401, "UNAUTHENTICATED", "Request had invalid authentication "
                           "credentials. Expected OAuth 2 access token.")),
    "not-shared": (403, api_error(403, "PERMISSION_DENIED",
                                  "The caller does not have permission")),           # documented
    "api-disabled": (403, api_error(403, "PERMISSION_DENIED",                        # documented
                                    "Google Sheets API has not been used in project 000000000000 "
                                    "before or it is disabled.", "SERVICE_DISABLED")),
    "denied-other": (403, api_error(403, "PERMISSION_DENIED", "Permission denied on the service.",
                                    "ACCESS_DENIED")),
    "404": (404, api_error(404, "NOT_FOUND", "Requested entity was not found.")),    # documented
    "400": (400, api_error(400, "INVALID_ARGUMENT", "Unable to parse range: 'Electrodes'")),
    "429": (429, api_error(429, "RESOURCE_EXHAUSTED", "Quota exceeded.",             # documented
                           "RATE_LIMIT_EXCEEDED")),
    "503": (503, api_error(503, "UNAVAILABLE", "The service is currently unavailable.")),
}
OFF = 3600          # seconds the stand-in's Date is away in the modes of a wrong clock


class Google(http.server.BaseHTTPRequestHandler):
    """The token endpoint and spreadsheets.get, as far as the tool uses them."""
    protocol_version = "HTTP/1.1"
    mode = "ok"
    body = b""
    requests = []                    # (method, path, query as a list of pairs)
    problems = []
    token = "token-" + TAG

    def log_message(self, *_args):
        pass

    def date_time_string(self, timestamp=None):
        if Google.mode.startswith("clock"):
            timestamp = time.time() + OFF
        return super().date_time_string(timestamp)

    def answer(self, code, body, claimed=None, headers=(),
               kind="application/json; charset=UTF-8"):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body) if claimed is None else claimed))
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def say(self, code, doc, headers=()):
        self.answer(code, json.dumps(doc).encode(), headers=headers)

    def do_POST(self):
        sent = self.rfile.read(int(self.headers["Content-Length"]))
        Google.requests.append(("POST", self.path, []))
        form = dict(urllib.parse.parse_qsl(sent.decode("ascii")))
        try:
            head, claims, signature = form["assertion"].split(".")

            def part(x):
                return base64.urlsafe_b64decode(x + "=" * (-len(x) % 4))
            KEY.public_key().verify(part(signature), ("%s.%s" % (head, claims)).encode(),
                                    padding.PKCS1v15(), hashes.SHA256())
            head, claims = json.loads(part(head)), json.loads(part(claims))
            now = time.time()
            for what, ok in (
                    ("grant type", form["grant_type"]
                     == "urn:ietf:params:oauth:grant-type:jwt-bearer"),
                    ("algorithm", head == {"alg": "RS256", "typ": "JWT"}),
                    ("scope", claims["scope"] == SCOPE), ("issuer", claims["iss"] == ACCOUNT),
                    ("audience", claims["aud"].endswith("/token")
                     and claims["aud"].startswith("http://127.0.0.1:")),
                    ("times", abs(claims["iat"] - now) < 60
                     and claims["exp"] - claims["iat"] <= 3600),
                    ("claims", set(claims) == {"iss", "scope", "aud", "iat", "exp"})):
                if not ok:
                    Google.problems.append("the token request's %s: %s %s" % (what, head, claims))
        except Exception as exc:
            Google.problems.append("the token request cannot be verified: %r" % exc)
        if Google.mode in TOKEN_ANSWERS:
            self.say(*TOKEN_ANSWERS[Google.mode])
        elif Google.mode == "token-html":
            self.answer(200, b"<html>Sign in to the network</html>", kind="text/html")
        else:
            self.say(200, {"access_token": self.token, "expires_in": 3599,
                           "token_type": "Bearer"})

    def do_GET(self):
        parts = urllib.parse.urlsplit(self.path)
        Google.requests.append(("GET", parts.path, urllib.parse.parse_qsl(parts.query)))
        if self.headers.get("Authorization") != "Bearer " + self.token:
            Google.problems.append("a GET without the token")
        if Google.mode in GET_ANSWERS:
            self.say(*GET_ANSWERS[Google.mode])
        elif Google.mode in ("once-503", "once-429"):
            code, doc = GET_ANSWERS[Google.mode[5:]]
            Google.mode = "ok"
            self.say(code, doc, headers=[("Retry-After", "7")] if code == 429 else [])
        elif Google.mode == "cut":                  # the connection ends before the answer does
            self.answer(200, self.body[:len(self.body) // 2], claimed=len(self.body))
        elif Google.mode == "cut-json":             # a whole answer of half a document
            self.answer(200, self.body[:len(self.body) // 2])
        elif Google.mode == "proxy-403":
            self.answer(403, b"<html>Blocked by the network's filter</html>", kind="text/html")
        elif Google.mode == "slow":
            time.sleep(3)
            self.answer(200, self.body)
        elif Google.mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:9/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.answer(200, self.body)

    def do_PUT(self):
        Google.requests.append((self.command, self.path, []))
        self.say(405, api_error(405, "UNIMPLEMENTED", "no"))

    do_DELETE = do_PATCH = do_HEAD = do_PUT


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Google)
server.daemon_threads = True
server.handle_error = lambda *_args: None     # a client that gave up waiting
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d" % server.server_address[1]
KEY_FILE = os.path.join(TMP, "key.json")
with open(KEY_FILE, "w", encoding="utf-8") as _out:
    json.dump({"type": "service_account", "client_email": ACCOUNT, "private_key":
               KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                 serialization.NoEncryption()).decode("ascii"),
               "token_uri": "https://example.invalid/never-used"}, _out)


# --------------------------------------------------------------------------- running the tool
class Ran:
    def __init__(self, code, out, report_dir):
        self.code, self.out = code, out
        names = sorted(n for n in os.listdir(report_dir) if n.endswith(".csv"))
        self.csv = os.path.join(report_dir, names[-1]) if names else None
        self.rows = []
        if self.csv:
            with open(self.csv, encoding="utf-8", newline="") as src:
                self.rows = list(csv.DictReader(src))
            with open(self.csv[:-4] + ".txt", encoding="utf-8") as src:
                self.text = src.read()

    def of(self, outcome, kind=None, key=None, column=None):
        return [r for r in self.rows if r["outcome"] == outcome and kind in (None, r["kind"])
                and key in (None, r["key"]) and column in (None, r["column"])]

    def count(self):
        out = {}
        for r in self.rows:
            out[r["outcome"]] = out.get(r["outcome"], 0) + 1
        return out


RUNS = 0


def tool(command, *args, login=SYNC, env=None, patch=None, reports=None, may_say=()):
    """Run the tool as LOGIN; PATCH is Python run before its main()."""
    global RUNS
    RUNS += 1
    reports = reports or folder("report-%d" % RUNS)
    full = dict(os.environ, PGUSER=login, PGPASSWORD=PASSWORD, PYTHONIOENCODING="utf-8")
    for name in ("GOOGLE_APPLICATION_CREDENTIALS", "CARASLABDB_MASTER_LOG_ID"):
        full.pop(name, None)
    full.update(CARASLABDB_TEST_GOOGLE_TOKEN_URL=BASE + "/token",
                CARASLABDB_TEST_GOOGLE_SHEETS_URL=BASE)
    full.update(env or {})
    argv = [command, *map(str, args), "--report-dir", reports]
    if patch is None:
        cmd = [sys.executable, TOOL, *argv]
    else:
        cmd = [sys.executable, "-c",
               "import sys; sys.path.insert(0, %r); import sync_master_log as tool\n"
               "from master_log import database, engine, google, log\n%s\n"
               "sys.exit(tool.main(%r))" % (TOOLS, patch, argv)]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=full,
                          stdin=subprocess.DEVNULL, timeout=600)
    out = proc.stdout + proc.stderr
    check("Traceback" not in out, "%s ended with a traceback:\n%s" % (argv, out))
    for secret in (SHEET_ID, ACCOUNT, Google.token, "PRIVATE KEY"):
        check(secret in may_say or secret not in out, "%s says %s:\n%s" % (command, secret, out))
    return Ran(proc.returncode, out, reports)


def saved(book, read_at=None):
    """The path of a snapshot of BOOK, read now."""
    return snapshot_module.save(folder("snapshots"), book.response(),
                                read_at or datetime.datetime.now(datetime.timezone.utc))


def sync(book, *args, **more):
    return tool("sync", "--from-snapshot", saved(book), *args, **more)


LAB_TABLES = [r[0] for r in q("SELECT c.relname FROM pg_class c WHERE c.relkind = 'r' "
                              "AND c.relnamespace = 'lab'::regnamespace ORDER BY 1")]


def contents(sequences=False):
    """Row count and digest of every table of schema lab (and the last value of its sequences)."""
    out = {t: q("SELECT count(*), md5(coalesce(string_agg(x::text, E'\\n' ORDER BY x::text), '')) "
                "FROM lab.%s x" % t)[0] for t in LAB_TABLES}
    if sequences:
        out.update(q("SELECT sequencename, last_value FROM pg_sequences "
                     "WHERE schemaname = 'lab'"))
    return out


def differs(a, b):
    return sorted(t for t in a if a[t] != b[t])


def unwritten(before, what):
    check(contents(True) == before, "%s wrote to %s" % (what, differs(before, contents(True))))


def as_member(sql, params=(), login=MEMBER):
    with psycopg.connect(user=login, password=PASSWORD, autocommit=True) as c:
        cur = c.execute(sql, params)
        return cur.fetchone() if cur.description else None


def enter_in(where):
    """The owner's change of the switch."""
    q("UPDATE lab.colony_entry SET entered_in = %s RETURNING 1", (where,))


def before_it(sql, params=()):
    """A colony fact MEMBER wrote while the database took colony records: refused with the
    database's reason in the transition, so written with the switch open for it."""
    try:
        as_member(sql, params)
    except psycopg.Error as exc:
        check(exc.sqlstate == "CLB11" and str(exc).startswith(
            "colony records are entered in the master log until cut-over: "),
            "a member's colony write was refused for another reason: %s" % exc)
    else:
        fail("a member wrote a colony fact in the transition: %s" % sql)
    enter_in("database")
    as_member(sql, params)
    enter_in("master_log")


def one(rows, what):
    check(len(rows) == 1, "%s: %d line(s) in the report: %s" % (what, len(rows), rows))
    return rows[0]


# --------------------------------------------------------------------------- the checks
def reading_google(book):
    """The scope, the requests, the snapshot and its file; every failure exit 2, nothing kept."""
    Google.body = book.response()
    shots = folder("live")
    empty = contents(True)
    live = ("--credentials", KEY_FILE, "--spreadsheet-id", SHEET_ID, "--snapshot-dir", shots)
    ran = tool("check", *live)          # 1: what the database will refuse is known by a read
    check(ran.code == 1, "check of the live Sheet: exit %d\n%s" % (ran.code, ran.out))
    check([r[:2] for r in Google.requests] == [
        ("POST", "/token"), ("GET", "/v4/spreadsheets/" + SHEET_ID)],
        "the requests made: %s" % Google.requests)
    query = Google.requests[1][2]
    check([v for k, v in query if k == "ranges"] == ["'%s'" % t for t in log_module.TABS]
          and {k for k, _v in query} == {"ranges", "fields"}, "the query is %s" % query)
    names = os.listdir(shots)
    check(len(names) == 1 and SHEET_ID not in names[0] and names[0].startswith("master_log_"),
          "the snapshot folder has %s" % names)
    path = os.path.join(shots, names[0])
    with open(path, "rb") as src:
        data = src.read()
    check(Google.body in data and SHEET_ID.encode() not in data and ACCOUNT.encode() not in data,
          "the snapshot is not the answer as given")
    if os.name != "nt":
        check(stat.S_IMODE(os.stat(path).st_mode) == 0o600, "others may read the snapshot")
    check(snapshot_module.load(path).sha256 in ran.out, "the snapshot's SHA-256 is not said")

    # The environment gives the key and the id as well; a 503 is asked again.
    del Google.requests[:]
    Google.mode = "once-503"
    fast = "google.RETRY_AFTER = (0, 0)"
    ran = tool("check", "--snapshot-dir", shots, patch=fast, env={
        "GOOGLE_APPLICATION_CREDENTIALS": KEY_FILE, "CARASLABDB_MASTER_LOG_ID": SHEET_ID})
    check(ran.code == 1 and [r[0] for r in Google.requests] == ["POST", "GET", "GET"],
          "after a 503: exit %d, %s" % (ran.code, Google.requests))

    states = folder("status")
    log_file = os.path.join(TMP, "sync.log")
    for mode, said in (("cut", "in part only"), ("cut-json", "not complete JSON"),
                       ("redirect", "HTTP 302")):
        Google.mode = mode
        ran = tool("sync", *live, "--status-dir", states, "--log-file", log_file, patch=fast)
        check(ran.code == 2 and said in ran.out and not ran.rows,
              "Google answering %s: exit %d, %s" % (mode, ran.code, ran.out))
        doc = json.load(open(os.path.join(states, "master_log_sync.json"), encoding="utf-8"))
        check(doc["exit_code"] == 2 and said in doc["summary"], "%s: status %s" % (mode, doc))
    Google.mode = "ok"
    for args, said in (
            (("--credentials", os.path.join(TMP, "no-such.json"), *live[2:]), "cannot be read"),
            (("--credentials", saved(book), *live[2:]), "not a service account's key"),
            ((*live[:3], "not an id", *live[4:]), "spreadsheet id is not one"),
            (live[:4], "--snapshot-dir"), ((*live, "--from-snapshot", path), "goes with none"),
            (("--from-snapshot", KEY_FILE), "is not a snapshot"), (("--bogus",), "unrecognized")):
        ran = tool("sync", *args, "--status-dir", states)
        check(ran.code == 2 and said in ran.out, "%s: exit %d, %s" % (args, ran.code, ran.out))
    ran = tool("sync", *live, env={"CARASLABDB_TEST_GOOGLE_SHEETS_URL": "https://example.com"})
    check(ran.code == 2 and "for the tests" in ran.out, "another address was taken: " + ran.out)
    unwritten(empty, "a read that failed")
    check(not Google.problems, "Google saw: %s" % Google.problems)
    check({r[0] for r in Google.requests} == {"POST", "GET"}
          and {r[1] for r in Google.requests} == {"/token", "/v4/spreadsheets/" + SHEET_ID},
          "other requests were made: %s" % Google.requests)
    said = open(log_file, encoding="utf-8").read() + open(
        os.path.join(states, "master_log_sync.json"), encoding="utf-8").read()
    check(SHEET_ID not in said and ACCOUNT not in said and said.count("\n") > 3,
          "the log or the status file names the Sheet: " + said)
    return live


def aged(path, days):
    """Set the file's modification time DAYS before now: the clock of the pruning."""
    then = time.time() - days * 86400
    os.utime(path, (then, then))


def kept_snapshots(book):
    """One copy of an answer however often it is read; the old ones pruned, never the
    newest nor one a report names."""
    empty = contents(True)
    shots = folder("kept")
    live = ("--credentials", KEY_FILE, "--spreadsheet-id", SHEET_ID, "--snapshot-dir", shots)
    other = book.copy()
    other.animal(1)["notes"] = "another answer"

    def read(b, *args, **more):
        Google.body = b.response()
        ran = tool("check", *live, *args, **more)
        check(ran.code == 1, "a live check: exit %d\n%s" % (ran.code, ran.out))
        return ran

    def files():
        return sorted(os.listdir(shots))

    log_file = os.path.join(TMP, "kept.log")
    read(book, "--log-file", log_file)
    first = files()
    path = os.path.join(shots, first[0])
    original = snapshot_module.load(path)
    aged(path, 40)
    ran = read(book, "--log-file", log_file)
    check(files() == first and time.time() - os.path.getmtime(path) < 3600,
          "the same answer was saved again, or its file's age was not reset: %s" % files())
    check(all(r["snapshot"] == original.sha256 for r in ran.rows)
          and "byte for byte that of the read at %s" % original.read_at.isoformat() in ran.text
          and "Snapshot %s\n" % path in ran.text
          and "unchanged since " + first[0] in open(log_file, encoding="utf-8").read(),
          "the run does not say which snapshot it equals:\n%s" % ran.text[:600])
    read(other)
    check(len(files()) == 2, "a changed answer was not saved: %s" % files())
    read(book)                       # the first answer again: not the newest, so saved
    check(len(files()) == 3, "an answer that came back: %s" % files())
    verified = tool("verify", "--from-snapshot", path)
    check(verified.code == 1 and verified.rows, "verify on a kept snapshot: " + verified.out)

    # Pruning: by the age of the file, which a test sets.
    for name in files():
        os.remove(os.path.join(shots, name))

    def old(days, note):
        b = book.copy()
        b.animal(1)["notes"] = note
        when = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
        p = snapshot_module.save(shots, b.response(), when)
        aged(p, days)
        return p

    gone, recent, named_new, named_old, by_name = (
        old(200, "gone"), old(80, "recent"), old(150, "named"), old(149, "named long ago"),
        old(148, "named by its name"))
    reports = folder("reports-kept")
    for stamp, ext, said, days in (
            ("1", "csv", snapshot_module.load(named_new).sha256, 3),
            ("2", "txt", "SHA-256 " + snapshot_module.load(named_old).sha256, 120),
            ("3", "txt", "Snapshot %s\n" % by_name, 10)):
        report_path = os.path.join(reports, "2026010%sT000000_000000Z_master_log_sync.%s"
                                   % (stamp, ext))
        with open(report_path, "w", encoding="utf-8") as out:
            out.write(said)
        aged(report_path, days)
    part = os.path.join(shots, "master_log_20260101T000000_000000Z.123.tmp")
    open(part, "w").close()
    aged(part, 2)
    foreign = os.path.join(shots, "notes.txt")
    open(foreign, "w").close()
    aged(foreign, 500)
    ran = read(other, "--keep-snapshots", "0", reports=reports)
    check(os.path.exists(gone) and os.path.exists(part), "0 keeps everything: %s" % files())
    newest_before = os.path.join(shots, [n for n in files() if n.endswith("Z.json")][-1])
    ran = read(other, reports=reports)                        # the default, 90 days
    left = {os.path.join(shots, n) for n in files()}
    check(left == {recent, named_new, by_name, newest_before, foreign},
          "pruned to %s\n%s" % (sorted(left), ran.out))
    # Never the newest, whatever its age, nor the file the run was made from.
    for p in (recent, newest_before):
        aged(p, 400)
    n, problems = snapshot_module.prune(shots, 1, named_new, now=time.time())
    check(n == 2 and not problems and os.path.exists(newest_before) and os.path.exists(named_new)
          and not os.path.exists(recent), "the newest and the run's own: %s" % files())
    ran = tool("check", "--from-snapshot", named_new)
    check(ran.code == 1 and ran.rows, "a kept snapshot cannot be run from: " + ran.out)
    ran = tool("check", "--from-snapshot", named_new, "--keep-snapshots", "3")
    check(ran.code == 2 and "goes with none of" in ran.out, "pruning without a folder: " + ran.out)
    ran = tool("check", *live, "--keep-snapshots", "-1")
    check(ran.code == 2 and "0 or more" in ran.out, "a negative number of days: " + ran.out)

    # A file that cannot be removed, or a report that cannot be read: said, the exit the same.
    stuck = old(200, "stuck")
    log_file = os.path.join(TMP, "stuck.log")
    ran = read(other, "--log-file", log_file, patch=(
        "import os\nreal = os.remove\n"
        "def no(p):\n"
        "    if p.endswith('.json'):\n"
        "        raise PermissionError(13, 'Permission denied')\n"
        "    real(p)\n"
        "os.remove = no"))
    said = "%s could not be removed (Permission denied)" % os.path.basename(stuck)
    check(os.path.exists(stuck) and said in ran.out
          and "NOTE old snapshots: " + said in open(log_file, encoding="utf-8").read(),
          "a file that cannot be removed: %s" % ran.out)
    os.mkdir(os.path.join(reports, "20200101T000000_000000Z_master_log_sync.csv"))
    ran = read(other, reports=reports)
    check(os.path.exists(stuck) and "no snapshot was removed, because a report could not be read"
          in ran.out, "an unreadable report: %s" % ran.out)
    read(other)
    check(not os.path.exists(stuck), "the next run removes it: %s" % files())
    unwritten(empty, "reading and pruning")
    check(not Google.problems, "Google saw: %s" % Google.problems)


def read_again(book):
    """An unchanged answer is judged as read now, not when its file was saved."""
    shots = folder("kept-again")
    first, second = book.copy(), book.copy()
    first.animal(14)["notes"], second.animal(14)["notes"] = "as read first", "as read second"
    Google.body = first.response()
    live = ("--credentials", KEY_FILE, "--spreadsheet-id", SHEET_ID, "--snapshot-dir", shots)
    tool("check", *live)
    ran = sync(second)
    check(ran.of("changed", "animal", "SUBJ-ID-14", "Notes"), "the second note: " + ran.text)
    control = tool("sync", "--dry-run", *live, patch=(
        "import dataclasses\nreal = dataclasses.replace\n"
        "tool.dataclasses.replace = lambda s, **k: real(s, first_read_at=k['first_read_at'])"))
    check(not control.of("changed", "animal", "SUBJ-ID-14", "Notes"),
          "with the file's own time the outcome is the same, so this proves nothing: "
          + control.text)
    ran = tool("sync", *live)
    check(ran.of("changed", "animal", "SUBJ-ID-14", "Notes") and len(os.listdir(shots)) == 1
          and q1("SELECT notes FROM lab.subject WHERE subject_id = 'SUBJ-ID-14'")
          == "as read first", "the first answer, read again: %s" % ran.text)


def key_file(name, **change):
    """A copy of the key file with members changed (None: taken out), or TEXT as it is."""
    path = os.path.join(TMP, name)
    with open(KEY_FILE, encoding="utf-8") as src:
        doc = json.load(src)
    text = change.pop("text", None)
    for member, value in change.items():
        doc.pop(member, None) if value is None else doc.__setitem__(member, value)
    with open(path, "w", encoding="utf-8") as out:
        out.write(json.dumps(doc) if text is None else text)
    return path


def first_connection(book):
    """Each failure a first run can meet: one sentence, what is wrong and what to do, told
    apart by what is answered. Exit 2, nothing kept, nothing secret said."""
    Google.body = book.response()
    empty = contents(True)
    shots = folder("first")
    log_file = os.path.join(TMP, "first.log")
    said_all = {}

    def live(key=KEY_FILE):
        return ("--credentials", key, "--spreadsheet-id", SHEET_ID, "--snapshot-dir", shots,
                "--log-file", log_file)

    def fails(what, said, args=None, **more):
        ran = tool("check", *(args or live()), **more)
        lines = [line for line in ran.out.splitlines() if ": ERROR: " in line]
        check(ran.code == 2 and len(lines) == 1 and said in lines[0] and not ran.rows,
              "%s: exit %d, %s" % (what, ran.code, ran.out))
        said_all[what] = lines[0]
        return ran

    fast = "google.RETRY_AFTER = (0, 0)\ngoogle.time.sleep = lambda s: None"
    for mode, said in (
            ("account-unknown", "does not know the service account of the key file"),
            ("bad-signature", "refuses the key file's signature: that key was deleted"),
            ("clock", "the clock of this computer is off by 60 minutes, so Google refuses"),
            ("clock-unsaid", "the clock of this computer is off by 60 minutes"),
            ("other-grant", "(invalid_scope, Invalid OAuth scope) (HTTP 400)"),
            ("token-shape", "without the member access_token"),
            ("token-html", "without the member access_token"),
            ("401", "did not accept the token it had just given"),
            ("not-shared", "the Sheet is not shared with the service account: in the Sheet, Share, "
                           "add the account's address (client_email in the key file) as Viewer"),
            ("api-disabled", "the Google Sheets API is not enabled in the service account's "
                             "project: enable it"),
            ("denied-other", "(PERMISSION_DENIED, ACCESS_DENIED, Permission denied on the "
                             "service.) (HTTP 403)"),
            ("404", "there is no spreadsheet of that id"),
            ("400", "the spreadsheet has no tab 'Electrodes': it was renamed or removed"),
            ("429", "Google's limit of requests was reached"),
            ("503", "Google's service failed and went on failing"),
            ("proxy-403", "does not answer as Google does, such as a proxy or a firewall")):
        Google.mode = mode
        del Google.requests[:]
        fails(mode, said, patch=fast)
        check(len([r for r in Google.requests if r[0] == "GET"]) == (
            0 if mode in TOKEN_ANSWERS or mode == "token-html" else
            3 if mode in ("429", "503") else 1), "%s: %s" % (mode, Google.requests))
    check(len({line.split(": ERROR: ")[1] for line in said_all.values()}) >= len(said_all) - 2,
          "failures that are not told apart: %s" % said_all)
    # The clock is named only when the answer's Date says so or the answer does.
    Google.mode = "account-unknown"
    check("clock" not in fails("no clock", "does not know").out, "a clock guessed")

    # The account's address: to a terminal, never to the log or a file the output goes to.
    Google.mode = "not-shared"
    ran = fails("a terminal", "as Viewer (HTTP 403); the address is " + ACCOUNT,
                patch="import sys\nsys.stderr.isatty = lambda: True", may_say=(ACCOUNT,))
    check(ACCOUNT in ran.out and ACCOUNT not in open(log_file, encoding="utf-8").read(),
          "the address in the log")

    # Retry-After is waited for, never longer than the tool's own limit.
    Google.mode = "once-429"
    ran = tool("check", *live(), patch="google.time.sleep = lambda s: print('waited', s)")
    check(ran.code == 1 and "waited 7\n" in ran.out, "Retry-After: %s" % ran.out)
    Google.mode = "once-503"
    ran = tool("check", *live(), patch="google.time.sleep = lambda s: print('waited', s)")
    check(ran.code == 1 and "waited 2\n" in ran.out, "without Retry-After: %s" % ran.out)
    for name in os.listdir(shots):
        os.remove(os.path.join(shots, name))

    # No answer at all.
    Google.mode = "slow"
    fails("timeout", "did not answer in 1 seconds: check the network",
          patch=fast + "\ngoogle.TIMEOUT = 1")
    Google.mode = "ok"
    fails("nothing listens", "127.0.0.1 cannot be reached",
          patch=fast, env={"CARASLABDB_TEST_GOOGLE_TOKEN_URL": "http://127.0.0.1:9/token"})
    check(not os.listdir(shots), "a failed read left a snapshot")

    # The key file, before anything is sent.
    del Google.requests[:]
    ec_key = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode("ascii")
    for what, path, said in (
            ("no file", os.path.join(TMP, "none.json"), "the key file cannot be read"),
            ("not JSON", key_file("k1", text="{"), "the key file is not JSON"),
            ("a user's", key_file("k2", type="authorized_user"), "but of type authorized_user"),
            ("an OAuth client", key_file("k3", text='{"installed": {}}'),
             "but of type OAuth client"),
            ("no type", key_file("k4", type=None), "it has no type service_account"),
            ("no private key", key_file("k5", private_key=None), "it has no private_key"),
            ("no address", key_file("k6", client_email=""), "it has no client_email"),
            ("a torn key", key_file("k7", private_key="-----BEGIN"), "private key in the key file "
                                                                     "cannot be read"),
            ("not RSA", key_file("k8", private_key=ec_key), "is not an RSA key")):
        fails(what, said, live(path))
    check(not Google.requests, "a bad key file was used: %s" % Google.requests)

    # An answer of another shape names the member.
    good = json.loads(book.response())
    for what, change, said in (
            ("no sheets", lambda d: d.pop("sheets"), "there is no member sheets"),
            ("no title", lambda d: d["properties"].pop("title"),
             "there is no member properties.title"),
            ("sheets no list", lambda d: d.update(sheets={}), "the member sheets is not a list"),
            ("a tab without a title", lambda d: d["sheets"][2]["properties"].pop("title"),
             "there is no member sheets[2].properties.title"),
            ("a text that is none", lambda d: d["sheets"][0]["data"][0]["rowData"][1]["values"][0]
             .update(formattedValue=True), "formattedValue of A2 of tab Master Animal Log is no text"),
            ("a value of two", lambda d: d["sheets"][0]["data"][0]["rowData"][1]["values"][0]
             .update(effectiveValue={"a": 1, "b": 2}), "a value of A2 of tab")):
        doc = copy.deepcopy(good)
        change(doc)
        Google.body = json.dumps(doc).encode()
        fails(what, said)
    for name in os.listdir(shots):
        os.remove(os.path.join(shots, name))
    Google.body = book.response()

    # What no stand-in connection can show: the kinds of network error.
    real = google_module.urllib.request.getproxies
    google_module.urllib.request.getproxies = lambda: {"https": "http://user:secret@proxy:1"}
    try:
        for error, said in (
                (socket.gaierror(-2, "Name or service not known"), "cannot be resolved"),
                (ssl.SSLCertVerificationError(1, "bad certificate"), "is not trusted"),
                (ssl.SSLError(1, "wrong version number"), "the TLS connection to"),
                (OSError("Tunnel connection failed: 407 Proxy Authentication Required"),
                 "the proxy did not let the connection"),
                (TimeoutError("timed out"), "did not answer through the proxy"),
                (ConnectionRefusedError(111, "Connection refused"), "cannot be reached through")):
            if isinstance(error, ssl.SSLCertVerificationError):
                error.verify_message = "unable to get local issuer certificate"
            text = google_module._network("token", google_module.TOKEN_URL,
                                          urllib.error.URLError(error))
            check(said in text and "secret" not in text and "oauth2.googleapis.com" in text,
                  "%r: %s" % (error, text))
    finally:
        google_module.urllib.request.getproxies = real
    Google.mode = "ok"
    said = open(log_file, encoding="utf-8").read()
    check(SHEET_ID not in said and ACCOUNT not in said and Google.token not in said,
          "the log says a secret")
    unwritten(empty, "a first connection that failed")
    check(not Google.problems, "Google saw: %s" % Google.problems)


# The members of the spreadsheets.get answer the tool relies on, with their
# types, as the Sheets API v4 publishes them (its discovery document, read
# 2026-12-23): a name of this table is a member's own schema, [name] a list.
MEMBERS = {
    "Spreadsheet": {"properties": "SpreadsheetProperties", "sheets": ["Sheet"]},
    "SpreadsheetProperties": {"title": str},
    "Sheet": {"properties": "SheetProperties", "data": ["GridData"]},
    "SheetProperties": {"title": str},
    "GridData": {"startRow": int, "startColumn": int, "rowData": ["RowData"]},
    "RowData": {"values": ["CellData"]},
    "CellData": {"userEnteredValue": "ExtendedValue", "effectiveValue": "ExtendedValue",
                 "formattedValue": str},
    "ExtendedValue": {"numberValue": (int, float), "stringValue": str, "boolValue": bool,
                      "formulaValue": str, "errorValue": "ErrorValue"},
    "ErrorValue": {"type": str, "message": str},
}


def published(value, kind, where):
    """VALUE is what the API publishes as KIND, as far as the tool relies on it."""
    if isinstance(kind, list):
        check(isinstance(value, list), "%s is no list" % where)
        for i, item in enumerate(value):
            published(item, kind[0], "%s[%d]" % (where, i))
    elif isinstance(kind, str):
        check(isinstance(value, dict) and set(value) <= set(MEMBERS[kind]),
              "%s is no %s: %s" % (where, kind, value))
        for name, member in value.items():
            published(member, MEMBERS[kind][name], where + "." + name)
    else:
        check(isinstance(value, kind), "%s is %r" % (where, value))


def as_published(book):
    """The stand-in's log and the query the tool sends are of the published shape."""
    published(json.loads(book.response()), "Spreadsheet", "answer")
    # the field mask names published members only
    mask, at = google_module.FIELDS, ["Spreadsheet"]
    for word, sep in re.findall(r"([A-Za-z.]*)([(),]|$)", mask):
        if word:
            kind = at[-1]
            for name in word.split("."):
                kind = kind[0] if isinstance(kind, list) else kind
                check(isinstance(kind, str) and name in MEMBERS[kind],
                      "the field mask names %s, which is not published" % name)
                kind = MEMBERS[kind][name]
        if sep == "(":
            at.append(kind[0] if isinstance(kind, list) else kind)
        elif sep == ")":
            at.pop()
    check(at == ["Spreadsheet"], "the field mask was not read whole")


def preconditions(book):
    """Each one stops the run: exit 1, its reason, nothing written."""
    empty = contents(True)
    tab, header = log_module.ANIMALS, log_module.COLUMNS

    def changed(fn):
        b = book.copy()
        fn(b)
        return b

    def swapped(b):
        h = b.headers[tab]
        h[5], h[6] = h[6], h[5]

    cases = {
        "ids that are formulas": (lambda b: setattr(b, "frozen", False),
                                  ("SUBJ-ID is given by a formula in 35 cell(s)",
                                   "Unique Litter ID is given by a formula", "Dam ID is given",
                                   "Sire ID is given")),
        "one id a formula": (lambda b: b.animal(9).update(id=formula(text("SUBJ-ID-9"))),
                             ("SUBJ-ID is given by a formula in 1 cell(s) (A10)",)),
        "an id twice": (lambda b: b.animal(9).update(id="subj-id-8"),
                        ("the id SUBJ-ID-8 = subj-id-8 is in more than one row",)),
        "a litter twice": (lambda b: b.litter(8).update(id="LITTER-ID-7"),
                           ("the id LITTER-ID-7 is in more than one row",)),
        "a breeder twice": (lambda b: b.pairs[2].__setitem__(1, "BF-2"),
                            ("the id BF-2 is in more than one cell",)),
        "a renamed header": (lambda b: b.headers[tab].__setitem__(9, "Experiment"),
                             ("column 10 is headed 'Experiment', not '\\nExperiment'",)),
        "a moved column": (swapped, ("column 6 is headed 'Marking', not 'Sex'",)),
        "a new column": (lambda b: b.headers[tab].append("Weight"),
                         ("column 18 is headed 'Weight', not with nothing",)),
    }
    check(len(header[tab]) == 17, "the animal log's columns changed")
    for what, (fn, said) in cases.items():
        b = changed(fn)
        for command in ("check", "sync"):
            ran = tool(command, "--from-snapshot", saved(b))
            check(ran.code == 1 and all(s in ran.out for s in said) and not ran.rows,
                  "%s, %s: exit %d, %s" % (command, what, ran.code, ran.out))
    b = json.loads(book.response())
    b["sheets"] = b["sheets"][:-1]
    path = snapshot_module.save(folder("snapshots"), json.dumps(b).encode(),
                                datetime.datetime.now(datetime.timezone.utc))
    ran = tool("sync", "--from-snapshot", path)
    check(ran.code == 1 and "there is no tab Experiments" in ran.out, "a tab missing: " + ran.out)
    unwritten(empty, "a run whose preconditions did not hold")


def the_switch(book):
    """lab.colony_entry: a sync writes only while it says 'master_log' and holds it so; check
    and verify work in both states; what the database refuses to members is what a sync writes."""
    empty = contents(True)
    check(q("SELECT entered_in FROM lab.colony_entry") == [("database",)], "a fresh switch")
    path, states = saved(book), folder("status-switch")
    sheet = ["--credentials", os.path.join(TMP, "no-key.json"), "--spreadsheet-id", SHEET_ID,
             "--snapshot-dir", folder("snapshots-switch"), "--status-dir", states]
    for args in (["--from-snapshot", path], sheet):       # looked at before anything is read
        ran = tool("sync", *args)
        check(ran.code == 1 and "the transition from the master log is over or has not begun" in ran.out
              and "UPDATE lab.colony_entry SET entered_in = 'master_log'" in ran.out and not ran.rows,
              "a sync while the database has the colony: exit %d, %s" % (ran.code, ran.out))
    doc = json.load(open(os.path.join(states, "master_log_sync.json"), encoding="utf-8"))
    check(doc["exit_code"] == 1 and "lab.colony_entry says 'database'" in doc["summary"],
          "the status file: %s" % doc)
    unwritten(empty, "a sync while the database has the colony")
    # Without the rule it writes: this check would see it.
    seen = tool("sync", "--from-snapshot", path, patch=(
        "tool.require_transition = lambda db: None\n"
        "def cut(*a, **k): raise database.ConnectionLost('it would write')\n"
        "database.Database._write = cut"))
    check(seen.code == 2 and "it would write" in seen.out, "without the rule: " + seen.out)
    unwritten(empty, "the negative control")
    counts = {}
    for where, said in (("database", "a sync would write nothing until its owner sets it"),
                        ("master_log", "Colony records are entered in the master log")):
        enter_in(where)
        for command, extra in (("check", ()), ("sync", ("--dry-run",)), ("verify", ())):
            ran = tool(command, "--from-snapshot", path, *extra)
            check(ran.code == 1 and "lab.colony_entry: %s" % where in ran.out
                  and "(lab.colony_entry: %s)" % where in ran.text
                  and (command == "verify" or said in ran.text),
                  "%s with %s: exit %d, %s\n%s" % (command, where, ran.code, ran.out, ran.text[:600]))
            check(counts.setdefault(command, len(ran.rows)) == len(ran.rows) > 0,
                  "%s says something else with %s" % (command, where))
    # The owner's change waits for a running sync, so a run never goes on past it.
    ran = tool("sync", "--from-snapshot", path, patch=(
        "real = database.Database.read_state\n"
        "def then_flip(self, *a):\n"
        "    import psycopg\n"
        "    with psycopg.connect(user=%r, password=%r, autocommit=True) as other:\n"
        "        other.execute(\"SET lock_timeout = '300ms'\")\n"
        "        try:\n"
        "            other.execute(\"UPDATE lab.colony_entry SET entered_in = 'database'\")\n"
        "        except psycopg.errors.LockNotAvailable:\n"
        "            raise ValueError('the change waited')\n"
        "    raise ValueError('the change did not wait')\n"
        "database.Database.read_state = then_flip" % OWNER))
    check(ran.code == 2 and "the change waited" in ran.out, "a change during a sync: " + ran.out)
    # What is refused to a member is what a sync writes, each way.
    guarded = {r[0] for r in q("SELECT tgrelid::regclass::text FROM pg_trigger "
                               "WHERE tgfoid = 'lab.fn_colony_entry_guard()'::regprocedure")}
    open_to_all = {"person", "probe", "virus", "rig", "project", "variable"}
    check(guarded == {"lab." + t for t in (*database_module.INSERTS, *database_module.EDITED)
                      if t not in open_to_all}
          | {"lab.retraction", "lab.protocol_assignment_withdrawal"},
          "the tables refused to members are %s" % sorted(guarded))
    source = q1("SELECT prosrc FROM pg_proc WHERE oid = 'lab.fn_colony_entry_guard()'::regprocedure")
    names = re.findall(r"v_id (?:IN \(|= )((?:'[^']+'[,\s]*)+)", source)
    check([sorted(re.findall("'([^']+)'", n)) for n in names]
          == [sorted(log_module.SUBJECT_VARIABLES), sorted(log_module.PROJECT_VARIABLES)],
          "the variables refused to members are %s" % names)
    columns = q1("SELECT array_agg(a.attname::text ORDER BY 1) FROM pg_trigger t JOIN pg_attribute a "
                 "ON a.attrelid = t.tgrelid AND a.attnum = ANY (t.tgattr) "
                 "WHERE t.tgname = 'trg_subject_colony_entry'")
    check(sorted(columns) == sorted(database_module.EDITED["subject"][1]),
          "the columns of an animal refused to members are %s" % columns)


def logins(book):
    """Who may run a sync, and that each refusal writes nothing."""
    empty = contents(True)
    path = saved(book)
    for login, said in ((MEMBER, "is not in the role lab_log_sync"),
                        (READER, "is not in the role lab_log_sync")):
        ran = tool("sync", "--from-snapshot", path, login=login)
        check(ran.code == 2 and said in ran.out, "sync as %s: exit %d, %s"
              % (login, ran.code, ran.out))
    # The superuser of this check is in no group role either.
    ran = tool("sync", "--from-snapshot", path, env={
        "PGUSER": q1("SELECT session_user"), "PGPASSWORD": os.environ.get("PGPASSWORD", "")})
    check(ran.code == 2 and "is not in the role" in ran.out, "sync as a superuser: " + ran.out)
    q("UPDATE lab.person SET db_login = NULL WHERE db_login = %s RETURNING 1", (SYNC,))
    ran = tool("sync", "--from-snapshot", path)
    check(ran.code == 2 and "mapped to no person" in ran.out, "without a person: " + ran.out)
    q("UPDATE lab.person SET db_login = %s WHERE full_name = 'Master log sync' RETURNING 1", (SYNC,))
    # A second sync while one runs.
    with psycopg.connect(user=SYNC, password=PASSWORD, autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(%s, %s)", (0x4D4C4F47, 1))
        ran = tool("sync", "--from-snapshot", path)
    check(ran.code == 2 and "another sync is running" in ran.out, "two syncs: " + ran.out)
    check({t: v for t, v in contents(True).items() if not t.startswith("row_history")
           and t != "person"} == {t: v for t, v in empty.items()
                                  if not t.startswith("row_history") and t != "person"},
          "a refused login wrote something")
    # check needs no more than lab_ro, and says what a sync would do.
    before = contents(True)
    # (--sync-login: roles are the cluster's, and another database's sync may have one too)
    ran = tool("check", "--from-snapshot", path, "--sync-login", SYNC, login=READER)
    check(ran.code == 1 and len(ran.of("added", "animal", column="")) == 33
          and {r["key"] for r in ran.of("refused")} == {"Practice breaks ", "Dan Space ",
                                                      "SUBJ-ID-8", "SUBJ-ID-9"}
          and {r["key"] for r in ran.of("waits")} == {"SUBJ-ID-6", "SUBJ-ID-7", "LITTER-ID-8"},
          "check as lab_ro: exit %d, %s\n%s" % (ran.code, ran.out, ran.text))
    dry = sync(book, "--dry-run")
    check(dry.count() == ran.count(), "check and --dry-run differ: %s, %s"
          % (ran.count(), dry.count()))
    unwritten(before, "check or --dry-run")


def first_sync(book, live):
    """Everything goes in as written; what the database refuses waits, with its dependants."""
    Google.body = book.response()
    states = folder("status")
    ran = tool("sync", *live, "--status-dir", states)
    check(ran.code == 1, "the first sync: exit %d\n%s" % (ran.code, ran.out))
    doc = json.load(open(os.path.join(states, "master_log_sync.json"), encoding="utf-8"))
    check(doc["task"] == "master_log_sync" and doc["exit_code"] == 1 and doc["ok"] is False
          and doc["stale_after_hours"] == 26 and "4 refused" in doc["summary"],
          "the status file: %s" % doc)
    refused = {(r["kind"], r["key"], r["column"]): (r["sqlstate"], r["detail"])
               for r in ran.of("refused")}
    check(set(refused) == {("project", "Practice breaks ", ""), ("person", "Dan Space ", ""),
                           ("animal", "SUBJ-ID-8", "Protocol Number"),
                           ("animal", "SUBJ-ID-9", "Housed with which non-littermates?")}
          and refused["project", "Practice breaks ", ""]
          == ("", 'new row for relation "project" violates check constraint "project_name_ck" '
                  '(found by a read; not sent)')
          and refused["person", "Dan Space ", ""]
          == ("", 'new row for relation "person" violates check constraint "person_name_ck" '
                  '(found by a read; not sent)')
          and refused["animal", "SUBJ-ID-9", "Housed with which non-littermates?"]
          == ("", 'new row for relation "variable_value" violates check constraint '
                  '"variable_value_text_ck" (found by a read; not sent)')
          and refused["animal", "SUBJ-ID-8", "Protocol Number"]
          == ("", "protocol Protocol Number is not registered (found by a read; not sent)"),
          "refused: %s" % refused)
    check({r["key"] for r in ran.of("waits")} == {"SUBJ-ID-6", "SUBJ-ID-7", "LITTER-ID-8"}
          and one(ran.of("waits", "litter"), "the litter of the person")["detail"]
          == 'needs person "Dan Space ": the database refuses it'
          and not ran.of("held") and not ran.of("reported"),
          "waiting: %s; %s" % (ran.of("waits"), ran.count()))
    check(one(ran.of("note"), "the unlisted title")["key"] == "Unlisted pilot", "the note")
    check('project "Practice breaks "' in ran.text, "the text report trims a title:\n" + ran.text)
    check(not q("SELECT 1 FROM lab.subject WHERE subject_id IN ('SUBJ-ID-6', 'SUBJ-ID-7')"),
          "an animal without its project was added")

    # as written, by the sync's own login
    s = q("""SELECT s.subject_id, j.name, s.sex, s.date_of_birth::text, s.notes, s.source,
                    s.species_code, s.created_login
             FROM lab.subject s JOIN lab.project j USING (project_id)
             WHERE s.subject_id IN ('SUBJ-ID-10', 'SUBJ-ID-11', 'BF-2') ORDER BY 1""")
    check(s == [("BF-2", "Breeding colony", "F", None, None, None, "meriones_unguiculatus", SYNC),
                ("SUBJ-ID-10", "Unassigned", "F",
                 "2024-06-10", "caf\u00e9 au lait coat ", "bred_in_house",
                 "meriones_unguiculatus", SYNC),
                ("SUBJ-ID-11", "Tract tracing", "M", "2024-06-10",
                 "line one\nline two\r\nline three", "bred_in_house", "meriones_unguiculatus",
                 SYNC)], "the subjects are %s" % s)
    births = q("""SELECT e.event_id::text, to_char(e.occurred_at AT TIME ZONE 'America/New_York',
                         'YYYY-MM-DD HH24:MI'), e.attributes, b.litter_id, b.dam_subject_id,
                         b.sire_subject_id, e.recorded_login
                  FROM lab.event e JOIN lab.birth_event b USING (event_id)
                  WHERE e.subject_id = 'SUBJ-ID-11'""")
    birth = one(births, "the birth of SUBJ-ID-11")
    check(birth[:2] == (event_id("birth", "SUBJ-ID-11"), "2024-06-10 12:00")
          and birth[3:] == ("LITTER-ID-2", "BF-1", "BM-1", SYNC)
          and birth[2]["occurred_precision"] == "day"
          and birth[2]["import"]["source_value"] == "2024-Jun-10"
          and birth[2]["import"]["sheet"] == TITLE and birth[2]["import"]["row"] == 12,
          "the birth is %s" % (birth,))
    deaths = dict((r[0], r[1:]) for r in q("""
        SELECT e.subject_id, to_char(e.occurred_at AT TIME ZONE 'America/New_York',
               'YYYY-MM-DD HH24:MI'), n.method, e.attributes #>> '{import,source_value}'
        FROM lab.event e JOIN lab.endpoint_event n USING (event_id)"""))
    check(len(deaths) == 10 and deaths["SUBJ-ID-3"] == ("2025-01-03 12:00", "Perfusion", "1/3/2025")
          and deaths["SUBJ-ID-4"] == ("2025-08-11 12:00", "Perfusion", "8/11/25")
          and deaths["SUBJ-ID-5"][1] is None, "the deaths are %s" % deaths)
    # as lab.fn_add_litter_pups files a birth: one pup by it, compared column by column
    with conn.transaction(force_rollback=True):
        q("SELECT * FROM lab.fn_add_litter_pups('LITTER-ID-2', '[{\"subject_id\": \"PUP-1\"}]', "
          "(SELECT project_id FROM lab.project WHERE name = 'Unassigned'))")
        pup = q("""SELECT x.occurred_at, x.attributes ->> 'occurred_precision', b.dam_subject_id,
                          b.sire_subject_id, b.litter_id, s.date_of_birth, s.source,
                          s.species_code
                   FROM lab.event x JOIN lab.birth_event b USING (event_id) JOIN lab.subject s
                        ON s.subject_id = x.subject_id
                   WHERE x.subject_id IN ('PUP-1', 'SUBJ-ID-11') ORDER BY x.subject_id""")
    check(len(pup) == 2 and pup[0] == pup[1], "a pup by the database's function differs: %s" % pup)
    check(q("""SELECT l.litter_number, l.born_on::text, l.n_pups, l.scheduled_wean_on::text,
                      p.full_name FROM lab.litter l LEFT JOIN lab.person p
                      ON p.person_id = l.claimed_by WHERE l.litter_id IN ('LITTER-ID-2',
                      'LITTER-ID-4') ORDER BY l.litter_id""")
          == [(2, "2024-06-10", 4, "2024-07-10", "Ben Sample"),
              (2, "2024-10-21", None, "2024-11-20", None)], "the litters")
    values = dict(((r[0], r[1]), r[2]) for r in q(
        "SELECT entity_id, variable, value FROM lab.variable_current WHERE entity_kind = 'subject' "
        "AND set_login = %s", (SYNC,)))
    check(values["SUBJ-ID-2", "lab member"] == "Ben Sample "
          and values["SUBJ-ID-13", "housed with which non-littermates"] == "208-211, 5"
          and values["SUBJ-ID-1", "slide box"] == "Box #1", "the variables: %s" % values)
    check(q("SELECT assigned_on, assigned_login, attributes #>> '{import,column}' "
            "FROM lab.protocol_assignment WHERE subject_id = 'SUBJ-ID-1'")
          == [(None, SYNC, "Protocol Number")], "the protocol assignment")
    check(q("SELECT x.value_text FROM lab.variable_current x JOIN lab.project j USING (project_id) "
            "WHERE j.name IN ('Tone detection', 'Tract tracing') ORDER BY j.name")
          == [("1",), ("N/A",)], "the data log numbers")
    check(q1("SELECT count(*) FROM lab.row_history") == HISTORY, "a first sync edited a row")

    # verify: only what the sync's report explains is absent; without the report it is not
    explained = tool("verify", "--from-snapshot", newest(live), "--sync-report", ran.csv,
                     "--sync-login", SYNC, login=READER)
    check(explained.code == 0 and "0 not accounted for" in explained.out,
          "verify: exit %d, %s\n%s" % (explained.code, explained.out, explained.text))
    bare = tool("verify", "--from-snapshot", newest(live))
    check(bare.code == 1 and {r["what"] for r in bare.rows if r["fails"] == "yes"} == {"absent"}
          and {r["key"] for r in bare.rows if r["fails"] == "yes"}
          == {"Practice breaks ", "Dan Space ", "LITTER-ID-8", "SUBJ-ID-6", "SUBJ-ID-7", "SUBJ-ID-8", "SUBJ-ID-9"},
          "verify without the report: %s" % bare.out)
    other = tool("verify", "--from-snapshot", saved(book), "--sync-report", ran.csv)
    check(other.code == 2 and "another snapshot" in other.out, "another report: " + other.out)
    return ran


def newest(live):
    shots = live[-1]
    return os.path.join(shots, sorted(os.listdir(shots))[-1])


def again(book):
    """The same Sheet again writes no row and moves no sequence, with refusals outstanding."""
    before = contents(True)
    ran = sync(book)
    check(not ran.of("added") and not ran.of("changed") and len(ran.of("refused")) == 4,
          "the second sync: %s" % ran.count())
    unwritten(before, "the second sync")
    # The reads say what the database would have said: the same values, sent.
    for sql, state, said in (
            ("INSERT INTO lab.project (name) VALUES ('Practice breaks ')", "23514",
             'new row for relation "project" violates check constraint "project_name_ck"'),
            ("INSERT INTO lab.person (full_name) VALUES ('Dan Space ')", "23514",
             'new row for relation "person" violates check constraint "person_name_ck"'),
            ("SELECT lab.fn_set_variable('subject', 'SUBJ-ID-9', 'marking', p_text => '   ')",
             "23514", 'new row for relation "variable_value" violates check constraint '
             '"variable_value_text_ck"'),
            ("SELECT lab.fn_assign_protocol('SUBJ-ID-8', 'Protocol Number')", "P0001",
             "protocol Protocol Number is not registered")):
        try:
            conn.execute(sql)
            fail("the database takes what the tool calls refused: " + sql)
        except psycopg.Error as exc:
            check((exc.sqlstate, exc.diag.message_primary) == (state, said),
                  "the database says %s %s" % (exc.sqlstate, exc.diag.message_primary))
            check(any(r["detail"] == said + " (found by a read; not sent)"
                      for r in ran.of("refused")), "the report does not say: " + said)


def corrected(book):
    """The owner corrects the title, the name, the protocol cell and the blank cell: what waited
    comes in."""
    for project in book.projects:
        project[0] = project[0].rstrip(" ")
    book.people[3][0] = book.litter(8)["claimed"] = "Dan Space"
    for n in (6, 7):
        book.animal(n)["project"] = "Practice breaks"
    book.animal(8)["protocol"] = "P-TEST-01"
    book.animal(9)["housed"] = None
    ran = sync(book)
    check(ran.code == 0 and {(r["kind"], r["key"]) for r in ran.of("added")} == {
        ("project", "Practice breaks"), ("animal", "SUBJ-ID-6"), ("animal", "SUBJ-ID-7"),
        ("animal", "SUBJ-ID-8"), ("person", "Dan Space"), ("litter", "LITTER-ID-8")} and not ran.of("changed"),
        "after the correction: exit %d, %s\n%s" % (ran.code, ran.count(), ran.text))
    check(q1("SELECT value_text FROM lab.variable_current WHERE entity_id = 'SUBJ-ID-7' "
             "AND variable = 'housed with which non-littermates'") == "208", "a number as text")
    before = contents(True)
    path = saved(book)
    ran = tool("sync", "--from-snapshot", path)
    check(ran.code == 0 and not ran.of("added"), "again: %d %s" % (ran.code, ran.count()))
    ver = tool("verify", "--from-snapshot", path)
    check(ver.code == 0 and "0 absent for a stated reason, 0 not accounted for" in ver.out,
          "verify: %s\n%s" % (ver.out, ver.text))
    unwritten(before, "a sync with nothing to do, or verify")


def changed_in_the_sheet(book):
    """Each kind of change is applied, and the old value is kept where the database keeps it."""
    book.people.append(["Dora Neu", "Student"])
    book.animal(14)["notes"] = "left ear torn"                       # blank -> filled
    book.animal(10)["notes"] = "caf\u00e9 au lait coat"              # changed
    book.animal(15)["project"] = "Tract tracing"                     # another experiment
    book.animal(16)["project"] = "Tract tracing"                     # one for the first time
    book.animal(1).update(died="2025-01-31", marking="Left")         # date only
    book.animal(2).update(died="2025-02-02", manner="Overdose")      # date and manner
    book.animal(5).update(manner="Found dead")                       # a manner filled in
    book.animal(15).update(died="2026-02-03", manner="Perfusion", box="Box #15")    # a new death
    book.animal(13).update(protocol="P-TEST-02")                     # moved to another protocol
    book.animal(12).update(protocol="P-TEST-01")                     # on one for the first time
    book.animal(4)["marking"] = "Both"                               # a changed variable
    book.litter(4).update(pups=6, claimed="Dora Neu", notes="late count")
    book.litter(3)["wean"] = "2024-08-02"
    book.pairs[1][4], book.pairs[1][5] = "2025-12-01", "retired"
    book.protocols[1][2] = "Renewal"
    book.projects[3][1] = number(33)
    book.litters.append({"pair": "C", "id": "LITTER-ID-9", "number": 3, "born": "2025-11-20",
                         "pups": 1, "wean": "2025-12-20", "claimed": None, "notes": None})
    book.animals.append(dict(book.animal(35), id="SUBJ-ID-36", litter="LITTER-ID-9",
                             marking="Left", notes=None))
    history = q1("SELECT coalesce(max(history_id), 0) FROM lab.row_history")
    ran = sync(book)
    check(ran.code == 0, "the changes: exit %d\n%s" % (ran.code, ran.text))
    got = {(r["key"], r["column"]): (r["database"], r["sheet"]) for r in ran.of("changed")}
    check(got == {
        ("SUBJ-ID-10", "Notes"): ("caf\u00e9 au lait coat ", "caf\u00e9 au lait coat"),
        ("SUBJ-ID-14", "Notes"): ("", "left ear torn"),
        ("SUBJ-ID-15", "Experiment"): ("Tone detection", "Tract tracing"),
        ("SUBJ-ID-16", "Experiment"): ("", "Tract tracing"),
        ("SUBJ-ID-1", "Date of Death"): ("2025-01-01", "2025-Jan-31"),
        ("SUBJ-ID-1", "Marking"): ("Right", "Left"),
        ("SUBJ-ID-2", "Date of Death"): ("2025-01-02", "2025-Feb-02"),
        ("SUBJ-ID-2", "Manner of Death"): ("Perfusion", "Overdose"),
        ("SUBJ-ID-5", "Manner of Death"): ("", "Found dead"),
        ("SUBJ-ID-13", "Protocol Number"): ("P-TEST-01", "P-TEST-02"),
        ("SUBJ-ID-4", "Marking"): ("Left", "Both"),
        ("LITTER-ID-4", "Number of Pups"): ("", "6"),
        ("LITTER-ID-4", "Claimed by"): ("", "Dora Neu"),
        ("LITTER-ID-4", "Notes"): ("", "late count"),
        ("LITTER-ID-3", "Date of Wean"): ("2024-07-31", "8/2/2024"),
        ("B", "Date Retired"): ("", "2025-Dec-01"), ("B", "Notes"): ("", "retired"),
        ("P-TEST-02", "Protocol Description"): ("", "Renewal"),
        ("Never used", "Data Log #"): ("3", "33"),
    }, "changed: %s" % got)
    check({(r["kind"], r["key"], r["column"]) for r in ran.of("added")} >= {
        ("person", "Dora Neu", ""), ("litter", "LITTER-ID-9", ""), ("animal", "SUBJ-ID-36", ""),
        ("animal", "SUBJ-ID-15", "Date of Death"), ("animal", "SUBJ-ID-12", "Protocol Number")},
        "added: %s" % ran.of("added"))
    # the old values
    versions = q("""SELECT to_char(e.occurred_at AT TIME ZONE 'America/New_York', 'YYYY-MM-DD'),
                           n.method, e.is_current, e.recorded_login,
                           e.attributes #>> '{import,source_value}'
                    FROM lab.event_version e JOIN lab.endpoint_event n USING (event_id)
                    WHERE e.subject_id = 'SUBJ-ID-2' ORDER BY e.recorded_at""")
    check(versions == [("2025-01-02", "Perfusion", False, SYNC, "2025-Jan-02"),
                       ("2025-02-02", "Overdose", True, SYNC, "2025-Feb-02")],
          "the versions of a corrected death: %s" % versions)
    check(q("""SELECT to_char(e.occurred_at AT TIME ZONE 'America/New_York', 'YYYY-MM-DD HH24:MI'),
                      n.method FROM lab.event_active e JOIN lab.endpoint_event n USING (event_id)
               WHERE e.subject_id IN ('SUBJ-ID-1', 'SUBJ-ID-5') ORDER BY e.subject_id""")
          == [("2025-01-31 12:00", "Perfusion"), ("2025-01-05 12:00", "Found dead")],
          "the corrected deaths")
    edits = q("""SELECT table_name, row_key::text, changed_by FROM lab.row_history
                 WHERE history_id > %s ORDER BY 1, 2""", (history,))
    check({(t, by) for t, _k, by in edits} == {("breeder_pair", SYNC), ("litter", SYNC),
                                               ("protocol", SYNC), ("subject", SYNC)}
          and q1("""SELECT old_row ->> 'notes' FROM lab.row_history WHERE table_name = 'subject'
                    AND row_key ->> 'subject_id' = 'SUBJ-ID-10'""") == "caf\u00e9 au lait coat ",
          "row_history: %s" % edits)
    check(q("SELECT protocol_code, assigned_on FROM lab.protocol_assignment WHERE subject_id = "
            "'SUBJ-ID-13' ORDER BY assignment_id") == [("P-TEST-01", None), ("P-TEST-02", None)],
          "the protocol log")
    check(q("SELECT value_text FROM lab.variable_value WHERE subject_id = 'SUBJ-ID-4' "
            "AND variable = 'marking' ORDER BY value_id") == [("Left",), ("Both",)],
          "the value log")
    before = contents(True)
    path = saved(book)
    ran = tool("sync", "--from-snapshot", path)
    check(ran.code == 0 and not ran.of("changed"), "again: %s" % ran.count())
    ver = tool("verify", "--from-snapshot", path)
    check(ver.code == 0, "verify after the changes: %s\n%s" % (ver.out, ver.text))
    unwritten(before, "the run after the changes")
    return path


def changed_in_the_database(book):
    """What another login wrote is reported, never written over -- and is, without that rule."""
    before_it("UPDATE lab.subject SET notes = 'written in the database' "
              "WHERE subject_id = 'SUBJ-ID-10'")
    before_it("UPDATE lab.litter SET n_pups = 9 WHERE litter_id = 'LITTER-ID-1'")
    before_it("UPDATE lab.breeder_pair SET notes = 'member''s note' WHERE pair_code = 'B'")
    before_it("UPDATE lab.protocol SET title = 'Another title' WHERE code = 'P-TEST-01'")
    before_it("SELECT lab.fn_set_variable('subject', 'SUBJ-ID-4', 'marking', p_text => 'Tail')")
    before_it("SELECT lab.fn_unset_variable('subject', 'SUBJ-ID-1', 'slide box')")
    before_it("SELECT lab.fn_assign_protocol('SUBJ-ID-1', 'P-TEST-02')")
    before_it("SELECT lab.fn_withdraw_protocol_assignment(assignment_id, 'wrong animal') "
              "FROM lab.protocol_assignment_current WHERE subject_id = 'SUBJ-ID-17'")
    before_it("SELECT lab.fn_supersede_event(event_id, '{}', '{\"method\": \"Overdose\"}') "
              "FROM lab.event_active WHERE subject_id = 'SUBJ-ID-3' AND event_type = 'endpoint'")
    before_it("SELECT lab.fn_retract('event', event_id, 'it is alive') "
              "FROM lab.event_active WHERE subject_id = 'SUBJ-ID-12' AND event_type = 'endpoint'")
    before_it("UPDATE lab.subject SET project_id = (SELECT project_id FROM lab.project "
              "WHERE name = 'Never used') WHERE subject_id = 'SUBJ-ID-2'")
    # Equal now, whoever wrote it: left alone and not reported.
    before_it("SELECT lab.fn_set_variable('subject', 'SUBJ-ID-20', 'marking', p_text => %s)",
              ("Odd",))
    book.animal(20)["marking"] = "Odd"
    want = {("SUBJ-ID-10", "Notes"), ("LITTER-ID-1", "Number of Pups"), ("B", "Notes"),
            ("P-TEST-01", "Protocol Title"), ("SUBJ-ID-4", "Marking"), ("SUBJ-ID-1", "Slide Box"),
            ("SUBJ-ID-1", "Protocol Number"), ("SUBJ-ID-17", "Protocol Number"),
            ("SUBJ-ID-3", "Manner of Death"), ("SUBJ-ID-12", "Date of Death"),
            ("SUBJ-ID-2", "Experiment")}
    before = contents(True)
    ran = sync(book)
    got = {(r["key"], r["column"]): r for r in ran.of("reported")}
    check(ran.code == 1 and set(got) == want and not ran.of("changed") and not ran.of("added"),
          "changed in the database: exit %d, %s" % (ran.code, sorted(got)))
    check(all(MEMBER in r["detail"] for r in got.values()), "who changed it: %s" % got)
    note = got["SUBJ-ID-10", "Notes"]
    check(re.fullmatch(r"changed in the database by %s at \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC: Sheet "
                       r"says \"caf\u00e9 au lait coat\", database says \"written in the database\""
                       % MEMBER, note["detail"]), "the sentence: %s" % note["detail"])
    unwritten(before, "a sync over another login's values")
    # The negative control: every value taken for the sync's own.
    path = saved(book)
    ran = tool("sync", "--from-snapshot", path, "--dry-run", patch=(
        "real = database.By\n"
        "engine.By = database.By = lambda mine, who, at: real(True, who, at)"))
    lost = {(r["key"], r["column"]) for r in ran.of("changed")}
    check(len(lost) >= 8 and ("SUBJ-ID-10", "Notes") in lost and ("SUBJ-ID-4", "Marking") in lost,
          "without the own-writes rule nothing would be lost, so this check proves nothing: %s"
          % lost)
    ver = tool("verify", "--from-snapshot", path)
    failing = {(r["what"], r["key"], r["column"]) for r in ver.rows if r["fails"] == "yes"}
    check(ver.code == 1 and ("different", "SUBJ-ID-10", "Notes") in failing
          and ("absent", "SUBJ-ID-12", "Date of Death") in failing,
          "verify of a database others changed: %s" % sorted(failing))
    # A person settles each: the Sheet and the database agree again.
    book.animal(10)["notes"] = "written in the database"
    book.litter(1)["pups"], book.pairs[1][5] = 9, "member's note"
    book.protocols[0][1] = "Another title"
    book.animal(4)["marking"], book.animal(1)["box"] = "Tail", None
    book.animal(1)["protocol"], book.animal(17)["protocol"] = "P-TEST-02", None
    book.animal(3)["manner"] = "Overdose"
    book.animal(12).update(died=None, manner=None)
    book.animal(2)["project"] = "Never used"
    ran = sync(book)
    check(ran.code == 0 and set(ran.count()) <= {"note"}, "settled: %s\n%s" % (ran.count(), ran.text))
    ver = tool("verify", "--from-snapshot", saved(book))
    check(ver.code == 0, "verify once settled: %s\n%s" % (ver.out, ver.text))


def only_reported(book, previous):
    """Removed values, rows that are gone, what only the database has, an older snapshot."""
    b = book.copy()
    b.animal(6).update(died=None, manner=None)
    b.animal(7)["marking"] = b.animal(8)["marking"] = None
    b.animal(11).update(notes=None, protocol=None, project=None)
    b.litter(3)["notes"] = None
    b.animals.remove(b.animal(35))
    b.litters.remove(b.litter(8))
    b.projects = [p for p in b.projects if p[0] != "Tract tracing"]
    for a in b.animals:
        if a["project"] == "Tract tracing":
            a["project"] = None
    before = contents(True)
    ran = sync(b)
    got = {(r["kind"], r["key"], r["column"]) for r in ran.of("reported")}
    removed = {("animal", "SUBJ-ID-6", "Date of Death"), ("animal", "SUBJ-ID-11", "Notes"),
               ("animal", "SUBJ-ID-11", "Protocol Number"), ("animal", "SUBJ-ID-11", "Experiment"),
               ("litter", "LITTER-ID-3", "Notes"), ("animal", "SUBJ-ID-35", ""),
               ("litter", "LITTER-ID-8", ""), ("project", "Tract tracing", "")}
    if book.animal(7)["marking"]:
        removed.add(("animal", "SUBJ-ID-7", "Marking"))
    check(ran.code == 1 and removed <= got and not ran.of("changed") and not ran.of("added"),
          "removed from the Sheet: %s missing\n%s" % (removed - got, ran.text))
    unwritten(before, "a sync of a Sheet with values and rows removed")

    before_it("INSERT INTO lab.subject (subject_id, project_id, species_code, sex) SELECT "
              "'SUBJ-ID-900', project_id, 'meriones_unguiculatus', 'F' FROM lab.project "
              "WHERE name = 'Unassigned'")
    as_member("INSERT INTO lab.project (name) VALUES ('Made in the database')")
    ran = sync(book)
    row = one(ran.of("reported"), "an animal only the database has")
    check(row["key"] == "SUBJ-ID-900" and MEMBER in row["detail"], "it is %s" % row)
    ver = tool("verify", "--from-snapshot", saved(book))
    check(ver.code == 1 and {r["key"] for r in ver.rows if r["fails"] == "yes"} == {"SUBJ-ID-900"}
          and "Made in the database" in {r["key"] for r in ver.rows},
          "verify with an animal only the database has: %s" % ver.out)
    book.animals.append(dict(book.animal(34), id="SUBJ-ID-900", sex="F", litter="LITTER-ID-9",
                             marking=None, member=None, protocol=None, project=None, notes=None))
    # In the Sheet too by now: its birth is added; its own row, a member's, is left as it is.
    ran = sync(book)
    check(ran.code == 1 and one(ran.of("added"), "its birth")["key"] == "SUBJ-ID-900"
          and one(ran.of("reported"), "its date of birth")["column"] == "Date of Birth",
          "an animal both have: %s\n%s" % (ran.count(), ran.text))
    before_it("UPDATE lab.subject SET date_of_birth = '2025-11-20' "
              "WHERE subject_id = 'SUBJ-ID-900'")
    check(sync(book).code == 0, "SUBJ-ID-900 settled")

    # An older snapshot run again: nothing newer is put back.
    before = contents(True)
    b = book.copy()
    b.animal(14)["notes"] = "newer"
    check(sync(b).code == 0 and contents(True) != before, "the newer note")
    before = contents(True)
    ran = tool("sync", "--from-snapshot", previous)
    check(ran.code == 1 and not ran.of("changed") and "older snapshot never replaces"
          in one(ran.of("reported", "animal", "SUBJ-ID-14", "Notes"), "the note")["detail"],
          "an older snapshot: %s\n%s" % (ran.count(), ran.text))
    unwritten(before, "an older snapshot")
    ran = tool("sync", "--from-snapshot", previous, "--dry-run",
               patch="import datetime\nreal = database.By\n"
                     "engine.By = database.By = lambda mine, who, at: real(mine, who, "
                     "datetime.datetime(2000, 1, 1, tzinfo=datetime.timezone.utc))")
    check(ran.of("changed", "animal", "SUBJ-ID-14", "Notes"),
          "without the rule of the older snapshot nothing would be put back")
    book.animal(14)["notes"] = "newer"


def identity(book):
    """What identifies an animal changed: held up to three, more is a shift and stops the run."""
    b = book.copy()
    b.animal(20)["sex"] = "FM"[b.animal(20)["sex"] == "F"]
    b.animal(21)["litter"] = "LITTER-ID-3"
    b.litter(8).update(born="2025-08-12", notes="moved a day")     # no animals of its own
    b.animal(20)["notes"] = b.animal(21)["notes"] = "not written"
    b.animal(22)["notes"] = "written"
    ran = sync(b)
    held = {(r["key"], r["column"]) for r in ran.of("held")}
    check(ran.code == 1 and held == {
        ("SUBJ-ID-20", "Sex"), ("SUBJ-ID-21", "Unique Litter ID"), ("SUBJ-ID-21", "Date of Birth"),
        ("LITTER-ID-8", "Litter Date of Birth")}
        and [(r["key"], r["column"]) for r in ran.of("changed")] == [("SUBJ-ID-22", "Notes")],
        "identity: held %s\n%s" % (held, ran.text))
    check(not q("SELECT 1 FROM lab.subject WHERE notes = 'not written'"), "a held animal's note")
    book.animal(22)["notes"] = "written"
    before = contents(True)
    ran = sync(b, "--max-identity-changes", "2")
    check(ran.code == 1 and "3 records differ" in ran.out and "Nothing was written" in ran.out
          and not ran.rows, "over the limit: %s" % ran.out)

    # A row deleted from the Sheet whose ids were typed in again below it: every animal shifts.
    b = book.copy()
    ids = [a["id"] for a in b.animals]
    b.animals = b.animals[:4] + b.animals[5:]
    for a, sid in zip(b.animals, ids):
        a["id"] = sid
    b.animal(1)["notes"] = "must not be written"
    ran = sync(b)
    check(ran.code == 1 and "shifted" in ran.out and not ran.rows, "shifted rows: " + ran.out)
    unwritten(before, "a shifted Sheet")
    ran = sync(b, "--dry-run", "--max-identity-changes", "9999")
    check(ran.of("changed", "animal"), "without the stop nothing would be written")


def renamed(book):
    """An animal or project renamed in the database is never added a second time."""
    q("SELECT lab.fn_rename_subject('SUBJ-ID-30', 'SUBJ-ID-0030')")
    as_member("UPDATE lab.project SET name = 'Tract tracing II' WHERE name = 'Tract tracing'")
    before = contents(True)
    ran = sync(book)
    held = {(r["kind"], r["key"]) for r in ran.of("held")}
    check(ran.code == 1 and held == {("animal", "SUBJ-ID-30"), ("project", "Tract tracing")}
          and [r["key"] for r in ran.of("reported")] == ["SUBJ-ID-0030"]
          and not ran.of("added") and not ran.of("changed"), "renamed: %s\n%s" % (held, ran.text))
    unwritten(before, "a sync after a rename in the database")
    book.animal(30)["id"] = "SUBJ-ID-0030"
    for a in book.animals:
        if a["project"] == "Tract tracing":
            a["project"] = "Tract tracing II"
    for p in book.projects:
        if p[0] == "Tract tracing":
            p[0] = "Tract tracing II"
    ran = sync(book)
    check(ran.code == 0 and not ran.of("added"), "the Sheet renamed too: %s\n%s"
          % (ran.count(), ran.text))
    check(tool("verify", "--from-snapshot", saved(book)).code == 0, "verify after the renames")


def cells_held(book):
    """A cell no rule reads, a log that disagrees with itself, a row without an id: each waits."""
    b = book.copy()
    b.litters.append(dict(b.litter(9), id="LITTER-ID-10", number=4, pups="about 5",
                          notes=None))
    b.litters.append(dict(b.litter(9), id="LITTER-ID-11", number=5, claimed="Nobody Known"))
    b.animals.append(dict(b.animal(34), id="SUBJ-ID-40", litter="LITTER-ID-10"))
    b.animals.append(dict(b.animal(34), id="SUBJ-ID-41", litter="LITTER-ID-9",
                          marking=number(45782, "5-6")))
    b.animals.append(dict(b.animal(34), id="SUBJ-ID-42", litter="LITTER-ID-9", sex=None))
    b.animals.append(dict(b.animal(34), id="SUBJ-ID-43", litter="LITTER-ID-9", sex="Female"))
    b.animals.append(dict(b.animal(34), id="SUBJ-ID-44", litter="LITTER-ID-9", manner="Perfusion"))
    b.animals.append(dict(b.animal(34), id=None, litter="LITTER-ID-9"))
    b.people.append(["Dora Neu", "Professor"])            # listed twice, differently
    b.extra[log_module.LITTERS, 3, 12] = text("beside the table")
    before_subjects = q1("SELECT count(*) FROM lab.subject")
    ran = sync(b)
    held = {(r["key"], r["column"]) for r in ran.of("held")}
    check(ran.code == 1 and held == {
        ("LITTER-ID-10", "Number of Pups"), ("LITTER-ID-11", "Claimed by"),
        ("SUBJ-ID-41", "Marking"), ("SUBJ-ID-42", "Sex"), ("SUBJ-ID-44", "Manner of Death"),
        ("Dora Neu", ""), ("Master Animal Log row %d" % (len(b.animals) + 1), ""),
        ("Breeding Log row 3", "")}, "held: %s\n%s" % (sorted(held), ran.text))
    check([r["key"] for r in ran.of("waits")] == ["SUBJ-ID-40"], "waits: %s" % ran.of("waits"))
    refused = one(ran.of("refused"), "a sex the database does not take")
    check(refused["key"] == "SUBJ-ID-43" and refused["sqlstate"] == "22001",
          "a sex in words, which a cast would cut to F: %s" % refused)
    check(q1("SELECT count(*) FROM lab.subject") == before_subjects + 1
          and q1("SELECT 1 FROM lab.subject WHERE subject_id = 'SUBJ-ID-44'") == 1,
          "only SUBJ-ID-44 could be added")
    book.animals.append(dict(b.animal(44), manner=None))
    check(sync(book).code == 0, "back to a clean log")


def unreadable_dates(book):
    """A date no rule reads holds its own record and what needs it; the rest goes on."""
    b = book.copy()
    b.litters.append(dict(b.litter(9), id="LITTER-ID-12", number=6, born="2025-12-01",
                          wean=text("in January")))
    b.animals.append(dict(b.animal(34), id="SUBJ-ID-45", litter="LITTER-ID-12"))  # needs it
    b.animals.append(dict(b.animal(34), id="SUBJ-ID-46", litter="LITTER-ID-9",
                          died=text("Aug 11 2025")))                    # a new animal's death
    b.animals.append(dict(b.animal(34), id="SUBJ-ID-47", litter="LITTER-ID-99"))  # no such litter
    b.animals.append(dict(b.animal(34), id="SUBJ-ID-48", litter="LITTER-ID-9"))   # goes in
    forms = {20: (text("8/11/25"), "is not a date in a known form"),
             21: (number(45880, "2025-Aug-12"), "the two must be one day"),
             22: (number(45880.5, "2025-Aug-11"), "which is no whole day")}
    for n, (cell, _why) in forms.items():
        b.animal(n).update(died=cell, notes="held with its date")
    b.litter(2)["born"] = text("June")        # its animals' looked-up birth dates: unreadable too
    pups = [a["id"] for a in b.animals if a["litter"] == "LITTER-ID-2"]
    # One of them has its own readable date: it is not held for its litter's.
    reads = pups.pop()
    row = [a["id"] for a in b.animals].index(reads) + 2
    b.extra[log_module.ANIMALS, row, 4] = day("2024-06-10")
    next(a for a in b.animals if a["id"] == reads)["notes"] = "goes on"
    b.animal(15)["died"] = text("Feb 3")      # a death the database has
    b.litter(3).update(wean=text("soon"), notes="held with its date")
    b.animal(12)["notes"] = "goes on"         # of litter 3: held is the litter, not its animals
    check(b.animal(12)["litter"] == "LITTER-ID-3", "the fixture's litters changed")
    b.pairs[2][3] = text("last autumn")
    path = saved(b)
    ran = tool("sync", "--from-snapshot", path, "--max-identity-changes", "0")
    held = {(r["key"], r["column"]): r for r in ran.of("held")}
    check(ran.code == 1 and set(held) == {
        ("LITTER-ID-12", "Date of Wean"), ("SUBJ-ID-46", "Date of Death"),
        ("SUBJ-ID-47", "Date of Birth"), ("SUBJ-ID-47", "Parent Breeder Pair"),
        ("SUBJ-ID-47", "Breeder Litter #"), ("LITTER-ID-2", "Litter Date of Birth"),
        ("LITTER-ID-3", "Date of Wean"), ("C", "Date of Arrival")}
        | {("SUBJ-ID-%d" % n, "Date of Death") for n in (15, *forms)}
        | {(sid, "Date of Birth") for sid in pups},
        "unreadable dates: exit %d, %s\n%s" % (ran.code, sorted(held), ran.text))
    check(all(why in held["SUBJ-ID-%d" % n, "Date of Death"]["detail"]
              for n, (_cell, why) in forms.items())
          and held["SUBJ-ID-47", "Date of Birth"]["detail"] == "it is an error (#N/A), not a date"
          and held["SUBJ-ID-47", "Date of Birth"]["sheet"] == "#N/A"
          and held[pups[0], "Date of Birth"]["sheet"] == "June"
          and held["SUBJ-ID-46", "Date of Death"]["sheet"] == "Aug 11 2025"
          and held["SUBJ-ID-46", "Date of Death"]["cell"].startswith("Master Animal Log!M"),
          "what is said of them: %s" % held)
    check(not ran.of("reported") and not ran.of("refused")
          and [r["key"] for r in ran.of("waits")] == ["SUBJ-ID-45"]
          and {r["key"] for r in ran.of("added")} == {"SUBJ-ID-48"}
          and len(ran.of("added", column="")) == 1
          and {(r["key"], r["column"]) for r in ran.of("changed")}
          == {("SUBJ-ID-12", "Notes"), (reads, "Notes")},
          "the rest of the run: %s\n%s" % (ran.count(), ran.text))
    check(not q("SELECT 1 FROM lab.subject WHERE notes = 'held with its date'")
          and not q("SELECT 1 FROM lab.litter WHERE notes = 'held with its date'")
          and q1("SELECT date_of_birth::text FROM lab.subject WHERE subject_id = %s", (pups[0],))
          == "2024-06-10", "a held record was written to")
    # The negative control: an unreadable cell taken for a blank one.
    blank = tool("sync", "--from-snapshot", path, "--dry-run",
                 patch="real = log.read_date\nlog.read_date = lambda cell: "
                       "real(cell) if not real(cell)[2] else (None, 'none', None)")
    check(not blank.of("held", "animal", "SUBJ-ID-15")
          and blank.of("changed", "animal", "SUBJ-ID-15", "Date of Death")
          and blank.of("changed", "animal", "SUBJ-ID-20", "Notes"),
          "without the date rule the outcome would be the same: %s" % blank.count())
    # The cells corrected: what was held or waited comes in.
    b.litter(12)["wean"], b.litter(2)["born"] = "2025-12-31", "2024-06-10"
    b.litter(3).update(wean=book.litter(3)["wean"], notes="two fostered")
    b.pairs[2][3], b.animal(15)["died"] = book.pairs[2][3], book.animal(15)["died"]
    del b.extra[log_module.ANIMALS, row, 4]
    b.animal(46).update(died="2025-12-24", manner="Perfusion")
    b.animal(47)["litter"] = "LITTER-ID-12"
    for n in forms:
        b.animal(n).update(died="2025-08-11", manner="Perfusion", notes="read now")
    ran = sync(b)
    check(ran.code == 0 and {(r["key"], r["column"]) for r in ran.of("added")} >= {
        ("LITTER-ID-12", ""), ("SUBJ-ID-45", ""), ("SUBJ-ID-46", ""), ("SUBJ-ID-47", ""),
        ("SUBJ-ID-46", "Date of Death")} | {("SUBJ-ID-%d" % n, "Date of Death") for n in forms}
        and ("LITTER-ID-3", "Notes") in {(r["key"], r["column"]) for r in ran.of("changed")},
        "the cells corrected: exit %d\n%s" % (ran.code, ran.text))
    check(tool("verify", "--from-snapshot", saved(b)).code == 0, "verify after the corrections")
    book.__dict__.update(b.__dict__)


def interrupted(book):
    """A connection lost half way: exit 2, whole records only, and the next run goes on."""
    b = book.copy()
    for n in range(50, 60):
        b.animals.append(dict(b.animal(34), id="SUBJ-ID-%d" % n, litter="LITTER-ID-9"))
    ran = tool("sync", "--from-snapshot", saved(b), patch=(
        "real = database.Database._birth\nseen = []\n"
        "def cut(self, **k):\n"
        "    seen.append(1)\n"
        "    if len(seen) == 4:\n"
        "        import psycopg\n"
        "        with psycopg.connect(autocommit=True) as other:\n"
        "            other.execute('SELECT pg_terminate_backend(%s)',\n"
        "                          (self.conn.info.backend_pid,))\n"
        "    return real(self, **k)\n"
        "database.Database._birth = cut"))
    check(ran.code == 2 and "connection was lost" in ran.out and "STOPPED" in ran.text,
          "a lost connection: exit %d, %s" % (ran.code, ran.out))
    check(q1("SELECT count(*) FROM lab.subject WHERE subject_id LIKE 'SUBJ-ID-5_'") == 3
          and q1("""SELECT count(*) FROM lab.event e JOIN lab.birth_event USING (event_id)
                    WHERE e.subject_id LIKE 'SUBJ-ID-5_'""") == 3, "half an animal was written")
    ran = sync(b)
    check(ran.code == 0 and len(ran.of("added", "animal", column="")) == 7,
          "the next run: exit %d, %s" % (ran.code, ran.count()))
    check(tool("verify", "--from-snapshot", saved(b)).code == 0, "verify after it")
    # Changed by the owner between the reading and the write: reported, not written.
    b.animal(50)["notes"], b.animal(50)["marking"] = "from the Sheet", "Sheet"
    ran = tool("sync", "--from-snapshot", saved(b), patch=(
        "real = database.Database.read_state\n"
        "def then_changed(self, *a):\n"
        "    state = real(self, *a)\n"
        "    import psycopg\n"
        "    with psycopg.connect(user=%r, password=%r, autocommit=True) as other:\n"
        "        other.execute(\"UPDATE lab.subject SET notes = 'meanwhile' \"\n"
        "                      \"WHERE subject_id = 'SUBJ-ID-50'\")\n"
        "        other.execute(\"SELECT lab.fn_set_variable('subject', 'SUBJ-ID-50', \"\n"
        "                      \"'marking', p_text => 'Meanwhile')\")\n"
        "    return state\n"
        "database.Database.read_state = then_changed" % OWNER))
    check(ran.code == 1 and len(ran.of("reported", "animal", "SUBJ-ID-50")) == 2
          and not ran.of("changed")
          and q1("SELECT notes FROM lab.subject WHERE subject_id = 'SUBJ-ID-50'") == "meanwhile",
          "changed meanwhile: %s\n%s" % (ran.count(), ran.text))


def named_as_the_sync(book):
    """created_by is a person a member can name; whose a row is, the stamped login says. A
    member's rows that name the sync's person as their creator are not the sync's own."""
    person = q1("SELECT person_id FROM lab.person WHERE db_login = %s", (SYNC,))
    before_it("INSERT INTO lab.protocol (code, title, created_by) VALUES "
              "('P-TEST-77', 'A member''s title', %s)", (person,))
    before_it("INSERT INTO lab.breeder_pair (pair_code, notes, created_by) VALUES "
              "('D', 'a member''s note', %s)", (person,))
    before_it("INSERT INTO lab.litter (litter_id, pair_code, litter_number, born_on, notes, "
              "created_by) VALUES ('LITTER-ID-77', 'C', 77, '2025-12-10', 'a member''s note', %s)",
              (person,))
    as_member("INSERT INTO lab.project (name, created_by) VALUES ('A member''s own', %s)",
              (person,))
    b = book.copy()
    b.protocols.append(["P-TEST-77", "The Sheet's title", None, None, None])
    b.pairs.append(["D", None, None, None, None, "the Sheet's note"])
    b.litters.append({"pair": "C", "id": "LITTER-ID-77", "number": 77, "born": "2025-12-10",
                      "pups": None, "wean": "2026-01-09", "claimed": None,
                      "notes": "the Sheet's note"})
    before = contents(True)
    ran = sync(b)
    got = {(r["kind"], r["key"], r["column"]) for r in ran.of("reported")}
    check(ran.code == 1 and not ran.of("changed")
          and {("protocol", "P-TEST-77", "Protocol Title"), ("pair", "D", "Notes"),
               ("litter", "LITTER-ID-77", "Notes"), ("litter", "LITTER-ID-77", "Date of Wean")}
          <= got and not ran.of("reported", "project", "A member's own"),
          "a member's rows naming the sync's person: exit %d, %s\n%s"
          % (ran.code, ran.count(), ran.text))
    unwritten(before, "a sync over a member's rows that name the sync's person")
    ver = tool("verify", "--from-snapshot", saved(b))
    check("A member's own" not in {r["key"] for r in ver.rows if r["fails"] == "yes"},
          "verify takes a member's project for the sync's: %s" % ver.text)


def the_lists(book):
    """Viruses and rigs: each name as written, added once; never renamed or retired."""
    check(q("SELECT name, created_login, is_active FROM lab.virus ORDER BY name")
          == [(n, SYNC, True) for n in ("AAV1 example mCherry (1:10)", "AAV9 Example-GFP [lot #1]",
                                        "Rabies Example dG")]
          and q("SELECT name, created_login FROM lab.rig ORDER BY name")
          == [("Booth 1", SYNC), ("Booth 2", SYNC)], "the names the first syncs added")
    b = book.copy()
    b.viruses += [["Canine Example #2"], ["Canine Example #2"],      # twice: once
                  ["Lenti Example "], [" Lenti Example"],            # refused by its name rule
                  ["HSV Example"], ["hsv example"],                  # two spellings in the tab
                  ["aav9 example-gfp [LOT #1]"]]                     # another spelling than there
    b.rigs.append(["Booth 3"])
    as_member("INSERT INTO lab.rig (name) VALUES ('A member''s booth')")
    before = contents(True)
    dry = sync(b, "--dry-run")
    unwritten(before, "a dry run of the lists")
    path = saved(b)
    ran = tool("sync", "--from-snapshot", path)
    for r in (dry, ran):
        check({x["key"] for x in r.of("added", "virus")} == {"Canine Example #2"}
              and [x["key"] for x in r.of("added", "rig")] == ["Booth 3"]
              and {x["key"] for x in r.of("refused", "virus")} == {"Lenti Example ", " Lenti Example"}
              and all("virus_name_ck" in x["detail"] and "not sent" in x["detail"]
                      for x in r.of("refused", "virus"))
              and {x["key"] for x in r.of("held", "virus")}
              == {"HSV Example", "hsv example", "aav9 example-gfp [LOT #1]"}
              and one(r.of("note", "virus"), "the name twice")["key"] == "Canine Example #2"
              and not r.of("reported", "virus") and not r.of("reported", "rig"),
              "the lists: %s\n%s" % (r.count(), r.text))
    check(q1("SELECT count(*) FROM lab.virus") == 4 and q1("SELECT count(*) FROM lab.rig") == 4,
          "what the lists wrote")
    ver = tool("verify", "--from-snapshot", path, "--sync-report", ran.csv)
    check(ver.code in (0, 1) and ver.rows, "verify of the lists did not run: %s" % ver.out)
    bad = {(r["kind"], r["key"]) for r in ver.rows if r["fails"] == "yes"}
    check(not {("virus", n) for n in ("Canine Example #2", "Lenti Example ", "HSV Example")} & bad
          and ("rig", "Booth 3") not in bad and ("rig", "A member's booth") not in bad,
          "verify of the lists: %s\n%s" % (bad, ver.text))
    bare = tool("verify", "--from-snapshot", saved(b))
    check({("virus", "Lenti Example "), ("virus", "HSV Example")}
          <= {(r["kind"], r["key"]) for r in bare.rows if r["fails"] == "yes"},
          "verify without the report passes names that are not there")
    # A name the sync added leaves the tab: said, not removed. A member's is not the log's.
    b = book.copy()
    b.rigs = [["Booth 2"]]
    before = contents(True)
    ran = sync(b)
    said = {(r["kind"], r["key"]) for r in ran.of("reported") if r["kind"] in ("virus", "rig")}
    check(said == {("rig", "Booth 1"), ("rig", "Booth 3"), ("virus", "Canine Example #2")}
          and all("no longer in the log" in r["detail"] for r in ran.of("reported", "rig")),
          "names that left the tabs: %s\n%s" % (said, ran.text))
    ver = tool("verify", "--from-snapshot", saved(b))
    bad = {(r["kind"], r["key"]) for r in ver.rows if r["fails"] == "yes"}
    check({("rig", "Booth 1"), ("rig", "Booth 3")} <= bad and ("rig", "A member's booth") not in bad,
          "verify of names that left the tab: %s" % bad)
    unwritten(before, "a sync after names left the tabs")
    # Retired by the owner: still the same name; nothing is added or made active again.
    q("UPDATE lab.rig SET is_active = false WHERE name = 'Booth 1' RETURNING 1")
    q("UPDATE lab.rig SET name = 'Booth two' WHERE name = 'Booth 2' RETURNING 1")
    before = contents(True)
    ran = sync(book)
    check(not ran.of("added", "rig") and not ran.of("reported", "rig", "Booth 1")
          and one(ran.of("held", "rig"), "a rig renamed in the database")["database"] == "Booth two"
          and not ran.of("reported", "rig", "Booth two"),
          "retired and renamed: %s\n%s" % (ran.count(), ran.text))
    unwritten(before, "a sync over a retired and a renamed rig")



def locked_project(book):
    """A new animal of a locked project is refused with the database's reason and comes in
    once the lock is removed; the rest of the log is synced meanwhile."""
    for n, project in ((60, "Tract tracing II"), (61, "Tone detection")):
        book.animals.append(dict(book.animal(34), id="SUBJ-ID-%d" % n, litter="LITTER-ID-9",
                                 project=project))
    as_member("SELECT lab.fn_lock_project(project_id, 'published') FROM lab.project "
              "WHERE name = 'Tract tracing II'")
    ran = sync(book)
    refused = one(ran.of("refused"), "an animal of a locked project")
    check(ran.code == 1 and (refused["key"], refused["sqlstate"]) == ("SUBJ-ID-60", "CLB13")
          and "the project is locked" in refused["detail"] and "published" in refused["detail"]
          and q("SELECT subject_id FROM lab.subject WHERE subject_id IN ('SUBJ-ID-60', 'SUBJ-ID-61')")
          == [("SUBJ-ID-61",)], "a locked project: %s\n%s" % (refused, ran.text))
    as_member("SELECT lab.fn_unlock_project(project_id) FROM lab.project_locked")
    ran = sync(book)
    check(ran.code == 0 and "SUBJ-ID-60" in {r["key"] for r in ran.of("added")},
          "after the unlock: %s\n%s" % (ran.count(), ran.text))


def never_destroys():
    """No statement of the tool deletes, retracts, withdraws or unsets."""
    sent = open(os.path.join(TOOLS, "master_log", "database.py"), encoding="utf-8").read()
    code = sent[sent.index("class ConnectionLost"):]
    check(not re.search(r"\b(DELETE|TRUNCATE|fn_retract|fn_unset_variable|"
                        r"fn_withdraw_protocol_assignment|_login\s*=\s*%s,)\b", code),
          "the tool can remove something")
    check(q1("SELECT count(*) FROM lab.row_history WHERE operation = 'DELETE'") == 0
          and q1("SELECT count(*) FROM lab.retraction WHERE retracted_login = %s", (SYNC,)) == 0
          and q1("SELECT count(*) FROM lab.variable_value WHERE op = 'unset' AND set_login = %s",
                 (SYNC,)) == 0, "the sync removed something")
    errors = q("SELECT * FROM lab.fn_check_integrity() WHERE severity = 'error' "
               "AND check_name <> 'subject_protocol_expired'")
    check(not errors, "the integrity report has errors: %s" % errors)


HISTORY = 0
for _role, _group in ((SYNC, "lab_log_sync"), (MEMBER, "lab_rw"), (READER, "lab_ro")):
    conn.execute("CREATE ROLE %s LOGIN PASSWORD '%s' IN ROLE %s" % (_role, PASSWORD, _group))
try:
    if q1("SELECT count(*) FROM lab.subject"):
        fail("the database has data: use a new one")
    conn.execute("INSERT INTO lab.person (full_name, role, db_login) VALUES "
                 "('Master log sync', 'scheduled task', %s), ('Mia Member', 'member', %s)",
                 (SYNC, MEMBER))
    the_book = Book()
    the_switch(the_book)
    live_args = reading_google(the_book)
    as_published(the_book)
    first_connection(the_book)
    kept_snapshots(the_book)
    preconditions(the_book)
    logins(the_book)
    HISTORY = q1("SELECT count(*) FROM lab.row_history")
    first_sync(the_book, live_args)
    again(the_book)
    corrected(the_book)
    earlier = changed_in_the_sheet(the_book)
    changed_in_the_database(the_book)
    only_reported(the_book, earlier)
    identity(the_book)
    renamed(the_book)
    cells_held(the_book)
    locked_project(the_book)
    unreadable_dates(the_book)
    interrupted(the_book)
    named_as_the_sync(the_book)
    the_lists(the_book)
    read_again(the_book)
    never_destroys()
finally:
    server.shutdown()
    for _role in (SYNC, MEMBER, READER):
        conn.execute("DROP ROLE %s" % _role)
    shutil.rmtree(TMP, ignore_errors=True)
print("check_master_log_sync: OK (%d assertions, %d runs of the tool)" % (N_ASSERTS, RUNS))

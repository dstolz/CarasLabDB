"""Check the wiki's pages (wiki/) against each other and against this repository.

    python tests/check_wiki.py [--wiki DIR] [--self-test]

wiki/ holds the pages of the GitHub wiki, one Markdown file per page, and
help-topics.json, the map from a help topic to the page and heading the web
pages link to. Standard library only; no database and no network. Checked:

1. every link to a wiki page, [text](Page), (Page#anchor) or (#anchor), and
   every https link to this wiki, names a page here and a heading of it;
2. every topic of help-topics.json names a page and a heading. A heading that
   is a topic is letters, digits and single spaces only, and is not repeated
   on its page, so its anchor is never in doubt and never gets a number;
3. every link to a file of this repository names a file that exists and, in a
   Markdown file, a heading that exists;
4. every page is linked from _Sidebar.md and from Home.md, has one first-level
   heading, on its first line, and is named with letters, digits and hyphens;
5. everything the wiki quotes from a page is still there. In the wiki, bold is
   a label to press and italic is text the page shows, so each bold or italic
   phrase is in LABELS, with the file and the text that prove it, or in PLAIN
   (emphasis and ordinary words). Each key in backticks is in KEYS. An entry no
   page uses any more fails too, so the lists stay as long as they have to be;
6. no line holds what must not be public: an IPv4 address, a Google document,
   a long random id, an e-mail address; and an animal's id is an example
   (SUBJ-ID-0123);
7. the pages' tables of help topics (HELP_TOPICS in forms.js, TOPICS in the
   dashboard) say what help-topics.json says: the same base, page and heading;
   each holds every topic of its own (forms.*, dashboard.*), a page uses no
   topic its table lacks, and a topic of its own that it uses nowhere is in
   UNUSED_TOPICS with the reason.

--wiki DIR checks another copy of the folder (against this repository).
--self-test breaks copies of the folder in a temporary directory and requires
each fault to be found. The slug rule is tested on known cases in every run.

Prints "check_wiki: OK (...)" and exits 0, or one line per fault and exits 1.
"""
import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.parse

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = "https://github.com/dstolz/CarasLabDB"
BRANCH = "master"
TOPICS = "help-topics.json"
TOPICS_FORMAT = "caraslabdb-help-topics/1"

FORMS_JS = "web/forms/forms.js"
FORMS_HTML = "web/forms/forms.html"
FORMS_PY = "web/forms/server.py"
DASH = "web/lab-dashboard.html"
LIVE = "web/live/lab-dashboard-live.html"
NAS_DOC = "design_docs/nas-import.md"

DASH_PY = "web/live/server.py"
BUILD_LIVE = "web/live/build_live_page.py"
SCHEMA = "design_docs/schema.sql"

# The web pages' help links: (name, the file with the table, the files that use
# topics, the topics that are all the page's own, the server's file).
HELP_PAGES = [
    ("forms", FORMS_JS, (FORMS_JS, FORMS_HTML), "forms", FORMS_PY),
    ("dashboard", DASH, (DASH, BUILD_LIVE), "dashboard", DASH_PY),
]
# A topic of a page's own that the page links to nowhere, and why.
UNUSED_TOPICS = {
    "forms": "the same page as forms.enter; every view links its own topic",
}
TABLE = re.compile(r"// HELP-TOPICS\n(.*?)// HELP-TOPICS-END\n", re.S)
ENTRY = re.compile(r"""^\s*["']([a-z.-]+)["']:\s*["']([^"']*)["'],?\s*$""", re.M)
USED = re.compile(r"""(?<![\w.])["']((?:forms|dashboard|transition|admin|agent|glossary)(?:\.[a-z]+(?:-[a-z]+)*)+|dashboard)["']""")
NOT_TOPICS = (".js", ".css", ".html", ".json")

# (phrase in the wiki, file, text the file must contain). The text is longer
# than the phrase where the phrase alone would be found anywhere.
LABELS = [
    # the forms page: header, tabs, sign-in, Unsent
    ("Help", FORMS_HTML, 'title="Help on the lab\'s wiki for what is on this page (F1)" hidden>Help<'),
    ("Sign in", FORMS_HTML, '<button type="submit" class="primary">Sign in</button>'),
    ("Sign out", FORMS_HTML, 'id="btn-logout" class="ghost" hidden>Sign out<'),
    ("Enter data", FORMS_HTML, 'title="Alt+1">Enter data<'),
    ("Templates", FORMS_HTML, 'title="Alt+2">Templates<'),
    ("Unsent", FORMS_HTML, 'title="Alt+3">Unsent <'),
    ("Colony", FORMS_HTML, '(Alt+4)">Colony<'),
    ("Subject", FORMS_HTML, '<label class="grow">Subject'),
    ("Send now", FORMS_HTML, ">Send now<"),
    ("Download (JSON)", FORMS_HTML, ">Download (JSON)<"),
    ("Download (CSV)", FORMS_HTML, ">Download (CSV)<"),
    ("Import (JSON)…", FORMS_HTML, ">Import (JSON)…<"),
    ("Server unreachable", FORMS_JS, '"Server unreachable"'),
    ("Offline:", FORMS_JS, 'text: "Offline:"'),
    ("The login or password is not right.", FORMS_PY, "The login or password is not right."),
    ("Sign in with your own lab login, not an administrator's.", FORMS_PY,
     "Sign in with your own lab login, not an administrator's."),
    ("is not a lab member's login", FORMS_PY, "is not a lab member's login"),
    ("You are signed out.", FORMS_PY, "You are signed out."),
    ("This browser has signed in again since this page did", FORMS_PY,
     "This browser has signed in again since this page did"),
    ("may read but not record data", FORMS_PY, "may read but not record data."),
    ("Projects…", FORMS_HTML, 'id="btn-projects"'),
    ("Lock…", FORMS_JS, 'lock ? "Unlock…" : "Lock…"'),
    ("Unlock…", FORMS_JS, 'lock ? "Unlock…" : "Lock…"'),
    ("Lock", FORMS_JS, 'lock ? "Unlock" : "Lock"'),
    ("Unlock", FORMS_JS, 'lock ? "Unlock" : "Lock"'),
    ("the project is locked, nothing in it can be changed", SCHEMA, "'the project is locked, nothing in it can be changed: %s'"),
    ("waiting", FORMS_JS, 'it.attempts ? "waiting ("'),
    ("refused", FORMS_JS, '"refused: "'),
    ("set aside", FORMS_JS, 'class: "chip warn", text: "set aside"'),
    ("imported", FORMS_JS, 'text: "imported"'),
    ("Check and send…", FORMS_JS, 'text: "Check and send…"'),
    ("See what changed and decide…", FORMS_JS, '"See what changed and decide…"'),
    ("See both notes and decide…", FORMS_JS, '"See both notes and decide…"'),
    ("Discard", FORMS_JS, '"Discard", "forms.unsent.discard")'),
    # filling in
    ("No subject matches.", FORMS_JS, '"No subject matches."'),
    ("This subject has an endpoint event", FORMS_JS, "This subject has an endpoint event."),
    ("Fill in", FORMS_JS, 'text: "Fill in"'),
    ("Add a form from a template…", FORMS_JS, 'text: "Add a form from a template…"'),
    ("Add", FORMS_JS, 'text: "Add", disabled'),
    ("Retire", FORMS_JS, '? "Use again" : "Retire"'),
    ("Use again", FORMS_JS, '? "Use again" : "Retire"'),
    ("Use v2", FORMS_JS, "`Use v${f.latest_version}`"),
    ("Version…", FORMS_JS, 'text: "Version…"'),
    ("Continue on version 2…", FORMS_JS, "`Continue on version ${now}…`"),
    ("Save as version 1", FORMS_JS, "`Save as version ${was}`"),
    ("Add them to the note", FORMS_JS, 'text: "Add them to the note"'),
    ("not on v1", FORMS_JS, "`not on v${e.form_version}`"),
    ("added later", FORMS_JS, 'text: "added later"'),
    ("Fields added since version 1", FORMS_JS, "`Fields added since version ${bundle.version} ("),
    ("has no body-weight field", FORMS_JS, "of that form has no body-weight field"),
    ("Someone changed the version of", FORMS_PY, "Someone changed the version of %s since"),
    ("Session date and time", FORMS_JS, 'text: "Session date and time"'),
    ("Session label", FORMS_JS, 'text: "Session label"'),
    ("happens twice on", FORMS_JS, "happens twice on"),
    ("does not happen on", FORMS_JS, "does not happen on"),
    ("is not a plain decimal number", FORMS_JS, "is not a plain decimal number"),
    ("which a spreadsheet opening the CSV would run as a formula", FORMS_JS,
     "which a spreadsheet opening the CSV would run as a formula"),
    ("Tags", FORMS_JS, 'for: "f-tags", text: "Tags"'),
    ("Save (Ctrl+S)", FORMS_JS, '"Save (Ctrl+S)"'),
    ("Clear", FORMS_JS, 'text: "Clear"'),
    ("Saved.", FORMS_JS, '"Correction saved" : "Saved"'),
    ("Kept in this browser", FORMS_JS, "`Kept in this browser (offline)."),
    ("Not saved", FORMS_JS, "`Not saved${what()}: "),
    ("Not saved.", FORMS_JS, '"Not saved. "'),
    ("Discard what you typed?", FORMS_JS, '"Discard what you typed?"'),
    ("Stay on the form", FORMS_JS, 'stay: "Stay on the form"'),
    ("Stay on the template", FORMS_JS, 'stay: "Stay on the template"'),
    ("Discard it", FORMS_JS, 'text: "Discard it"'),
    ("CSV file is waiting to be rewritten", FORMS_JS, "CSV file is waiting to be rewritten"),
    ("This entry was filled in on version … of the form", FORMS_PY, "This entry was filled in on version %d of the form"),
    # entries: correct, note, tags, withdraw
    ("Entries on this form", FORMS_JS, "`Entries on this form ("),
    ("Correct", FORMS_JS, 'text: "Correct"'),
    ("Note", FORMS_JS, 'text: "Note", title: "Change the note (Ctrl+E)"'),
    ("history", FORMS_JS, 'text: "history"'),
    ("Withdraw", FORMS_JS, 'text: "Withdraw"'),
    ("corrected", FORMS_JS, 'text: "corrected"'),
    ("Save correction (Ctrl+S)", FORMS_JS, '"Save correction (Ctrl+S)"'),
    ("Cancel correction", FORMS_JS, 'text: "Cancel correction"'),
    ("Replace it with mine", FORMS_JS, 'text: "Replace it with mine"'),
    ("Keep the note as it is now", FORMS_JS, 'text: "Keep the note as it is now"'),
    ("Replace them with mine", FORMS_JS, '"Replace them with mine"'),
    ("Keep the tags as they are now", FORMS_JS, '"Keep the tags as they are now"'),
    ("Decide later", FORMS_JS, 'text: "Decide later"'),
    ("The note was changed meanwhile", FORMS_JS, '"The note was changed meanwhile"'),
    ("Someone changed the tags of this entry meanwhile", FORMS_JS, "Someone changed the tags of this entry meanwhile"),
    # plot, baseline
    ("Plot over sessions", FORMS_JS, 'text: "Plot over sessions"'),
    ("Field", FORMS_JS, 'for: "plot-var" }, "Field"'),
    ("All subjects", FORMS_JS, '"All subjects"'),
    ("Mean of subjects", FORMS_JS, '"Mean of subjects"'),
    ("Other projects too", FORMS_JS, '"Other projects too"'),
    ("n", FORMS_JS, 'text: "n"'),
    ("Values", FORMS_JS, 'text: "Values"'),
    ("Set…", FORMS_JS, '"Change…" : "Set…"'),
    ("Change…", FORMS_JS, '"Change…" : "Set…"'),
    ("Set baseline", FORMS_JS, 'text: "Set baseline"'),
    ("Weight being entered (not saved)", FORMS_JS, '"Weight being entered (not saved)"'),
    ("not compared:", FORMS_JS, "· not compared: "),
    # the Colony tab
    ("Add protocol…", FORMS_JS, 'text: "Add protocol…"'),
    ("Edit…", FORMS_JS, 'text: "Edit…"'),
    ("expired", FORMS_JS, 'text: "expired"'),
    ("Approved numbers…", FORMS_JS, 'text: "Approved numbers…"'),
    ("Reload", FORMS_JS, 'text: "Reload", title: "Read the colony again"'),
    ("over by 2", FORMS_JS, "`over by ${"),
    ("Assign a protocol…", FORMS_JS, 'text: "Assign a protocol…"'),
    ("Move…", FORMS_JS, 'text: "Move…"'),
    ("Withdraw…", FORMS_JS, 'text: "Withdraw…"'),
    ("Full assignment log", FORMS_JS, '"Full assignment log"'),
    ("Add pair…", FORMS_JS, 'text: "Add pair…"'),
    ("Retired on", FORMS_JS, '"Retired on ('),
    ("Add litter…", FORMS_JS, 'text: "Add litter…"'),
    ("How many to register", FORMS_JS, '"How many to register"'),
    ("Add pups…", FORMS_JS, 'text: "Add pups…"'),
    ("The colony has been read again", FORMS_JS, "The colony has been read again"),
    ("not recorded", FORMS_JS, 'text: "not recorded"'),
    # the Templates tab
    ("New template", FORMS_JS, 'text: "New template"'),
    ("Edit", FORMS_JS, 'text: "Edit"'),
    ("Copy", FORMS_JS, 'text: "Copy"'),
    ("Top of the form", FORMS_JS, 'text: "Top of the form"'),
    ("+ Info item", FORMS_JS, 'text: "+ Info item"'),
    ("+ Variable", FORMS_JS, 'text: "+ Variable"'),
    ("+ Field", FORMS_JS, 'text: "+ Field"'),
    ("+ Section", FORMS_JS, 'text: "+ Section"'),
    ("+ Instruction", FORMS_JS, 'text: "+ Instruction"'),
    ("Checks", FORMS_JS, 'text: "Checks"'),
    ("Preview", FORMS_JS, 'text: "Preview"'),
    ("Body weight (compared with the baseline)", FORMS_JS, '"Body weight (compared with the baseline)"'),
    ("Publish (Ctrl+S)", FORMS_JS, 'text: "Publish (Ctrl+S)"'),
    ("Version note", FORMS_JS, '"Version note"'),
    ("Go back to the template", FORMS_JS, 'text: "Go back to the template"'),
    ("Publish it as it is", FORMS_JS, 'text: "Publish it as it is"'),
    ("Changes from v1", FORMS_JS, "`Changes from v${b.version} `"),
    ("The template was changed meanwhile", FORMS_JS, 'text: "The template was changed meanwhile"'),
    ("Go on from version 2", FORMS_JS, "`Go on from version ${now.version}`"),
    ("Open version 2 instead", FORMS_JS, "`Open version ${now.version} instead`"),
    ("Versions", FORMS_JS, 'openVersions(f.name), text: "Versions"'),
    ("Show", FORMS_JS, 'showVersion(r.version), text: "Show"'),
    ("What changed", FORMS_JS, 'text: "What changed"'),
    ("Versions in use", FORMS_JS, 'text: "Versions in use"'),
    ("Move", FORMS_JS, 'text: "Move", onclick'),
    ("Tags on every entry", FORMS_JS, 'text: "Tags on every entry"'),
    ("Add tag", FORMS_JS, 'text: "Add tag"'),
    # the dashboard: header, tabs, filters
    ("↻ Refresh", LIVE, ">↻ Refresh<"),
    ("Live database", LIVE, "'Live database'"),
    ("Synthetic sample data", DASH, "Synthetic sample data<"),
    ("Could not load data", LIVE, ">Could not load data<"),
    ("Retry", LIVE, ">Retry<"),
    ("Go to a subject or project…", DASH, 'placeholder="Go to a subject or project…"'),
    ("Overview", DASH, 'data-view="overview">Overview<'),
    ("Projects", DASH, 'data-view="projects">Projects <'),
    ("Subjects", DASH, 'data-view="subjects">Subjects <'),
    ("Sessions", DASH, 'data-view="sessions">Sessions <'),
    ("Event log", DASH, 'data-view="events">Event log <'),
    ("Artifacts", DASH, 'data-view="artifacts">Artifacts <'),
    ("Variables", DASH, 'data-view="variables">Variables <'),
    ("Table", DASH, 'data-mode="table">Table<'),
    ("Tree", DASH, 'data-mode="tree">Tree<'),
    ("Active only", DASH, 'id="f-active" checked> Active only<'),
    ("Reset filters", DASH, ">Reset filters<"),
    ("None in the current selection.", DASH, "None in the current selection."),
    # the Overview
    ("Needs attention", DASH, 'id="attention-title">Needs attention<'),
    ("Not judged", DASH, "<summary>Not judged: "),
    ("list", DASH, ">list ${"),
    ("examples", DASH, ">examples</button>"),
    ("Recently active", DASH, "<h3>Recently active</h3>"),
    ("Server activity →", DASH, ">Server activity →</a>"),
    ("Enter data →", DASH, ">Enter data →</a>"),
    ("System status", DASH, 'id="status-title">System status<'),
    ("Integrity", DASH, "<h3>Integrity</h3>"),
    ("Summary figures", DASH, "</span> Summary figures <"),
    ("ok", DASH, "ok:['st-ok','ok']"),
    ("failed", DASH, "failed:['st-failed','failed']"),
    ("overdue", DASH, "overdue:['st-overdue','overdue']"),
    ("not reporting", DASH, "notrep:['st-notrep','not reporting']"),
    ("off", DASH, "off:['st-off','off']"),
    ("running", DASH, "running:['st-running','running']"),
    ("no search yet", DASH, "info:['st-info','no search yet']"),
    ("warnings", DASH, "warning:['st-warning','warnings']"),
    ("Database backup", DASH, "backup:'Database backup'"),
    ("Backup check", DASH, "backup_check:'Backup check'"),
    ("Backup check, second copy", DASH, "backup_copy_check:'Backup check, second copy'"),
    ("Restore drill", DASH, "restore_drill:'Restore drill'"),
    ("Backups", DASH, "<b>Backups</b>"),
    ("Backup status →", DASH, "backupLink('Backup status →')"),
    ("What was reported", DASH, "section('reported','What was reported'"),
    ("Backup sets kept", DASH, "section('sets','Backup sets kept'"),
    ("Point-in-time recovery", DASH, "section('pitr','Point-in-time recovery'"),
    ("What these backups do not hold", DASH, "section('notin','What these backups do not hold'"),
    ("The tasks, as written", DASH, "section('tasks','The tasks, as written'"),
    ("NAS search", DASH, "<h4>NAS search</h4>"),
    ("missing", DASH, '<option value="missing">'),
    ("mismatch", DASH, '<option value="mismatch">'),
    ("unverified", DASH, '<option value="unverified">'),
    # dialogs, pages, activity
    ("🔗 Link", DASH, ">🔗 Link<"),
    ("Record not found", DASH, "'Record not found'"),
    ("Upstream (inputs)", DASH, "<h4>Upstream (inputs)</h4>"),
    ("Downstream (derived)", DASH, "<h4>Downstream (derived)</h4>"),
    ("endpointed", DASH, ">endpointed</span>"),
    ("Edit on the forms page →", DASH, "'Edit on the forms page →'"),
    ("Add litter →", DASH, ">Add litter →</a>"),
    ("On this page", DASH, "On this page"),
    ("Details", DASH, "section('details','Details'"),
    ("Protocols", DASH, "section('protocols',`Protocols ("),
    ("Weight", DASH, "section('weight',`Weight ("),
    ("Variables over time", DASH, "section('plot','Variables over time'"),
    ("Form entries", DASH, "section('entries',`Form entries ("),
    ("Events", DASH, "section('events',`Events ("),
    ("Files", DASH, "section('files',`Files ("),
    ("Subject variables", DASH, "section('subject-variables',`Subject variables ("),
    ("Forms in use", DASH, "section('forms',`Forms in use ("),
    ("About the project", DASH, "section('about','About the project'"),
    ("via", DASH, ">via ${esc("),
    ("Variable", DASH, '"vp-field">Variable <'),
    ("Date", DASH, 'data-axis="date">Date<'),
    ("Highlight", DASH, '"vp-field">Highlight <'),
    ("Export data…", DASH, "</svg>Export data…</button>"),
    ("Export a project…", DASH, ">Export a project…</button>"),
    ("Export project data", DASH, "'Export project data'"),
    ("Event types", DASH, "pick('types','Event types'"),
    ("File roles", DASH, "pick('roles','File roles'"),
    ("All", DASH, 'data-all="1">All</button>'),
    ("None", DASH, 'data-all="">None</button>'),
    ("Find…", DASH, 'placeholder="Find…"'),
    ("Tag filter", DASH, '"act-field">Tag filter <'),
    ("Include corrected and withdrawn rows", DASH, "> Include corrected and withdrawn rows, marked as such<"),
    ("Tables", DASH, "<legend>Tables</legend>"),
    ("Excel workbook (.xlsx)", DASH, "'Excel workbook (.xlsx)'"),
    ("CSV files (.zip)", DASH, "'CSV files (.zip)'"),
    ("One CSV file (.csv)", DASH, "'One CSV file (.csv)'"),
    ("PDF report", DASH, "'PDF report'"),
    ("Save as PDF", DASH, "choose “Save as PDF” in the print window"),
    ("About", DASH, "title:'About'"),
    ("CSV", DASH, 'as CSV">CSV</button>'),
    ("Search", DASH, '"act-field">Search <'),
    ("User", DASH, '"act-field">User <'),
    ("Activity", DASH, '"act-field">Activity <'),
    ("From", DASH, '"act-field">From <'),
    ("To", DASH, '"act-field">To <'),
    ("Sort", DASH, '"act-field">Sort <'),
    ("Reset", DASH, ">Reset</button>"),
    ("When", DASH, "['when','When']"),
    # the MATLAB app is another repository: its label as this one's document has it
    ("Scan directories…", NAS_DOC, '"Scan directories…" in the toolbar of the MATLAB app'),
]

# Emphasis and ordinary words, not quoted from a page.
PLAIN = {
    "Choosing the variable matters.",
    "Do not edit the file, and do not keep it open.",
    "Move or rename registered files only through the MATLAB app",
    "The entries are in this browser on this computer only.",
    "While the lab still keeps its master log in the Google Sheet, colony facts are entered there and not here.",
    "the Google Sheet only",
    "Which gerbils on the daily check have no entry this week?",
    "held", "lineage", "error", "warning",
}

# Keys, each with the file and the text of the code that handles it.
KEYS = {
    "Ctrl+S": (FORMS_JS, 'ctrl && (e.key === "s"'),
    "Ctrl+K": (FORMS_JS, 'ctrl && (e.key === "k"'),
    "Ctrl+E": (FORMS_JS, 'ctrl && (e.key === "e"'),
    "Ctrl+O": (FORMS_JS, 'ctrl && !e.altKey && (e.key === "o"'),
    "Ctrl+?": (FORMS_JS, 'ctrl && (e.key === "?"'),
    "F1": (FORMS_JS, 'e.key === "F1"'),
    "Alt+P": (FORMS_JS, 'e.altKey && !ctrl && (e.code === "KeyP"'),
    "Alt+1": (FORMS_JS, 'Object.keys(VIEWS)[Number(digit) - 1]'),
    "Alt+2": (FORMS_JS, 'Object.keys(VIEWS)[Number(digit) - 1]'),
    "Alt+3": (FORMS_JS, 'Object.keys(VIEWS)[Number(digit) - 1]'),
    "Alt+4": (FORMS_JS, 'Object.keys(VIEWS)[Number(digit) - 1]'),
    "Cmd": (FORMS_JS, "e.ctrlKey || e.metaKey"),
    "Ctrl": (FORMS_JS, "e.ctrlKey || e.metaKey"),
    "←": (FORMS_JS, '"← → Home End"'),
    "→": (FORMS_JS, '"← → Home End"'),
    "Home": (FORMS_JS, '"← → Home End"'),
    "End": (FORMS_JS, '"← → Home End"'),
    "↑": (FORMS_JS, '"↑ ↓ Enter"'),
    "↓": (FORMS_JS, '"↑ ↓ Enter"'),
    "Enter": (FORMS_JS, '"↑ ↓ Enter"'),
    "Esc": (FORMS_JS, '["Esc", "Close a dialog'),
    "?": (DASH, "if(e.key==='?')"),
    "1": (DASH, "e.key>='1' && e.key<='8'"),
    "8": (DASH, "e.key>='1' && e.key<='8'"),
    "g": (DASH, "if(e.key==='g')"),
    "a": (DASH, "if(e.key==='a')"),
    "b": (DASH, "if(e.key==='b')"),
    "s": (DASH, "if(e.key==='s')"),
    "e": (DASH, "if(e.key==='e')"),
    "/": (DASH, "if(e.key==='/')"),
    "#": (DASH, "if(e.key==='#')"),
    "f": (DASH, "if(e.key==='f')"),
    "r": (LIVE, "if(e.key==='r')"),
    "o": (DASH, "e.key==='o'"),
    "p": (DASH, "if(e.key==='p'"),
    "c": (DASH, "e.key==='c'"),
    "t": (DASH, "if(e.key==='t')"),
}
KEY_LIKE = re.compile(r"^(?:(?:Ctrl|Alt|Shift|Cmd|Option)(?:\+.+)?|F[0-9]{1,2}|Esc|Enter|Tab|Home|End|[←→↑↓]|[A-Za-z0-9/#?])$")

FORBIDDEN = [
    ("an IPv4 address", re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")),
    ("a Google document", re.compile(r"docs\.google\.com|drive\.google\.com", re.I)),
    ("a long random id", re.compile(r"(?<![A-Za-z0-9_-])(?=[A-Za-z_-]*\d)(?=[^A-Z]*[A-Z])[A-Za-z0-9_-]{40,}(?![A-Za-z0-9_-])")),
    ("an e-mail address", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")),
    ("an animal's id that is not the example", re.compile(r"SUBJ-ID-(?!0123(?!\d))\d+")),
]

FENCE = re.compile(r"^ {0,3}(```+|~~~+)")
HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
LINK = re.compile(r"(?<!!)\[((?:[^\[\]]|\[[^\[\]]*\])*)\]\(([^()\s]*)\)")
BOLD = re.compile(r"\*\*(.+?)\*\*", re.S)
ITALIC = re.compile(r"(?<![\w*\\])\*([^*\s](?:[^*]*?[^*\s])?)\*(?![\w*])", re.S)
CODE = re.compile(r"`([^`\n]+)`")


# ---------------------------------------------------------------------------
# GitHub's anchor of a heading
# ---------------------------------------------------------------------------
def slug(heading):
    """The anchor GitHub makes from a heading's Markdown text, before it is
    numbered: its visible text in lower case, every character dropped that is
    no letter, digit, _, - or space, each space then a hyphen."""
    text = LINK.sub(r"\1", heading)
    parts = re.split(r"(`[^`]*`)", text)        # emphasis marks inside code are text
    parts = [p[1:-1] if p.startswith("`") and p.endswith("`") and len(p) > 1
             else re.sub(r"(?<!\w)_([^_]+)_(?!\w)", r"\1", p.replace("*", "")) for p in parts]
    text = "".join(parts).strip().lower()
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def anchors(markdown):
    """[(level, heading text, anchor)] of a Markdown text, headings in code
    blocks left out; a repeated anchor gets -1, -2, ... as GitHub numbers it."""
    out, used, fence = [], {}, None
    for line in markdown.splitlines():
        m = FENCE.match(line)
        if fence:
            if m and m.group(1).startswith(fence):
                fence = None
            continue
        if m:
            fence = m.group(1)
            continue
        h = HEADING.match(line)
        if not h:
            continue
        base = anchor = slug(h.group(2))
        while anchor in used:
            used[base] += 1
            anchor = "%s-%d" % (base, used[base])
        used[anchor] = 0
        out.append((len(h.group(1)), h.group(2), anchor))
    return out


def slug_cases():
    cases = [
        ("1.5 Network access: `pg_hba.conf` and Windows Firewall", "15-network-access-pg_hbaconf-and-windows-firewall"),
        ("7. Renaming a subject (who may run `lab.fn_rename_subject`)", "7-renaming-a-subject-who-may-run-labfn_rename_subject"),
        ("Variables — User-Defined Named Values", "variables--user-defined-named-values"),
        ("Artifacts & provenance", "artifacts--provenance"),
        ("What the *colours* **mean**", "what-the-colours-mean"),
        ("See [the guide](forms.md#x) first", "see-the-guide-first"),
        ("\"No Docker\" fallback", "no-docker-fallback"),
        ("Größe", "größe"),
    ]
    bad = ["slug(%r) is %r, not %r" % (h, slug(h), want) for h, want in cases if slug(h) != want]
    got = [a for _, _, a in anchors("# A\n## B\n```sh\n# not a heading\n```\n## B\n### B\n## B 1\n#not one\n")]
    if got != ["a", "b", "b-1", "b-2", "b-1-1"]:
        bad.append("anchors() numbers repeated headings as %r" % got)
    return bad


# ---------------------------------------------------------------------------
# The checks
# ---------------------------------------------------------------------------
def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class Wiki:
    def __init__(self, folder):
        self.folder = folder
        self.faults = []
        self.pages = {f[:-3]: read(os.path.join(folder, f))
                      for f in sorted(os.listdir(folder)) if f.endswith(".md")}
        self.anchors = {p: {a for _, _, a in anchors(t)} for p, t in self.pages.items()}
        self.repo_anchors = {}
        self.sources = {}
        self.counts = {"links": 0, "topics": 0, "labels": 0, "keys": 0}

    def fault(self, where, what):
        self.faults.append("%s: %s" % (where, what))

    def source(self, path):
        if path not in self.sources:
            self.sources[path] = read(os.path.join(REPO, *path.split("/")))
        return self.sources[path]

    # ---------------------------------------------------------------- links
    def page_link(self, page, target):
        """The page a link of PAGE goes to, or None when it is no wiki link."""
        name, _, anchor = target.partition("#")
        name = name or page
        if name not in self.pages or name.startswith("_"):
            self.fault(page, "the link (%s) names no page of the wiki" % target)
            return None
        if "#" in target and anchor not in self.anchors[name]:
            self.fault(page, "the link (%s) names no heading of %s" % (target, name))
        return name

    def repo_link(self, page, url):
        m = re.match(re.escape(SITE) + r"/(blob|tree)/([^/]+)/([^#?]*)(?:#(.*))?$", url)
        if not m:
            self.fault(page, "%s is not a link to a file (blob/%s/...) or folder (tree/%s/...)" % (url, BRANCH, BRANCH))
            return
        kind, branch, path, anchor = m.groups()
        path = urllib.parse.unquote(path)
        full = os.path.join(REPO, *path.split("/"))
        if branch != BRANCH:
            self.fault(page, "%s is on %s, not on %s" % (url, branch, BRANCH))
        if ".." in path.split("/") or not (os.path.isfile(full) if kind == "blob" else os.path.isdir(full)):
            self.fault(page, "%s: there is no %s %s" % (url, "file" if kind == "blob" else "folder", path))
            return
        if anchor is None:
            return
        if not path.endswith(".md"):
            self.fault(page, "%s: an anchor is checked in Markdown files only" % url)
            return
        if path not in self.repo_anchors:
            self.repo_anchors[path] = {a for _, _, a in anchors(read(full))}
        if urllib.parse.unquote(anchor) not in self.repo_anchors[path]:
            self.fault(page, "%s: %s has no such heading" % (url, path))

    def check_links(self):
        linked = {}
        for page, text in self.pages.items():
            bare = CODE.sub("", text)
            if re.search(r"\]\([^)]*\s", bare) or re.search(r"^\s*\[[^\]]+\]:", bare, re.M):
                self.fault(page, "a link with a space, a title or a reference is not checked: write [text](target)")
            for _, target in LINK.findall(text):
                self.counts["links"] += 1
                if target.startswith(SITE + "/wiki"):
                    rest = target[len(SITE + "/wiki"):].lstrip("/") or "Home"
                    self.page_link(page, rest)
                elif target.startswith(SITE + "/"):
                    self.repo_link(page, target)
                elif re.match(r"https://", target):
                    continue            # another site: not looked up, there is no network here
                elif re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", target) or target.startswith("/"):
                    self.fault(page, "the link (%s) is neither https nor a wiki page" % target)
                else:
                    to = self.page_link(page, target)
                    if to:
                        linked.setdefault(page, set()).add(to)
        for page, text in self.pages.items():
            if page.startswith("_"):
                continue
            for index in ("_Sidebar", "Home"):
                if page != "Home" and page not in linked.get(index, ()):
                    self.fault(page, "%s.md does not link this page" % index)
            if not re.match(r"^[A-Za-z0-9]+(-[A-Za-z0-9]+)*$", page):
                self.fault(page, "a page's name is letters, digits and hyphens")
            tops = [h for level, h, _ in anchors(text) if level == 1]
            if len(tops) != 1 or not text.startswith("# "):
                self.fault(page, "a page starts with its one first-level heading")

    # --------------------------------------------------------------- topics
    def check_topics(self):
        try:
            data = json.loads(read(os.path.join(self.folder, TOPICS)), object_pairs_hook=self.unique)
            topics = data["topics"]
            if data["format"] != TOPICS_FORMAT or data["base_url"] != SITE + "/wiki" or not topics:
                raise ValueError("format, base_url or topics is not as expected")
        except (OSError, ValueError, KeyError, TypeError) as e:
            self.fault(TOPICS, "cannot be used (%s)" % e)
            return
        for key, t in topics.items():
            self.counts["topics"] += 1
            where = "%s, %s" % (TOPICS, key)
            if not re.match(r"^[a-z]+(-[a-z]+)*(\.[a-z]+(-[a-z]+)*)*$", key):
                self.fault(where, "a key is lower-case words with - and .")
            if not isinstance(t, dict) or set(t) != {"page", "anchor", "label"}:
                self.fault(where, "a topic has page, anchor and label")
                continue
            if not isinstance(t["label"], str) or not re.match(r"^Help: \S.{0,58}\S$", t["label"]):
                self.fault(where, "the label is \"Help: ...\", at most 66 characters")
            if t["page"] not in self.pages or t["page"].startswith("_"):
                self.fault(where, "there is no page %s" % t["page"])
                continue
            if t["anchor"] is None:
                continue
            found = [h for _, h, a in anchors(self.pages[t["page"]]) if a == t["anchor"]]
            if not found:
                self.fault(where, "%s has no heading for #%s" % (t["page"], t["anchor"]))
            elif not re.match(r"^[A-Za-z0-9]+( [A-Za-z0-9]+)*$", found[0]):
                self.fault(where, "the heading \"%s\" is a topic, so it is letters, digits and single spaces" % found[0])
            elif slug(found[0]) != t["anchor"] or \
                    sum(slug(h) == t["anchor"] for _, h, _ in anchors(self.pages[t["page"]])) != 1:
                self.fault(where, "the heading \"%s\" is repeated on %s" % (found[0], t["page"]))

    @staticmethod
    def unique(pairs):
        if len({k for k, _ in pairs}) != len(pairs):
            raise ValueError("a key is there twice")
        return dict(pairs)

    # ---------------------------------------------- the web pages' help tables
    def check_help_tables(self):
        try:
            data = json.loads(read(os.path.join(self.folder, TOPICS)))
            topics = {k: t["page"] + ("#" + t["anchor"] if t["anchor"] else "") for k, t in data["topics"].items()}
        except (OSError, ValueError, KeyError, TypeError):
            return                                      # check_topics says so
        for name, table_file, files, own, server in HELP_PAGES:
            text = self.source(table_file)
            block = TABLE.search(text)
            if not block:
                self.fault(table_file, "has no table of help topics between // HELP-TOPICS and // HELP-TOPICS-END")
                continue
            table = dict(ENTRY.findall(block.group(1)))
            for key, to in table.items():
                if topics.get(key) != to:
                    self.fault(table_file, "the help table has %s -> %s, %s says %s" % (key, to, TOPICS, topics.get(key)))
            for key in topics:
                if (key == own or key.startswith(own + ".")) and key not in table:
                    self.fault(table_file, "the help table lacks %s" % key)
            if "%s;" % json.dumps(data["base_url"]) not in text and "'%s';" % data["base_url"] not in text:
                self.fault(table_file, "the default base of the help links is not %s" % data["base_url"])
            if "DEFAULT_HELP_URL = %s" % json.dumps(data["base_url"]) not in self.source(server):
                self.fault(server, "DEFAULT_HELP_URL is not %s" % data["base_url"])
            used = set()
            for path in files:
                rest = TABLE.sub("", self.source(path))
                used |= {k for k in USED.findall(rest) if not k.endswith(NOT_TOPICS)}
                used |= set(re.findall(r'data-help="([a-z.-]+)"', rest))
            for key in sorted(used - set(table)):
                self.fault(name, "the page uses the help topic %s, which its table lacks" % key)
            for key in sorted(k for k in table if k == own or k.startswith(own + ".")):
                if key not in used and key not in UNUSED_TOPICS:
                    self.fault(name, "no help link of the page goes to %s (link it, or say why in UNUSED_TOPICS)" % key)
                elif key in used and key in UNUSED_TOPICS:
                    self.fault(name, "%s is in UNUSED_TOPICS and is used" % key)
        live = TABLE.search(self.source(LIVE))
        dash = TABLE.search(self.source(DASH))
        if not (live and dash and live.group(1) == dash.group(1)):
            self.fault(LIVE, "its help table is not the offline page's: regenerate it")

    # --------------------------------------------------------------- labels
    def check_labels(self):
        proofs = {}
        for phrase, path, text in LABELS:
            proofs.setdefault(phrase, []).append(path)
            self.counts["labels"] += 1
            if text not in self.source(path):
                self.fault("LABELS", "\"%s\": %s no longer contains %r; correct the wiki and this list" % (phrase, path, text))
        for key, (path, text) in KEYS.items():
            self.counts["keys"] += 1
            if text not in self.source(path):
                self.fault("KEYS", "%s: %s no longer contains %r; correct the wiki and this list" % (key, path, text))
        used, used_keys = set(), set()
        for page, text in self.pages.items():
            if page.startswith("_"):
                continue
            text = LINK.sub(r"\1", re.sub(r"^> ?", "", text, flags=re.M))
            for k in CODE.findall(text):
                if KEY_LIKE.match(k):
                    used_keys.add(k)
                    if k not in KEYS:
                        self.fault(page, "the key `%s` is not in KEYS" % k)
            text = CODE.sub("`", text)
            # paragraph by paragraph (a table row or list item is one), so that
            # a stray mark cannot pair with one far away
            for block in re.split(r"\n\s*\n|\n(?=\s*(?:[-|]|\d+\.)\s)", text):
                quoted = BOLD.findall(block) + ITALIC.findall(BOLD.sub("", block))
                for q in quoted:
                    q = " ".join(q.split())
                    known = [x for x in (q, q.rstrip(".")) if x in proofs or x in PLAIN]
                    if known:
                        used.add(known[0])
                    else:
                        self.fault(page, "\"%s\" is bold or italic, and in neither LABELS nor PLAIN" % q)
        for phrase in sorted((set(proofs) | PLAIN) - used):
            self.fault("LABELS", "no page uses \"%s\" any more: take it out of the list" % phrase)
        for key in sorted(set(KEYS) - used_keys):
            self.fault("KEYS", "no page names `%s` any more: take it out of the list" % key)

    # ------------------------------------------------------------ forbidden
    def check_forbidden(self):
        for name in sorted(os.listdir(self.folder)):
            path = os.path.join(self.folder, name)
            if not os.path.isfile(path) or not (name.endswith(".md") or name == TOPICS):
                self.fault(name, "wiki/ holds the pages (*.md) and %s only" % TOPICS)
                continue
            for n, line in enumerate(read(path).splitlines(), 1):
                for what, pattern in FORBIDDEN:
                    if pattern.search(line):
                        self.fault("%s:%d" % (name, n), "holds %s: %s" % (what, pattern.search(line).group(0)))

    def check(self):
        for needed in ("Home", "_Sidebar", "_Footer"):
            if needed not in self.pages:
                self.fault("wiki", "%s.md is missing" % needed)
        if not self.faults:
            self.check_links()
            self.check_topics()
            self.check_help_tables()
            self.check_labels()
            self.check_forbidden()
        return self.faults


# ---------------------------------------------------------------------------
# The self-test: each fault, made in a copy, must be found
# ---------------------------------------------------------------------------
def self_test():
    def replace(name, old, new):
        def do(folder):
            path = os.path.join(folder, name)
            text = read(path)
            if old not in text:
                raise SystemExit("check_wiki: self-test: %s has no %r" % (name, old))
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text.replace(old, new, 1))
        return do

    def append(name, text):
        def do(folder):
            with open(os.path.join(folder, name), "a", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        return do

    faults = [
        ("a link to a page that is not there", append("Home.md", "\n[x](No-Such-Page)\n"), "names no page"),
        ("a link to a heading that is not there", append("Home.md", "\n[x](CSV-Files#nowhere)\n"), "names no heading"),
        ("a reworded heading that is a topic", replace("Baseline-Weight.md", "## What the colours mean", "## The colours"),
         "help-topics.json, forms.weight"),
        ("a repeated heading that is a topic", append("Colony-and-Protocols.md", "\n## Pups\n"), "is repeated"),
        ("a file of the repository that is not there", append("Home.md", "\n[x](%s/blob/%s/design_docs/nothing.md)\n" % (SITE, BRANCH)), "there is no file"),
        ("a heading of a document that is not there", append("Home.md", "\n[x](%s/blob/%s/design_docs/forms.md#nowhere)\n" % (SITE, BRANCH)), "has no such heading"),
        ("a page the sidebar leaves out", replace("_Sidebar.md", "- [CSV files](CSV-Files)\n", ""), "_Sidebar.md does not link"),
        ("a label no page has", append("Home.md", "\nPress **Launch rocket**.\n"), "in neither LABELS nor PLAIN"),
        ("a key no page takes", append("Home.md", "\nPress `Ctrl+J`.\n"), "is not in KEYS"),
        ("an address", append("Home.md", "\nhost 10.1.2.3\n"), "an IPv4 address"),
        ("a Google document", append("Home.md", "\ndocs.google.com/x\n"), "a Google document"),
        ("an e-mail address", append("Home.md", "\nsomebody@example.org\n"), "an e-mail address"),
        ("another animal's id", append("Home.md", "\nSUBJ-ID-0456\n"), "an animal's id"),
        ("a topic without a page", replace(TOPICS, '"page": "CSV-Files"', '"page": "CSV"'), "there is no page CSV"),
    ]
    missed = []
    for name, spoil, expect in faults:
        with tempfile.TemporaryDirectory(prefix="check-wiki-") as tmp:
            copy = os.path.join(tmp, "wiki")
            shutil.copytree(os.path.join(REPO, "wiki"), copy)
            spoil(copy)
            hit = [f for f in Wiki(copy).check() if expect in f]
            print(("found  %s: %s" % (name, hit[0])) if hit else "MISSED %s" % name)
            if not hit:
                missed.append(name)
    # a renamed button: a source that no longer has a label's text
    w = Wiki(os.path.join(REPO, "wiki"))
    w.sources[FORMS_JS] = w.source(FORMS_JS).replace('text: "Fill in"', 'text: "Complete"')
    hit = [f for f in w.check() if '"Fill in"' in f]
    print(("found  a renamed button: %s" % hit[0]) if hit else "MISSED a renamed button")
    if not hit:
        missed.append("a renamed button")
    # the pages' help tables, each fault made in a source held in memory
    spoiled = [
        ("a table that leads elsewhere", FORMS_JS, '"Signing-In#sign-in"', '"Signing-In#sign-out"', "the help table has forms.sign-in"),
        ("a table without a topic", DASH, "'dashboard.plot': 'Project-and-Subject-Pages#variables-over-time',\n", "", "lacks dashboard.plot"),
        ("a topic the table lacks", FORMS_JS, 'helpLink("forms.weight"', 'helpLink("forms.wieght"', "which its table lacks"),
        ("a topic linked nowhere", FORMS_JS, '"forms.baseline");', '"forms.enter");', "goes to forms.baseline"),
        ("another default base", DASH, "const DEFAULT = 'https://github.com", "const DEFAULT = 'https://example.org", "default base"),
        ("another server default", FORMS_PY, "DEFAULT_HELP_URL = \"https://github.com", "DEFAULT_HELP_URL = \"https://example.org", "DEFAULT_HELP_URL is not"),
        ("a live page not regenerated", LIVE, "// HELP-TOPICS\n", "// HELP-TOPICS\n\n", "regenerate it"),
    ]
    for name, path, old, new, expect in spoiled:
        w = Wiki(os.path.join(REPO, "wiki"))
        if old not in w.source(path):
            raise SystemExit("check_wiki: self-test: %s has no %r" % (path, old))
        w.sources[path] = w.source(path).replace(old, new, 1)
        hit = [f for f in w.check() if expect in f]
        print(("found  %s: %s" % (name, hit[0])) if hit else "MISSED %s" % name)
        if not hit:
            missed.append(name)
    return missed, len(faults) + 1 + len(spoiled)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wiki", default=os.path.join(REPO, "wiki"), metavar="DIR")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    wrong = slug_cases()
    if wrong:
        print("\n".join(wrong))
        print("check_wiki: FAILED (the slug rule itself)")
        sys.exit(1)
    if args.self_test:
        missed, n = self_test()
        print("check_wiki: self-test %s" % ("FAILED (%d missed)" % len(missed) if missed else "OK (%d faults found)" % n))
        sys.exit(1 if missed else 0)
    wiki = Wiki(args.wiki)
    faults = wiki.check()
    if faults:
        print("\n".join(faults))
        print("check_wiki: FAILED (%d)" % len(faults))
        sys.exit(1)
    print("check_wiki: OK (%d pages, %d links, %d topics, %d labels, %d keys)"
          % (len([p for p in wiki.pages if not p.startswith("_")]), wiki.counts["links"], wiki.counts["topics"],
             wiki.counts["labels"], wiki.counts["keys"]))


if __name__ == "__main__":
    main()

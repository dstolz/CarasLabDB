# Live dashboard (`web/live/`)

A **database-backed** version of the Lab Metadata Explorer. It reuses the exact
markup, styling, and render/drill-down logic of the self-contained offline demo
(`web/lab-dashboard.html`), but instead of generating a synthetic dataset in the
browser it fetches the real data from Postgres.

```
web/live/
├── lab-dashboard-live.html   the dashboard page (fetches /api/data on load)
├── build_live_page.py        generates lab-dashboard-live.html from ../lab-dashboard.html
├── server.py                 tiny stdlib HTTP server: the page + /api/data
├── lab_data.sql              one query that emits the LAB_DATA payload
├── lab_integrity.sql         one query that summarises lab.fn_check_integrity()
├── lab_status.sql            one query for the System status panel: WAL archiving, the NAS search
└── README.md                 this file
```

## How it fits together

1. `server.py` serves `lab-dashboard-live.html` and exposes one JSON endpoint,
   `GET /api/data`.
2. `/api/data` runs `lab_data.sql` against the live `lab` schema. That query
   returns a **single JSON object** shaped exactly like the `window.LAB_DATA`
   contract the dashboard consumes (one array per table; each event carries its
   class-table-inheritance row as a `detail` object, every number in it as
   the text PostgreSQL stores and every jsonb column as its JSON text; each
   artifact carries its
   latest `verification`; the tag vocabulary comes as `tagNamespaces` and
   `tags`, and the whole append-only tag log as `tagAssignments`, each row
   naming its entity by `entity_kind` + `entity_id`; every log row carries
   the database login that inserted it (`recorded_login`, `created_login`,
   `applied_login`, `set_login`, `retracted_login`); the user-defined
   variables likewise as `variables` (definitions) and `variableValues` (the
   whole value log); `retractions` is `lab.retraction`; `subjectForms` is
   `lab.subject_form` with each template's label (how a subject is
   associated with a project other than its own); timestamps are UTC
   ISO-8601 strings and `NOW` is epoch milliseconds; `projectLocks` is
   `lab.project_locked`, the projects locked now and no other (the pages show a
   padlock beside the name of each, and nothing for the rest); `bodyWeightFields`
   names, per form template version, the field marked `"body_weight": true`;
   the colony comes as `breederPairs`, `litters`, `protocols` (each with
   `is_expired`, the database's `lab.fn_protocol_expired`), `protocolLimits`,
   `protocolAssignments` (the whole assignment log, from
   `lab.protocol_assignment_history`) and `protocolUsage` (`lab.protocol_usage`);
   `colonyEntry` says where these records are entered (`lab.colony_entry`)).
   The server adds three more keys: `integrity`, from `lab_integrity.sql`
   (see *The integrity summary* below); `status`, for the System status panel
   (see *System status* below); and `links`, the lab's other web tools.
3. The page's loader assigns the response to `window.LAB_DATA` and boots the
   dashboard. Everything downstream — filters, KPIs, charts, timelines,
   provenance lineage — is the same code the offline demo runs.

Full history is returned (superseded rows included); active vs. superseded state
is derived in the browser from the `supersedes` links, mirroring the
`lab.event_active` / `lab.artifact_active` views. Current tags are derived the
same way from the tag log, mirroring `lab.tag_current`: the latest row per
entity and tag by `assignment_id` counts if it is an `add`. The
**Active only** toggle hides superseded and retracted rows; **↻ Refresh**
re-queries the database.

What the page derives is meant to equal what the database's own views and
functions return, so the same question gets the same answer in a client, in the
MCP server and here:

- **Latest weight** per subject is the forms page's (`design_docs/forms.md`
  §2.3; the forms server's `SQL_LATEST_WEIGHT`): the newest, by session time
  and then event id as `lab.subject_current` orders, of the subject's active
  husbandry weights and the values of its active form entries in the field
  their template version marks `"body_weight": true`. It is therefore not
  `lab.subject_current.latest_weight_g`, which reads husbandry weights only.
  Every timestamp is exported with its microseconds, for that order and
  so that the project export writes it as stored.
- **Verification** is each artifact's row in `lab.artifact_verification_latest`:
  the latest check of the *file*, so a corrected artifact row keeps its file's
  state instead of reading "unverified".
- **Lineage** follows corrections like `lab.fn_artifact_lineage` does by
  default: every row listed is a current version (the end of its correction
  chain, retracted or not), to the same depth cap of 64, and the dialog says
  so when the cap cut it short.
- **Storage totals** count each file (storage root, path, checksum) once, also
  with superseded rows shown. What is *on the NAS* (the Artifacts figure on
  the Overview, the storage-by-role chart) counts only the present files, as
  `lab.artifact_present` does: a file recorded as replaced, moved or deleted
  is left out, and a moved file is counted once, at its new path. The
  Integrity tiles count the present rows by their file's latest check, and a
  tile lists exactly those rows (it resets the filters and picks *Present on
  the NAS*, a choice of the Artifacts tab).
- **Detail rows** keep their text: `lab_data.sql` sends every number of an
  event's detail row as the text the column holds (`weight_g` 70.10 is
  `"70.10"`) and every jsonb column (`hardware_config`, `parameters`,
  `environment`) as its JSON text, never as a JSON number, which the browser
  would read as a double (70.1, and a long decimal cut short). The page
  shows and exports that text; a sample rate in kHz is the same digits with
  the decimal point moved, never a division; numbers are read from the text
  only to draw and sort.
- **Age** is the number of calendar days from the date of birth to the
  viewer's own date at the time of the data.
- **% of baseline** and the **weight alert** follow one rule, the forms
  page's (`design_docs/forms.md` §2.3) and the clients' husbandry grid's: the latest weight against the subject's
  current `baseline weight` variable, exactly (the decimal texts as whole
  numbers, BigInt), only in g: a baseline without units is taken as g and
  the page says so; one in kg or any other unit, one stored as text and one
  not more than 0 are listed as not compared, never converted. At 80% or
  lower the weight is critical (red), below 85% low (orange). A percentage
  is shown with as many decimals as it takes never to sit on the other side
  of 80% or 85% from the exact value, which is in its tooltip.
  `weightStatus()` in the page is the one implementation; the alert, the
  Subjects table, the subject's page and dialog, the project page and the
  project export all read it.
- The **Variables** dialog's range is the lowest and highest value as
  stored, by exact decimal comparison, and its mean is exact (as in the
  plot below), with its n.
- The **From/To** filter dates a file by the event that produced it, so an
  event and its files are always in or out together.
- **Retraction**: an event or artifact in `lab.retraction` is not active, as
  in `lab.event_active` / `lab.artifact_active`: hidden under *Active only*,
  marked *retracted* with its reason otherwise, and left out of every active
  count, total and latest weight. Lineage goes through it, as
  `lab.fn_artifact_lineage` does: a retracted row that is the current
  version of its chain is listed, marked *retracted*, and the walk goes on
  past it.
- **Variables**: the current value of a variable on an entity is the latest
  row of the value log for that entity and variable by `value_id`, kept if it
  is a `set` — `lab.variable_current`. Each value travels as the text the
  database stored (`coalesce(value_text, value_num::text)`, never a JSON
  number), so `1350.50` is shown as `1350.50` and a 20-digit number keeps
  every digit.

## What the page shows

- **The Overview** leads with what a person acts on:
  - **Needs attention** (`a`): every live (not endpointed) subject whose
    latest weight is at or below 80% of its baseline weight, each with a
    link to its page, the weight as stored, when and from where (husbandry,
    or a form and its session), the baseline and the percentage; below 85%
    folded under it (watch), and the live subjects that cannot be judged
    (no baseline, a baseline not in g, no weight) folded and said; then the
    System status items that are not ok, and the checks
    `lab.fn_check_integrity()` reported, with links to their rows. It is
    lab-wide, whatever the filters.
  - **Backups**, one line: a good word for each backup task whose latest
    run ended ok in time (the last backup and that it was read back, the
    second copy checked, the restore tested, the changes archived), or
    which of them need attention; its link (`b`) opens the Backups page
    (below).
  - **Projects** (links to their pages) and **Lab web tools**: the data-entry
    forms page (`e`) and any other tool the server is given (below).
  - **Recently active**: the latest subjects (by their latest event),
    sessions and form entries in the current selection; a subject links to
    its page, a session or entry opens a quick look. Its *Server activity*
    link opens the activity page (below).
  - **System status**, then **Integrity** and **Tags**.
  - **Summary figures** (`s`), the KPIs and the three charts, last and
    folded. The choice is remembered for the viewer (`localStorage`); the
    charts are built the first time the section is opened, and the notice
    replaces them when Chart.js does not load.
- **Weight alert on the pages**: a subject's page says in its header when
  its latest weight is low, and its Weight section lists every weight
  (husbandry and the forms' body-weight field) with its percentage; a
  project's page lists its subjects at or below 80% first. The Subjects
  tables have *Latest weight* and *% of baseline* columns, the low ones
  marked.
- **Project and subject pages** (`#page=project:<id>`, `#page=subject:<id>`):
  everything the data holds about one project or one subject, in sections
  (summary figures, subjects, a plot of variables, subject variables, forms
  in use, sessions, events, files; for a subject also its details, weight and
  form entries with their values). The Overview tab lists every project as a
  link to its page; a project or subject name in a table links to its page,
  and a row still opens the quick-look dialog, which has an *Open … page*
  button (`o`). The header's *Go to* box (`g`) finds a subject by ID or a
  project by name. A project's page lists its own subjects and the subjects
  of other projects that have a subject form in it (`subjectForms`), each
  linked to its page; a subject's page links every project it is associated
  with. The project's sessions, events and files are those of its own
  subjects, plus the form entries made on its subject forms; the project
  export (below) has the same rows. The
  dashboard's filters do not apply on a page, except *Active only*. Links
  are real links: a plain click navigates in place and Back returns to the
  dashboard as it was; with a modifier they open in a new tab.
- **Server activity** (`#page=activity`): every row of the append-only logs
  in the payload -- events (`recorded_at`), files (`created_at`), tag
  changes (`applied_at`), variable values (`set_at`), retractions
  (`retracted_at`) and file dispositions (`recorded_at`) -- with the person
  the row names and the database login that inserted it, newest first by
  the time stored with the row. A search (every word must match), a *User*
  filter (a person, a database login, or no person named), an *Activity*
  filter (one log), *From* / *To* (by the viewer's calendar day) and the
  sort (a column heading, or *Sort*: when, user, login, activity, on) redraw
  the table at each change; within a user the rows stay newest first, and a
  row without a person or a login sorts last either way. The search, the
  filters and the sort are in the URL (`aq`, `auser`, `akind`, `afrom`,
  `ato`, `asort`). The dashboard's filters do not apply there (the bar is
  hidden), and superseded and retracted rows are listed: a log is history.
  The first 500 rows are drawn, *Show 500 more* adds as many again, and the
  page says how many there are. A row opens a quick look of what it is
  about. A stored time is shown as stored (a client may supply some, and a
  value carried forward to a corrected row keeps its `set_at`); the payload
  holds no log of the mutable tables' edits (`lab.row_history`), of
  verifications beyond each file's latest, of file copies, NAS searches or
  protocol assignments, and the page says so.
- **Variables over time** on both pages, the dashboard's counterpart of the
  forms plot (`design_docs/forms.md` §2.1), drawn as SVG (no Chart.js, so it
  also works offline). A variable on a subject's sessions, events of one
  type, form entries on one template (per subject form) or files of one role
  forms a series: those rows in time order, each with its current value or
  none. The horizontal axis is the row's number in that series (or the date);
  every active row counts, one without a value is a gap, never joined across,
  and superseded and retracted rows are not counted. Numbers are drawn as
  lines; a text variable as dots on its distinct values, for one subject. A
  subject's page can draw the other subjects (of its project, or the form's
  project; *Other projects too* for all) and their mean per number; a
  project's page draws all of its subjects, a highlighted one, and the mean.
  The mean is computed in exact decimal arithmetic from the stored text,
  rounded half away from zero to two more decimals than the values, as the
  forms server's `mean_text` does, with n under the axis. *Values* lists
  every value drawn as stored, and the mean; its CSV has all of them. A plot
  of more than 20 000 rows is refused, never drawn in part. The plot's
  choices are in the URL.
- **Variables** in every dialog (project, subject, session, event, artifact):
  label, value with units, when it was last set and by whom, and each
  variable's history (every earlier value and unset) behind *N changes*. The
  **Variables** tab lists every definition (label, name, units, type,
  description, how many entities hold a value); a row, or any variable chip
  in a table, opens all current values of that variable across entities,
  with a CSV download. Tables get a *Variables* column for the kinds that
  have any, and the project export has the current values on the project and
  everything in it, one per row and as a column of each table.
- **Export of a project** (*Export data…* on its page and in its dialog,
  *Export a project…* on the Projects tab): a dialog that narrows the rows by
  day, subject, event type, file role, variable and tag, with or without the
  corrected and withdrawn ones, chooses the tables, and writes an Excel
  workbook (`.xlsx`, a sheet per table), a zip of one CSV per table, one CSV
  with the tables under each other, or a report to print or save as PDF. It
  is made in the browser from the payload, with no library and no request.
  A day is the viewer's calendar day and both ends count; a session is judged
  by its start (one without a start is left out by a date, and that is said),
  an event by `occurred_at`, a file by its event. Event details are one table
  per event type and per form, with a column per field and per variable. The
  first table, *About*, states the source, the time of the data, every choice,
  the tables left out and the row counts. A locked project's lock (when, who,
  login, note) is in *About*, in the *Project* table and, without the login,
  in the report; for one that is not locked those columns are empty. Values are
  written as stored: a
  measurement is a text cell in Excel too, and only counts, a session's
  duration and file sizes are number cells. Times are as stored (UTC), with a
  `_local` column (whole seconds, with its offset) beside the main ones. What Excel cannot
  hold (a cell of more than 32,767 characters, more rows than a sheet has) is
  refused with the reason, never cut short. The report lists the same rows
  without ids, checksums and logins, and says so.
- **Integrity** on the overview: present files by their file's latest check
  (ok / mismatch / missing / never verified; a tile lists exactly the rows
  it counts), then every
  check `lab.fn_check_integrity()` reported, errors first, with its count and
  up to 20 examples (ids link to their records).
- **Weight plot** in the subject dialog and page: every weight of the
  subject (husbandry, and the body-weight field of its form entries) over
  time, those in g plotted; a current `baseline weight` variable that can be
  compared is drawn as a reference line and each weight is also given as a
  percent of it, exactly (see *% of baseline* above). Without Chart.js the
  same data is a table.
- **Deep links**: the address bar always holds the tab, the filters, the
  current tab's search and the open record, e.g.
  `#tab=events&subject=SUBJ-ID-0421&active=0&open=event:<uuid>`, or a page with its
  plot, `#page=subject:SUBJ-ID-0421&plot=session|probe depth&mean=1`, or the
  server activity page with its search, filters and sort,
  `#page=activity&auser=l:jdoe&asort=user:asc`. Open that URL (or
  press `c` in a dialog to copy it) to get the same view back, so a record
  can be linked from a lab notebook. Ids that are not in the data say so.
- **Caps are stated**: tables show the first 400 rows (a variable's values
  the first 500, the server activity page 500 at a time) and say how many
  there are; lineage stops at depth 64 like
  `lab.fn_artifact_lineage`; the activity chart plots at most 240 months;
  integrity checks carry 20 examples each. Each says so where it applies.

## Running it

Prerequisite: a reachable Postgres with the schema applied
(`createdb lab && psql -d lab -f design_docs/schema.sql`).

From the repo root:

```bash
PGDATABASE=lab python web/live/server.py --port 8778
# then open http://127.0.0.1:8778/
```

On Windows PowerShell:

```powershell
$env:PGDATABASE = "lab"; python web/live/server.py --port 8778
```

Or start the **`lab-web-live`** launch configuration.

### Connection settings

Connection details come from the standard libpq environment variables — the
same ones `psql` uses — so there is nothing app-specific to configure:

| Variable     | Default            |
| ------------ | ------------------ |
| `PGHOST`     | local socket / localhost |
| `PGPORT`     | `5432`             |
| `PGDATABASE` | `lab`              |
| `PGUSER`     | current OS user    |
| `PGPASSWORD` | (or a `~/.pgpass` entry) |

`--db NAME` is a shortcut for setting `PGDATABASE`.

### Options for the Overview

| Option | |
| ------ | - |
| `--status-dir DIR` | The folder the scheduled tools write their status files to (see *System status*). Without it the panel says the folder is not configured. |
| `--expect TASK ...` | The tasks this deployment runs; the panel lists these whether their files are there or not. Repeatable. Default: every task. |
| `--forms-url URL` | The data-entry forms page, relative to the dashboard or an `http(s)` address. Default `forms/`, where the deployment guide's reverse proxy serves it beside the dashboard; an empty value leaves the link out. |
| `--help-url URL` | Where the page's Help links lead: a copy of the lab's wiki, as an `https://` address or a relative path. Default: the wiki on GitHub; an empty value leaves every help link out. |
| `--link LABEL=URL` | Another lab web tool to link from the Overview (repeatable). |

Only a relative path or an `http(s)` address is accepted as a link
(never `javascript:`, `file:` or `//host`), and the page checks it again.

### Data-access backends

`server.py` reads the database through whichever of these is available, in
order — no Python package install is strictly required:

1. `psycopg` (v3), else
2. `psycopg2`, else
3. the `psql` CLI (shelled out; reads the same `PG*` variables).

If none can reach the database, `/api/data` returns HTTP 503 with a fixed
JSON `{error, detail}` body, and the page shows an error card with a **Retry**
button rather than a blank screen. The driver's own message, which can name
the host and login, goes to the server's stderr log only.

### The integrity summary

`lab_integrity.sql` summarises `lab.fn_check_integrity()`: one entry per check
that returned rows, errors first, with its count and at most 20 example rows.
The full result can be one row per artifact, so it is never shipped whole.

The check is expensive. Measured on a database of 50,000 events and 50,000
artifacts (PostgreSQL 16, one machine):

| step                                         | time   |
| -------------------------------------------- | ------ |
| `lab_data.sql` (66 MB of JSON)               | 2.4 s  |
| `lab_integrity.sql`                          | 2.1–2.3 s |
| gzip of the payload                          | 0.65 s |
| `/api/data`, first request (both queries side by side) | 3.3 s |
| `/api/data` with the summary from its cache  | 3.2 s  |

Running the summary inside every export would have made each one about
5.3 s. So `server.py` keeps it on its own cache: a summary is reused for 5
minutes (`INTEGRITY_CACHE_SECONDS`); once it is older, the next export starts
a refresh in the background and ships the previous summary meanwhile, unless
that one is more than an hour old (`INTEGRITY_MAX_AGE_SECONDS`). The first
export after start-up, and the first after an hour in which nobody asked,
wait for the summary, and then the two queries run in parallel. The panel
shows when its summary was computed. If the summary
query fails, the payload carries `{"error": ...}` in its place (the cause is
in the server log), the panel says so, and the rest of the page is unaffected;
it is retried after 30 s.

### System status

The panel shows four kinds of item, each **ok**, **failed**, **overdue** or
**not reporting** (and, where it applies, *off* or *running*), with its time
and its text as written; what is not ok is also in Needs attention.

- **Scheduled tasks.** Each tool writes `DIR/<task>.json`, one UTF-8 JSON
  object with exactly the keys `format` (`"caraslabdb-task-status/1"`),
  `task`, `host`, `started_at` and `finished_at` (UTC ISO 8601 with
  microseconds and `+00:00`), `exit_code` (a whole number), `ok` (true
  exactly when `exit_code` is 0), `summary` (one line, at most 500
  characters) and `stale_after_hours` (a whole number). The expected tasks
  are `backup`, `backup_check`, `backup_copy_check`, `restore_drill`,
  `verify_artifacts`, `base_backup`,
  `wal_check`, `forms_csv_rebuild`, `schema_drift`, `nas_search`,
  `nas_search_check` and `integrity_check` (or those of `--expect`, which also
  names `master_log_sync` while the master log is still kept, and
  `backup_pull` where another computer pulls the sets); each is
  listed whether its file is there or not. A task is *failed* when `exit_code` is not 0,
  *overdue* when it finished more than `stale_after_hours` before the files
  were read (exactly, to the microsecond), and *not reporting* when its file
  is absent, unreadable, not UTF-8 JSON, has a byte-order mark, a key too
  many or too few, a value of the wrong kind, `ok` that disagrees with
  `exit_code`, or another `format`; the server says which (it never drops a
  file). Any other `*.json` in the folder is listed too, marked as not
  expected, except a task's detail file (`<task>.detail.json`, below).
  `server.py` reads the folder again once its last reading is 5
  minutes old (`TASK_STATUS_CACHE_SECONDS`), before it answers, so the files
  shown are never older than that, however long nobody looked; the panel
  says when they were read.
- **The Backups page** (`#page=backups`, key `b`). The backup tasks
  (`backup`, `backup_check`, `backup_copy_check`, `backup_pull`,
  `restore_drill`, `base_backup`, `wal_check`) also write
  `DIR/<task>.detail.json`: one UTF-8 JSON object with exactly the keys
  `format` (`"caraslabdb-task-detail/1"`), `task`, `host`, `started_at`,
  `written_at` and `facts`, an object of text, whole numbers (never a
  fraction), true, false, null, and lists and objects of the same. The
  server passes each on as written when it keeps that (`status.tasks.details`:
  `{task, file, problem, detail}`), else with what is wrong. The page shows,
  per task, its state as the panel judges it, what its facts say (the set,
  its size, rows and SHA-256, the sets kept and the retention, the base
  backups and what the archive check found, what the restore drill
  compared), and its summary as written; facts of another run than the
  status file's (`started_at` differs) are said to be. It judges nothing
  else, computes nothing from the facts, and changes nothing. `lab_status.sql`
  adds `cluster` (`server_version`, `data_checksums`), shown there.
- **WAL archiving**, from `lab_status.sql`: `archive_mode` and
  `pg_stat_archiver`, which the `lab_ro` login may read. *off* when
  `archive_mode` is off (the database can then be restored only to its last
  dump); *failed* when the latest failure is newer than the latest archived
  segment; *not reporting* when nothing has been archived since the
  statistics were reset; else *ok*, with the last segment and the counts.
  Whether archiving keeps up is not judged here (a quiet server archives
  nothing for hours): the `wal_check` task reports it.
- **NAS search**, from `lab.scan_directory_status` (`lab.fn_scan_status` is
  the one definition of the schedule): *failed* when a directory's latest
  search ended `failed` or `unreachable` (with the message it ended with),
  *overdue* as the view says, *running*, *off*.
- **Integrity**: the summary above, errors as *failed*.

The database part is read on its own cache of 1 minute
(`DB_STATUS_CACHE_SECONDS`) and, like the files, read again before the
answer once that has passed; if it fails, the payload says so in its place
and the rest of the page is unaffected. Without `server.py` (lab_data.sql
alone) the panel says the status is not part of the data.

### Caching and what is served

A finished answer is reused for 5 seconds (`CACHE_SECONDS` in `server.py`),
counted from the moment it finished: requests inside that window, including a
press of `r`, get the same payload, however long the query took. Requests that
arrive while an export is running wait for that one rather than starting their
own, so a burst of page loads costs one query.

After those 5 seconds the server first asks only whether the database has
changed, and while it has not, it uses the same run of `lab_data.sql` again,
so a load then costs neither the export nor its compression (the summaries
above and `NOW`, the database's time, are still brought up to date). The test
is `TOKEN_SQL` in `server.py`: `pg_current_snapshot()`, which changes with any
commit anywhere in the PostgreSQL cluster, one that is still completing
included (another database's commit costs one needless export);
`pg_postmaster_start_time()`, for a restart or a restore; and the date in
America/New_York, when a protocol can become expired. Any login may read all
three. `lab_data.sql` is run again in any case once the kept export is an hour
old (`EXPORT_MAX_AGE_SECONDS`). A failed export is never kept. There is no
`ETag`: every answer carries times that move on (`NOW`, when the summaries
were read), and `/api/data` is `no-store`, so a browser keeps no copy of the
lab's data.

The export runs in a `READ ONLY` transaction that is rolled back, with a
connect timeout (`PGCONNECT_TIMEOUT`, default 10 s) and a statement timeout
(`LAB_DASHBOARD_STATEMENT_TIMEOUT`, seconds, default 120). A request never
waits longer than the two together plus a small margin; after that it gets a
503 with `Retry-After`, and an export that still has not returned is abandoned
so the next request starts a fresh one. After a failed export, requests in the
next 2 seconds are answered from that failure instead of each waiting out its
own connect timeout.

The payload is gzip-compressed for clients whose `Accept-Encoding` allows gzip
(`gzip;q=0` is honoured). `GET` and `HEAD` are answered for `/` (the page) and
`/api/data`; every other path is a 404, so nothing else in `web/live/` is ever
published. Every response carries `X-Content-Type-Options: nosniff`,
`X-Frame-Options: DENY`, `Content-Security-Policy: frame-ancestors 'none'` and
`Referrer-Policy: no-referrer`; `/api/data` is `Cache-Control: no-store` and
the page `no-cache`, so an upgraded page is picked up on the next load.

### Charts

Chart.js (pinned version, with a Subresource Integrity hash) is the one thing
the page loads from outside, from `cdn.jsdelivr.net`. It is loaded without
blocking: the tables render at once, and the Overview's charts are built when
its *Summary figures* section is opened and the library has arrived; if it
fails or has not arrived 8 seconds after the page started loading, a "Charts
unavailable" notice takes their place. The weight plot uses it too (a table
without it); nothing else depends on it.

## Static export (no server)

To snapshot exactly what `/api/data` would return:

```bash
PGDATABASE=lab python web/live/server.py --dump > lab-data.json
```

`lab_data.sql` and `lab_integrity.sql` are also usable on their own (each is a
single statement); `lab_data.sql` alone gives everything but `integrity`, and
the page then says the integrity report is not part of the data:

```bash
PGTZ=UTC psql -tAXq -v ON_ERROR_STOP=1 -d lab -f web/live/lab_data.sql > lab-data.json
```

`PGTZ=UTC` matches what `server.py` does: top-level timestamps are rendered in UTC either way, and it makes the
offsets inside per-event `detail` objects UTC as well.

## Security notes

- **Run it as a read-only login.** Create a login that inherits `lab_ro`
  (`CREATE ROLE lab_dashboard LOGIN PASSWORD '...' IN ROLE lab_ro;` —
  `design_docs/grants.sql` sets up `lab_ro`) and set `PGUSER` to it. Do not run
  it as `lab_rw`, a personal login or the owner. The server opens the export in
  a `READ ONLY` transaction and rolls it back, but that is a second line of
  defence, not a substitute for a role that cannot write.
- **Keep it on `127.0.0.1` behind a reverse proxy.** The server has no
  authentication and speaks plain HTTP, and `/api/data` returns the full
  metadata payload to any client that can reach it. Leave `--host` at its
  default and put nginx/Apache with HTTPS and your campus login in front of it;
  it prints a warning at start-up when bound to anything else.
- Every string on the page comes from the database and was typed by a lab
  member or written by a script — variable labels, units and values and
  retraction reasons included. The page escapes all of it, links only
  `http`/`https` URIs, and never renders a `file:` link from a served page
  (browsers refuse to follow them, so the folder is shown as text).

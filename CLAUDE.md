# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## This repository is never a dependency

This repository is the **server**: schema, grants, web pages, MCP server, NAS
importer, backup tools. The agreement with every other repository is
`design_docs/schema.sql`'s schema version and the functions and views listed
under "What the clients rely on" below; nothing else here is used from
outside. So:

- It is never a git submodule, never a folder on a path, never copied into
  another repository, and never looked for beside a program.
- Programs (ephys_analysis, epsych2, MABR, NEM, ...) use
  [CarasLabDB-client](https://github.com/dstolz/CarasLabDB-client) (the
  MATLAB, Python and R clients) as a git submodule at
  `external/CarasLabDB-client`; its `INTEGRATING.md` says how. The MATLAB
  desktop app is CarasLabDB-app. The contract between the repositories is
  `docs/architecture.md` in CarasLabDB-client.
- An agent asked to connect a program to the database works in that
  program's repository and in CarasLabDB-client, **not here**. A need a
  program has is met by a general change in the client (or, if it is a
  database rule, here), never by a program-specific table, function, option
  or branch: this repository names no client and no program, beyond data (a
  row of `lab.acquisition_system`).
- A schema change the clients must follow (a function's arguments, a view's
  columns, the schema version) is a separate pull request in
  CarasLabDB-client, merged with the one here.

## Code version

The code of this repository has a version: the last two digits of the year
and one capital letter. **27A** is the first (the launch, January 2027), then
27B, 27C, ..., and 28A the first of 2028. CarasLabDB-client and
CarasLabDB-app use the same scheme, each with a version of its own.

- `VERSION` at the root states it. `mcp-server/pyproject.toml` and
  `caraslabdb_mcp.__version__` repeat it, and `python tools/code_version.py`
  (CI) fails when one of them says something else; `--set 27B` writes all of
  them. Package metadata cannot hold the letter (Python reads `27A` as a
  pre-release of 27, PEP 440), so there it is the letter's place in the
  alphabet: 27A is `27.1`.
- The forms and dashboard servers read `VERSION` (`code_version()`: a line at
  startup, `--version`); `caraslabdb-mcp --version` prints its constant.
- **It is advanced only when the repository's owner says so**, never as part
  of another change, and never by an agent on its own.
- It is not the schema version (`lab.schema_version`, below), which is the
  agreement with the clients and has its own rules.

## What this repo is

A metadata/provenance system for the Caras Lab's extracellular electrophysiology
data. This repository has these parts (the clients and the app are elsewhere):

- **`design_docs/schema.sql`** — the canonical PostgreSQL 17+ DDL (schema `lab`).
  This is the single source of truth for the data model; nothing else should
  redefine it. It installs the current schema version, and
  `design_docs/grants.sql` holds the roles and privileges every deployment
  guide applies. Current schema version: **1**. The database has not been
  launched, so changes are made in `schema.sql` directly, at version 1, with no
  migration. `design_docs/migrations/pre-launch/` archives the upgrade scripts
  of the pre-launch numbering (they took a first prototype to what was then
  version 5, the schema now called 1); nothing applies or tests them. It includes
  the tag tables (`tag_namespace`, `tag`, `tag_assignment`), the variable
  tables (`variable`, `variable_value`), the form tables (`form`,
  `form_version`, `subject_form`, `observation_event`), `retraction`,
  `artifact_disposition`, `artifact_copy`, the NAS-search tables (`scan_layout`,
  `scan_directory`, `scan_run`, `scan_run_result`, `scan_file`) and the
  colony and protocol tables (`breeder_pair`, `litter`, `protocol`,
  `protocol_species_limit`, `protocol_assignment`,
  `protocol_assignment_withdrawal`), the lists of names `virus` and `rig`
  (nothing refers to them), `colony_entry`, `project_badge` and `project_lock`; `design_docs/tagging.md`, `design_docs/variables.md`,
  `design_docs/forms.md` and `design_docs/nas-import.md` are the user-facing
  guides.
- **`web/lab-dashboard.html`** — a standalone HTML/JS dashboard that
  visualizes the schema's data model with seeded synthetic data
  (`window.LAB_DATA`, generated in-page by a mulberry32 PRNG). It has no
  backend/API calls — it does not talk to the live Postgres database. Its one
  network dependency is Chart.js from a CDN; without it the page shows a
  notice in place of the charts and everything else works. Keep it that way:
  no backend, no other external resources. **Help**: the header's link (the
  tab or page shown), the links in headings and dialogs, and F1 lead to the
  lab's wiki (`window.LabHelp`, a `<script>` of its own before the data, one
  table of topics held equal to `wiki/help-topics.json` by
  `tests/check_wiki.py`; a link is not a resource the page loads; the live
  server states another base as `help_url`, `--help-url`, "" for none). A new
  tab, page or dialog gets a topic. Timestamps are shown in the
  viewer's time zone (`fmtDate` / `fmtDateTime` / `localDay`).
  **The Overview** leads with what a person acts on: *Needs attention* (`a`;
  lab-wide), one line on the backups (`#backup-strip`, below), the projects,
  *Lab web tools*, *Recently active*, *System
  status*; the KPIs and charts come last in *Summary figures* (`s`), folded
  by default (the choice in `localStorage`, charts built only when it
  opens). **Weight alert**: one implementation, `weightStatus()`, the forms
  page's rule (latest of the husbandry weights and the `bodyWeightFields`
  field by session time -- not `lab.subject_current`'s; exact, BigInt; only
  g, a unitless baseline taken as g and said, kg never converted); live
  subjects at or below 80% are alerted, below 85% folded. **System
  status** is judged in the page only: a task failed when `exit_code` is not
  0, overdue when `read_at - finished_at` exceeds `stale_after_hours`
  (exactly), not reporting when the server names a problem with its file.
  **Project and subject pages** (`#page=project:<id>` / `#page=subject:<id>`,
  the "project & subject pages" section of the app script): all the data of
  one project or subject in sections, reached from the Overview's project
  links, any project or subject link in a table (a row still opens the
  quick-look dialog), the dialogs' *Open … page* (`o`) and the header's *Go
  to* search (`g`). Rules a change must keep: a project's data is
  `projectScope` -- its own subjects and all of theirs, plus the subjects with
  a `subject_form` in it and the entries on those forms -- and the project
  dialog and export use the same; links are real `<a href>` (a plain click is
  `goPage`, which pushes a history entry); the dashboard's filters do not
  apply on a page except Active only. **Variables over time** (SVG, no
  Chart.js) is the forms plot's rules on the dashboard's data: a series is
  one subject's active rows of one kind (sessions, events of a type, entries
  on a template per subject form, files of a role) in time order, each with
  its current value; every row counts and one without a value is a gap,
  never joined across; values are shown as the stored text; the mean is
  exact (`decMean`, BigInt, half away from zero, `MEAN_EXTRA_PLACES` more
  decimals, the same result as the forms server's `mean_text`) with its n;
  more than `PLOT_LIMIT` rows is refused, never cut short; text variables
  are not compared across subjects. **Numbers** -- rules a change must
  keep: an event's `detail` numbers (and its jsonb columns) are the text
  the database stores, in the live payload and in the synthetic data alike
  (`numText`), shown and exported as that text; a number is read from the
  text only to draw or sort; kHz is the text with its point moved
  (`decShift`), the variable dialog's range is by exact comparison
  (`decCmp`) and its mean `decMean` with n; *% of baseline* is the forms
  page's exact rule (`percentText`: BigInt, g or no units only, never on the
  other side of 80 or 85). **Export of a project** (`openExport`, the "project
  data export" section of the app script): one dialog for the days, subjects,
  event types, file roles, variables, tags, history, tables and format. Rules a
  change must keep: the rows are `projectScope`'s, narrowed only by
  `exportSelect`, each table on its own (a session by its start, an event by
  `occurred_at`, a file by `artifactWhen`; the viewer's calendar day, both ends
  included), and everything is chosen until somebody says otherwise; every
  choice, table left out and undated session left out is stated in the *About*
  table and the report; so is the lock of a locked project (its columns in *Project*
  are empty for another, which is never called unlocked); the offline demo's files say that they are synthetic;
  the workbook, the zip and the report are written by the page itself (no
  library, no request); what a format cannot hold is refused with the reason,
  never cut short; only a number of the payload or a count is a number cell; the
  report leaves out ids, checksums and logins and says so, and all of its text
  goes through `xmlEsc`. **Exports** write a cell as stored, except that
  in the CSV a text a spreadsheet would run as a formula (the rule of
  `lab.fn_formula_problem`: a start of `=`, `@`, tab or CR, or `+`/`-`
  that is not a plain number by `fn_form_number_ok`) gets one `'` in front
  (`csvCell`); the workbook's text cells (`inlineStr`) need no guard, since a
  formula there is only an `f` element, never written. "On NAS", the storage chart and the Integrity
  tiles count present files (`isArtifactPresent`, each file once) and a
  tile lists exactly the rows it counts; Age is calendar days to the
  viewer's date at `NOW` (`ageDays`). A subject page shows each of its
  projects' badge, and so do the Projects table, the Overview's project
  cards, a project page's heading, the project dialog's title and the Go to
  results (`projectBadges`, `projectBadge`: an `img` from a `data:`
  URL of the stored SVG text, never markup); the demo's four are the texts
  the database drew for its synthetic projects, embedded, never drawn in the
  page. **A locked project** (`projectLocks`, `projectLock`) has a padlock after
  its name wherever `projectLink` or a badge names it, with who, when and why as
  its tooltip; one that is not locked has no icon and no word about it: never
  show "unlocked". Lineage follows
  `fn_artifact_lineage`: every node the end of its correction chain,
  retracted ones included and marked. **Server activity**
  (`#page=activity`, the "server activity page" section of the app script,
  linked from the Overview's *Recently active*): every row of the six logs
  in the payload (`events`, `artifacts`, `tagAssignments`,
  `variableValues`, `retractions`, `dispositions`), each with the person it
  names and its `*_login`, at the time stored with it (shown as stored,
  never called the moment of the insert: a client may supply it). Rules a
  change must keep: search, *User* (person, login or none), *Activity*,
  *From* / *To* and the sort redraw the table at each change and are in the
  URL (a text box, this search and every other, once about 200 ms after the
  last key, at once on Enter or on leaving it: `drawLater`); the dashboard's filters do not apply and no row is left out for
  being superseded or retracted; a sort by user or login keeps each user's
  rows newest first and puts a row without one last in both directions; at
  most `ACT_PAGE` rows are drawn at a time and the count is said.
  **Backups** (`#page=backups`, key `b`, the "Backups" section of the app
  script, linked from the Overview's line and from *System status*): what
  the backup tasks reported (`BACKUP_TASKS`: their status files, judged by
  `statusModel` as the panel judges them, and their detail files,
  `status.tasks.details`), the sets kept, the base backups and the last
  restore drill. `backupModel` is the one model for the page and the
  Overview's line. Rules a change must keep: nothing is said that a status
  file or a detail file does not say, and nothing is computed from the facts
  (a size is shown as its bytes beside `fmtBytes`); a good word
  (`backupGood`) is said of a task only while its latest run ended ok in
  time, and says only what an exit code of 0 of that task means; facts of
  another run than the status file's (`started_at` differs) are said to be;
  every value goes through `esc`; the dashboard's filters do not apply and
  the page changes nothing. The demo's backup tasks are all ok, drawn
  without the PRNG where they were added.
  **Colony** (the tab `colony`, key 8, the "colony tab" section of the app
  script): the IACUC protocols with their use per species, the protocol
  assignments (current, or the whole log), the breeder pairs and the
  litters, lab-wide (the filters do not apply); a protocol or pair opens a
  dialog (`#open=protocol:<code>` / `pair:<code>`), a subject's page and
  quick look show its protocol and assignment log, and Needs attention lists
  a protocol that expired or expires within `PROTOCOL_SOON_DAYS` with live
  animals on it and a species over its approved number or without one.
  Rules a change must keep: "expired" is the payload's `is_expired`
  (`lab.fn_protocol_expired`) and the counts are `protocolUsage`
  (`lab.protocol_usage`), never worked out in the page; only "expires in N
  days" and a wean date's distance are, from the lab's date at `NOW`
  (America/New_York); the page changes nothing (its links go to the forms
  page's Colony tab, `#colony`). The synthetic colony is drawn after
  everything else from a PRNG of its own, so the rest of the demo data does
  not move.
- **`web/live/`** — a *live* variant of that dashboard. It reuses the exact
  markup and render logic from the offline demo, but a loader fetches
  `/api/data` (served by `web/live/server.py`, which runs `web/live/lab_data.sql`
  against the `lab` schema) and assigns the result to `window.LAB_DATA` instead
  of generating it. The SQL emits the whole `LAB_DATA` shape as one JSON object
  — one array per table, each event with its detail row as `detail` (every
  number in it as the text PostgreSQL prints, every jsonb column as its
  JSON text: never a JSON number, which the browser reads as a double), each
  artifact with its file's latest `verification`, the tag vocabulary as
  `tagNamespaces`/`tags` and the whole tag log as `tagAssignments`, the
  variable definitions as `variables`, the project badges as
  `projectBadges` (`svg` as stored), the projects locked now as `projectLocks`
  (`lab.project_locked`), the whole value log as
  `variableValues` (values as text, exactly as stored), `retractions`,
  `dispositions` and `subjectForms` (`lab.subject_form` with the template's
  label: a subject's association with a project other than its own), and
  `bodyWeightFields` (each template version's `"body_weight": true` field),
  and the colony: `breederPairs`, `litters`, `protocols` (with
  `is_expired`, `lab.fn_protocol_expired` at the database's now()),
  `protocolLimits`, `protocolAssignments` (`lab.protocol_assignment_history`,
  attributes as JSON text), `protocolUsage` (`lab.protocol_usage`) and
  `colonyEntry` (`lab.colony_entry`; while it is `master_log` the pages say so
  in place of their links to the forms page's Colony tab).
  Current tags, current variable values and "active" are derived in the
  browser, in the same way as `tag_current`, `variable_current` and the
  `*_active` views. The `integrity` summary is not in `lab_data.sql`: it comes
  from `web/live/lab_integrity.sql`, which `server.py` runs on its own
  5-minute cache and splices into the payload (served while it is refreshed,
  but never more than an hour old, `INTEGRITY_MAX_AGE_SECONDS`: past that
  the export waits for the refresh; `server.py --dump` prints the
  full payload). So is `status`: `database` from `web/live/lab_status.sql`
  (`archive_mode` + `pg_stat_archiver`, `lab.scan_directory_status`, and
  `cluster`: `server_version` and `data_checksums`; 1-minute
  cache) and `tasks`, the scheduled tools' status files in `--status-dir`
  (`<task>.json`, format `caraslabdb-task-status/1`, a contract shared with
  `tools/`: do not change it; read on a 5-minute cache, every expected task
  listed -- `STATUS_TASKS`, the names of `DEFAULT_STALE_HOURS`, or those of
  `--expect` -- and a bad file reported with its problem, never dropped; a
  task's `<task>.detail.json`, format `caraslabdb-task-detail/1`, is passed on
  as written in `tasks.details` when it keeps its contract -- exactly its six
  keys, `facts` of text, whole numbers, true, false, null and lists and
  objects of them, never a fraction -- else with its problem, and is never
  listed as a status file). The status
  files and the database status are cheap to read, so an expired reading is
  read again before the answer is sent, never shipped stale (a backup that
  failed on Saturday is failed on Monday's first load); and `links`
  (`--forms-url`, default `forms/`, and `--link LABEL=URL`; relative or
  http(s) only). `web/live/lab-dashboard-live.html`
  is *generated* from the offline demo (swap the synthetic `<script>` for the
  loader, wrap the app IIFE as `window.__initDashboard`); regenerate it if the
  offline demo's app logic changes, rather than editing it by hand. The
  script writes CRLF line endings; the repository stores the file with LF.
  `server.py` serves only the page and `/api/data`, reuses an answer for 5 s,
  then reuses the export of `lab_data.sql` while the database is unchanged
  (`TOKEN_SQL`: the cluster's snapshot, the server's start time and the lab's
  date; at most `EXPORT_MAX_AGE_SECONDS`), and gzips it. A member added to
  `lab_data.sql` that depends on the clock must be covered there.
- **`web/forms/`** — the browser data-entry tool (`design_docs/forms.md`).
  `server.py` (standard library plus psycopg 3) serves `forms.html` /
  `forms.js` / `forms.css` and a JSON API over the SQL write paths
  (`lab.fn_publish_form`, `fn_add_subject_form`, `fn_record_observation`,
  `fn_set_entry_note`, `fn_set_entry_tags`, `fn_register_tag`,
  `fn_retract`, `fn_lock_project`, `fn_unlock_project`, `fn_set_variable` for a
  subject's baseline weight, and for
  the colony `fn_assign_protocol`, `fn_withdraw_protocol_assignment` and
  plain INSERT / UPDATE of `lab.breeder_pair`, `lab.litter`, `lab.protocol`
  and `lab.protocol_species_limit`, which `lab_rw` may write).
  It **writes, as each member's own
  login**: the page's sign-in opens a psycopg connection with the member's
  login and password, kept in memory per browser session (HttpOnly,
  SameSite=Strict cookie; the server keeps no copy of the password, but
  libpq keeps it inside the open connection, `conn.info.password`, until the
  session ends). Never
  replace that with a shared login. POSTs need `X-CarasLab-Forms: 1` and a
  same-origin `Origin`, and those with a session `X-CarasLab-Login`, the
  login the page shows (an outbox item: its author's): one naming another
  login than the cookie's session (a sign-in in another tab) is 401
  `signed_out` with nothing done, so nothing is recorded under a login the
  page does not show. A lost connection (closed, or SQLSTATE class 08) signs a
  member out, and so does a login that may no longer sign in or has left
  `lab_rw`: `require_member` asks the database on the session's connection
  before every request (never cached), and answers 401 `signed_out` with nothing
  done; a timeout or deadlock is a retryable 503. A successful
  sign-in ends the session the request's cookie named (`SessionStore.remove`,
  as sign-out); a session's connection is never closed under a request that
  holds its lock (`Session.close` defers it to `with_conn`). Failed sign-ins
  pause a login after `FAILED_LOGIN_LIMIT` within `FAILED_LOGIN_PAUSE` of
  each other; once the pause has passed the count starts again. The outbox's
  sends have a timeout (`SEND_TIMEOUT_MS`) and take the network-error path;
  Discard and `flush` hold one lock (`caraslab-forms-outbox`) and write back
  an item only if it is still there unchanged (`obIfStill`). An item the server
  answers with an error of its own (`serverFault`: 500, never 502 / 503 / 504)
  steps aside (`item.aside`): it stays, the items after it are sent, and it is
  tried again last, a minute later or by *Send now*; items about the same entry
  keep their order (`sameEntry`); a server out of reach or busy stops the queue.
  A correction
  sends a datetime value or session time the person did not change as the
  text the server gave. A new entry sends the minute the form was opened at
  as that instant; a typed session time or datetime field value that happens
  twice on its date (clocks going back) is asked about, never guessed, and
  one that does not happen (clocks going forward) is refused beside its
  field, never moved (`localTimeKind`, the one classification, in the
  browser's zone), and a session time or value out of range is refused there
  too (`rangeProblem`). A note change names the
  `note_value_id` the page showed (`expect_value_id`) and is refused (409,
  nothing written) when the newest row of the entry's note is another,
  compared under the locks `fn_set_entry_note` takes; the refused item stays
  in the outbox until its author decides. A correction carries the whole
  note and tag list, so it names both as the page showed them
  (`expect_note_value_id`, `expect_tags`) and is refused the same way (409
  `entry_changed`, nothing written) when either is another by then; the
  comparison that decides runs after `fn_record_observation`, before the
  commit (`entry_changed` in `server.py`). A change of an entry's tags
  (`api/entry/tags`, no outbox) names the tags the page showed
  (`expect_tags`) and is refused the same way, compared under the entry's
  lock and the one every tag write of the event takes; the dialog stays open
  with the choice, and the person decides. **The event id belongs to the
  drawn form** (`S.inst`, `renderEntry`), never to a press of Save: every
  save of one drawing has it, a refused item (never stored) is replaced
  under it, and the form cannot be changed from the press to the answer.
  **Whatever takes a form off the screen asks `leaveForm` first** (and
  again, with its answer, after a read it waited for): with something typed
  in it that is neither saved nor in the outbox (`formUnsaved`, also what
  `beforeunload` asks) it is one question, stay or discard, Esc stays;
  otherwise none. The template builder is asked about by the same function
  (`leave`, with `leaveBuilder`; `builderUnsaved` compares it with what was
  opened or published). A change of tab leaves both as they are and asks nothing.
  **Signed out, nothing read is in the document**: `VIEWS` is the one list of
  the views; without a session they and an open dialog are kept outside the
  document (`AWAY`, where `$` finds them), given back to the same login and
  emptied for another (`forgetShown`). A dialog is never replaced by another
  (`openDialog` stacks one that opens over it), and the page's shortcuts do
  nothing while one is open.
  What an answer does to the screen it does only while the form it is about
  is still there (`sendEntry`); a refused item is never deleted by the page.
  An entry with no value, note or chosen tag is asked about. JSON bodies
  refuse fractional numbers, since every
  value travels as the text typed. After each change, once it is committed
  and answered, one background thread (`App.queue_csv`, `_csv_writer`; no
  request and no session lock ever waits for the CSV folder) has
  `csv_export.py` regenerate the subject's CSV for the project (`<root>/<project>/<subject>.csv`,
  each name made printable ASCII without what Windows forbids by
  `sanitize_component`, `~` and a hash added when it had to change)
  from the database: atomic replace, `_manifest.json` of the hashes it wrote,
  hand-edited files renamed aside, locked files retried every minute, every
  file looked at when the server starts, all read as the
  `PG*` login (`lab_forms`, `lab_ro`; without it no file is written),
  `--rebuild-csv` for all (with
  `--status-dir`, its `caraslabdb-task-status/1` file, written by
  `tools/task_status.py`, loaded by path);
  `csv_export.root_lock` (a thread lock and a file lock on
  `_manifest.lock`, shared with `--rebuild-csv`) is held from reading a
  subject's entries to writing its file. Times are in `--csv-time-zone`, else
  the login's own default zone (the session's reset value: connections set
  UTC with `SET`, never with a startup option). The page uses
  no external resources and no inline script (strict CSP), puts all
  user-typed text in with `textContent`, uses relative URLs (it is served
  under `/forms/` by the proxy), and keeps every entry in an IndexedDB outbox
  until the server confirms it; replays are idempotent by the client-minted
  event id. Shortcuts: Ctrl+S, Ctrl+K, Ctrl+E, Alt+P, Alt+1..4, Ctrl+O,
  Ctrl+?, F1. **Help** (`forms.md` §2; the "help" section of `forms.js`): every
  view and dialog has a link to the lab's wiki and F1 opens it. `HELP_TOPICS`
  is the one table of addresses, held equal to `wiki/help-topics.json` by
  `tests/check_wiki.py`; the base is `--help-url` (https or relative; "" hides
  all), told by `api/session`. A new dialog or view gets a topic (`openDialog`'s
  second argument; without one it takes the view's). **Offline** (`forms.md` §7, §8): `forms-sw.js`, a service worker,
  keeps only `forms.html` / `forms.js` / `forms.css` (hashes written into it
  by the server, a cache per version), never an `api/` answer; every JSON
  answer states the cookie's session (`X-CarasLab-Session-Login` /
  `-Expires-In`), and while the server cannot be reached the page lets new
  entries into the outbox only for that login and only until that stated
  end, using what it read (IndexedDB `caraslab-forms-context`, cleared by an
  explicit sign-out; never a password). An entry sends `form_version`; one
  whose subject form has moved since is 409, not stored, and its author chooses
  (`item.moved`, `versionChoices`; on the form `inst.chooseVersion`): *Continue on
  version N* (`continueEntry`: a new drawing filled in with what fits, the rest
  listed; the refused item is named in `item.replaces` and deleted only in the
  transaction that takes out the sent one) or *Save as version M*
  (`keep_form_version`). Never either one silently. *Import (JSON)*
  checks every item's shape, never writes over an id with other content, and
  holds what it adds until its author, signed in, checks and sends it.
  **Versions** (`forms.md` §3, §3.1; the "versions of a template" section of
  `forms.js`): a publication names the version, label and description its draft was
  made from (`expect_*`, 409 `form_changed`), a move of one or many subject forms
  the version shown for each (409 `version_changed`, all or none, under the rows'
  locks; `move_subject_forms` in `server.py` is the one writer), and the person
  decides. The list of entries has every field of the versions listed
  (`entry_columns`), and *not on vN* is never shown as a blank; a value's label is
  its own version's, here and in the plot. The codebook (`_codebook.csv`, one per
  project folder, `csv_export.export_codebook`; key `(None, project)` in the
  writer) is where a column's and a code's meaning per version is written; the
  subjects' CSV files get no column for it.
  **Markdown in a template's texts** (`forms.md` §3; the "Markdown in a
  template" section of `forms.js`): an instruction (blocks), a heading and a help
  line (inline). Rules a change must keep: it is stored as typed and read only in
  the page; built from elements and text nodes, never markup, no image, links
  http(s) only; and what may be a measurement, path or file name keeps every
  character (`> 80%`, `2*3*4`, `*.mat`; a numbered list keeps the numbers typed).
  **Plot over sessions** (`forms.md` §2.1; `GET api/series`, the "plot"
  section of `forms.js`): one field of the form over the subject's sessions,
  and for a number field every other subject on the template and the mean
  per session number. It only reads, over `lab.observation_active`. Rules a
  change must keep: the session number is numbered by the database
  (`row_number()` by session time, then entry id, the CSV's order), every
  active entry counting whether or not it has a value; a value is shown as
  the text stored and a session without one is a gap, never joined across;
  the mean is the server's, in exact `decimal` arithmetic (`mean_text`,
  half away from zero, `MEAN_EXTRA_PLACES` more decimals than the values,
  all written), never a JavaScript float, and its n is shown; a read over
  `SERIES_LIMIT` entries is refused, never cut short; choices are not
  compared across subjects. The plot is SVG built in `forms.js` and styled
  by classes in `forms.css` (no chart library, no `style` attribute: the
  CSP allows neither).
  **Tags** (`forms.md` §2.2; the "tags" section of `forms.js`): the entry
  form's *Tags* field shows the template's own tags and a picker of the
  existing ones; *Tags* on an entry's row changes them later; the builder
  has *Tags on every entry* and the Templates tab a tag list. Rules a
  change must keep: **the picker of an entry never makes a tag**
  (`allowNew` is for the builder and the tag list only, and the database
  refuses an unregistered tag on an entry whatever the page does); nothing
  typed is rewritten beyond the case of `A`-`Z` and surrounding spaces (a
  spelling that would fit is offered, never applied); the CSV's `Tags` column and every
  list show `display_tag` (a bare tag without `tag:`).
  **Baseline weight** (`forms.md` §2.3; `GET`/`POST api/baseline`, the
  "baseline weight" section of `forms.js`): the subject variable
  `baseline weight`, changed from the subject's card. Rules a change must
  keep: it is written through `lab.fn_set_variable` only (units given only
  when the variable is not defined yet, `g`); the value is the text typed,
  held to `fn_form_number_ok` and more than 0, never rewritten; a change
  names the `latest_value_id` the page showed and is refused (409, nothing
  written) when the newest row for that subject and variable is another,
  compared under the lock `fn_variable_value_policy` takes; it needs the
  server (no outbox); and the form being filled in is not redrawn, only its
  header.
  **The colony** (`forms.md` §2.4; `GET api/colony`, `POST
  api/colony/save` / `pups` / `limit` / `assign` / `withdraw`, the "colony" section
  of `forms.js`, the Colony tab, Alt+4, `#colony`): pairs, litters,
  protocols with their approved numbers, and the assignment log. Rules a
  change must keep: it needs the server (no outbox); the identifiers come
  from `COLONY_KINDS`, never from a request; every editable column travels
  as the text PostgreSQL prints, and a change names the record as the page
  read it (`expect`, compared under the row's `FOR UPDATE` lock: `409`,
  nothing written, when it differs) and writes only the columns that
  differ; a blank field is NULL, a date `YYYY-MM-DD`, a count plain digits,
  nothing rewritten; "expired" is `lab.fn_protocol_expired`'s and the counts
  `lab.protocol_usage`'s, never the page's; no number or record is deleted.
  A new litter's id and number are suggested, never applied unseen
  (`litterIdSuggestion`, `litterNumberSuggestion`: in their fields, with what
  they follow from), and its pups are written with it in one transaction
  through `lab.fn_add_litter_pups`. A pup's subject id is assigned, never
  typed: the database's next ones (`lab.fn_next_pup_ids`, the one definition;
  `next_pup_ids` in `api/colony`), which neither the page nor the server works
  out; the server holds a request to them (`colony_pups`: `409` with
  `pup_id_highest` and `next_pup_ids`, and the page renumbers its rows and asks
  to look), and one
  sent twice is told that its pups are registered, never given new ids.
  The approved numbers' dialog shows each species' own number and note; what is
  typed for one is never sent for another, nor dropped unsaid (`colonyLimit`).
  `#colony/add-litter[/<pair>]` opens the
  dialog (the dashboard's links). While `lab.colony_entry` says `master_log`
  (`entered_in` in `api/colony`) the tab shows a notice and offers the approved
  numbers only, and the four other POSTs (`colony_writes`) are answered `409`
  `CLB11` before anything else is judged; the triggers decide, the page and the
  server only say it.
  **Locked projects** (`forms.md` §2.5; `POST api/project/lock`, `project_lock` in
  `api/projects` / `subject` / `context`, the "locked projects" section of
  `forms.js`): the database decides, the page only says it, and draws no form
  again for it; an unlock names the `lock_id` shown (409 `lock_changed`, nothing
  done, when it is another); no outbox; nothing says "unlocked" of a project.
  **Weight against the baseline** (`forms.md` §2.3; `latest_weight` in
  `api/subject` / `api/context`, the "weight against baseline" section of
  `forms.js`): the subject's card is orange below 85% of the current
  baseline and red at 80% or lower. The weight is the newest by session
  time of the husbandry weights and the values of the field a template
  version marks `"body_weight": true` (one `number`/`integer` field in `g`,
  never `kg`, held by `fn_form_definition_problems`), of the subject's waiting
  outbox entries and of the value typed in the open form. Rules a change
  must keep: the comparison and the percentage are exact (decimal text as
  BigInt, never a JavaScript float); a percentage shown never sits on the
  other side of 80 or 85 from the exact value; only `g` is compared (never
  `kg`, which is not converted), a baseline without units is taken as g (as
  the husbandry grid and `SubjectCache` take it) and the page says so,
  anything else is said, not guessed; the server returns the
  text stored and does no arithmetic. An unmarked field is never a body weight:
  when the newest entry is on a version that lost the mark, the card, the form's
  top and the dashboards say so (`weight_unmarked`, `newestUnmarked`). **Project badges**: `api/subject`
  and `api/context` carry `project_badge` (the stored SVG text, NULL when
  none) on the subject and each subject form; `badgeImg` shows it on the
  subject card, each subject form and the entry form's title, as an `img`
  from a `data:` URL, never as markup. The MATLAB app's husbandry grid (in
  CarasLabDB-app) colours a typed weight by the same rule: a change to the
  rule is a pull request there too.
- **`mcp-server/`** — a Python **read-only** Model Context Protocol server
  (`src/caraslabdb_mcp/`) that gives an LLM agent typed `get*` tools over the
  schema's read surface (reference tables, subjects/sessions, events and
  their detail rows, artifacts, verifications, `fn_artifact_lineage`,
  provenance edges, `fn_check_integrity`, and the tag tools `get_tag_namespaces`,
  `get_tags`, `get_entity_tags`, `find_by_tags` plus `tags`/`any_tags`/`none_tags`
  filters on the entity tools, and the NAS-search tools `get_scan_directories`,
  `get_scan_runs`, `get_scan_files` in `tools/scans.py`, over
  `lab.scan_directory_status`, `scan_run` + `scan_run_result`, `scan_file` and
  `scan_file_latest`, `get_project_locks`, and `get_breeder_pairs`, `get_litters` (`tools/breeding.py`),
  `get_protocols`, `get_protocol_assignments`, `get_protocol_usage`
  (`tools/protocols.py`)). Its one hard invariant is that it cannot write: no write
  tools, every query inside a rolled-back `SET TRANSACTION READ ONLY`
  transaction, and a `SELECT`-only role. No tool accepts a table/column name or
  raw SQL, and every list tool is bounded by `limit` (default 200, max 1000).
  Every tool is registered with `annotations=READ_ONLY` (`readOnlyHint`; a
  unit test fails for one without it, and a write tool must never carry it).
  Values are exact: `numeric` as a string, `scan_file.mtime_ns` (a bigint
  beyond 2^53) as text, `json`/`jsonb` as their JSON text
  (never decoded, which read their numbers as floats). `--conninfo` (a libpq
  string, refused with a password in it) and `--require-read-only-role` (a
  login with any way to write to `lab` -- a table or column write privilege,
  or EXECUTE on a `SECURITY DEFINER` function -- is refused on every call,
  not only warned about) are for a program that starts it on a workstation
  (`mcp-server.md` §5, *A desktop agent on a workstation*). Such a program
  relies on the command `caraslabdb-mcp`, those two options, the annotations
  and the exact text content, so a change to them is a change for it.
  The schema's table and column names are hard-coded — the event-detail
  tables/columns in `src/caraslabdb_mcp/schema_map.py`, the rest in the
  per-tool filter signatures under `src/caraslabdb_mcp/tools/` — so a schema
  change must be mirrored there (and, after launch, `db.SCHEMA_VERSION`
  bumped; a new table or view also needs its `db.DEFAULT_ORDER_BY` entry).
  See
  `design_docs/mcp-server.md`.
- **`tools/`** — Python scripts, cross-platform, standard library only except
  that the verifier, the NAS importer, the integrity report and the master log
  sync need psycopg, and the last also `cryptography` (RS256; never
  hand-rolled):
  `backup_lab.py` (database + roles +
  manifest; a psql session that reads no table exports a snapshot and holds
  it open while `pg_dump --snapshot` dumps it and the manifest is counted in
  it, so both have the same rows; the manifest holds, per table, its row
  count and a content digest (`MANIFEST_QUERIES`, the same text in
  `restore_lab.py`: two sums of 60 bits of the SHA-256 of each row as text,
  with the settings that decide that text fixed in the transaction), the
  append-only tables (those under `lab.fn_forbid_mutation`), `snapshot_at`,
  the code version and commit, and the SHA-256 of the `.dump` and the
  `.globals.sql`; the dump is verified by reading it to its
  end, never `pg_restore --list` alone;
  prunes only after success, and never the first set of each of the last
  `--keep-monthly` months (12); an append-only table with fewer rows than in
  the newest earlier set that is not itself marked `fewer_rows|` fails the
  run, exit 1, with the set written and copied and nothing pruned, until one
  run with `--accept-fewer-rows`, whose set is the next reference;
  `--check HOURS` for monitoring, which compares the two files with the
  manifest's SHA-256 and reads
  the newest dump to its end too (`--second-copy`: the same of the copy,
  task `backup_copy_check`; `--digest-only`: no PostgreSQL program);
  `--pull-from SOURCE` is run on another computer as another account, copies
  the sets its folder lacks by their SHA-256, never replaces or removes one
  because of the source, reports a source set that is no longer the one
  pulled, and connects to nothing (task `backup_pull`); `--copy-to` for an off-machine copy,
  `--also-copy PATH` for the server's own files -- configuration, TLS key,
  launchers -- into the set's `config_<db>_<stamp>` folder, listed with their
  SHA-256 in the manifest and checked by `--check`, a path that is not there
  failing the run;
  `--pg-exec` keeps working: every program goes through the prefix, and
  a dump made through it is written through a pipe, never given the file),
  `restore_lab.py` (roles +
  database into a NEW database, a role's settings in that database included,
  checked against the manifest: every table's row count and content digest,
  exit 3 when one differs, by the counts alone for a set whose manifest has
  no digests, and said; `--drill BACKUP_DIR` is the scheduled restore drill,
  task `restore_drill`: the newest set, its files first compared with the
  manifest's SHA-256, restored into `<db>_drill_<UTC time>`, compared, and
  that database dropped again whatever the comparison said -- only a database
  this run created),
  `check_schema_drift.py` (the deployed database's `pg_dump --schema-only`,
  privileges included, against `schema.sql` + `grants.sql` installed in a
  scratch database it creates and drops, never one that existed; line
  endings are not compared (a CR before an LF is ignored, also inside
  function bodies), so a database installed from a CRLF checkout equals one
  from an LF checkout; a grant to
  a role the repository's grants do not name is deployment-specific and must
  be listed in `--expected-grants`; exit 0 / 1 differs, report in
  `--report-dir` / 2; `--status-dir` writes `schema_drift.json`,
  `caraslabdb-task-status/1`, with a private writer until the shared one),
  `verify_artifacts.py` (hashes the files under mounted storage roots and
  records each check through `lab.fn_record_verification`: a new result is
  a row of `artifact_verification`, the same result again a repeat; needs a
  login inheriting `lab_rw`;
  `missing` only for a path not found while its root still looks mounted --
  same device, not empty, looked at again before each `missing` -- any other
  error skips the file, a root that drops skips its remaining files;
  `--max-hours` ends a run between files, not a failure, and `--log-file`
  keeps the lines about files; exit 0
  / 1 missing or mismatch / 3 a file not checked / 2 usage, connection or a
  database error),
  `check_integrity.py` (the scheduled integrity report: calls
  `lab.fn_check_integrity()` once in a READ ONLY transaction, a `lab_ro`
  login is enough, and prints every row as
  `time|severity|check|subject|detail`, errors first; `--log-file`,
  `--status-dir` writes `integrity_check.json`; exit 0 no `error` row
  (warnings do not change it) / 1 one or more / 2 usage, connection or a
  database error),
  `pitr_lab.py` (point-in-time recovery, a tool of its own: `init-archive`
  marks the WAL archive folder with the server's system identifier, which
  the helpers require; `archive-wal` / `restore-wal` are the server's
  `archive_command` / `restore_command` -- a temporary file, fsync, placed
  without ever replacing a file, the same bytes again is success, a segment
  whose header is not its name's or the archive's system is refused;
  `restore-wal` exits 1 only for a file not archived and 126, which stops
  recovery, for anything else; `base-backup` is `pg_basebackup` plain with
  a SHA-256 manifest, `pg_verifybackup`, and prunes base backups and older
  WAL only once the archive holds the new backup's last segment; `check`
  for monitoring (also: each archived segment after the oldest base backup
  is, by its header, the one its name says; `--verify-base-every HOURS`
  reads the newest base backup again only when the last reading that passed,
  recorded in its folder's `verified.json`, is older, and one that failed at
  every run, so that the check can run hourly); `prepare-restore` builds a NEW data directory recovered
  to a zoned time or the end of the archive, pausing at the target, never in
  a non-empty folder; no `--pg-exec`: it runs where the cluster's files
  are), `task_status.py` (the status files of the scheduled tasks,
  `--status-dir DIR` writes `DIR/<task>.json`, format
  `caraslabdb-task-status/1`, atomically, whatever the outcome; a failure to
  write one never changes the exit code; run as `task_status.py check
  --status-dir DIR` it reads them and exits 1 for a task that failed, is
  stale, missing or unreadable, with `--mail-to` mailing that report;
  `--mail-always` sends it when every task is ok too, the weekly sign that
  the check and the mail still work;
  `finished_at` is never earlier than
  `started_at` (the writer clamps it: the wall clock can step back during a
  task); a run that sets `run.detail` also leaves `DIR/<task>.detail.json`,
  format `caraslabdb-task-detail/1`, for the dashboard's Backups page: facts
  only -- text, whole numbers, true, false, null -- never a judgement, a
  fraction or a secret, written after the status file and never by a run
  that had none (`write_detail`); `run_task(task, body, argv)` and
  `write_status(...)` are its API, `DEFAULT_STALE_HOURS` the task names,
  `OPTIONAL_STALE_HOURS` those known but expected only with `--expect`),
  `import_nas_files.py` with its package `tools/nas_import/` (searches the
  directories listed in `lab.scan_directory` for files not yet registered and
  registers a session, an event and `artifact` rows with `ok` verifications:
  `run` is the scheduled, unattended search of the directories that are due
  (`lab.fn_scan_due()`), needs a login inheriting `lab_rw` that also holds
  INSERT on the three scan logs (`lab_scanner`) or the owner, and exits 0 / 1
  (a directory `failed` or `unreachable`, a due directory not searched
  because the connection was lost on it, or a report that could not be
  written) / 2 (usage, connection, missing privilege); `check` is its
  monitor and only reads: exit 1 when a directory that is not `off` had a
  search end `failed` or `unreachable` in the last `--failed-within` hours
  (26; 0 off; read from `lab.scan_run_result`, since the next wake replaces
  `nas_search.json`), when a directory is overdue, two overlap,
  more than one directory that is not `off` names the same `pair_with`, a
  directory that is not `off` is paired with one of another `time_zone`, or a
  due directory's root was not given with `--root` (it also prints how many
  groups wait for a recording whose directory is not in `register` mode; that
  does not change the exit code); `scan` / `apply` are the reviewed path:
  `scan` writes nothing to the NAS, the database or the cache and leaves a
  plan file, a CSV and a text report in `--out` (exit 1 when a named
  directory could not be listed completely), and `apply PLANFILE` writes
  exactly the plan a person has read, as the same kind of login as `run`
  (exit 0 / 1 when a group was refused / 2 for a plan that cannot be used --
  edited, truncated, another format, another database, a root not given --
  with nothing written); `run` and `check` take `--status-dir` and write
  `nas_search.json` / `nas_search_check.json`, `run --now` / `--dry-run`,
  `scan` and `apply` none; see `design_docs/nas-import.md` and the invariants
  under "Directory searches" below), and
  `sync_master_log.py` with its package `tools/master_log/` (for the
  transition only: the one-way copy of the lab's master log, a Google Sheet,
  into the colony's tables; `check` / `sync` / `verify`, exit 0 / 1 something
  needs a person or a precondition stopped it / 2; see
  `design_docs/master-log-sync.md` and "The master log sync" below).

- **`wiki/`** — the pages of this repository's GitHub wiki, as files (one
  Markdown file per page, `_Sidebar.md`, `_Footer.md`), for two readers: a lab
  member who enters and looks at data, and whoever runs the server. It is a
  guide that links to `design_docs/` for the full rule and repeats none of it;
  the repository's documents are the authority. `.github/workflows/wiki.yml`
  publishes the folder to the wiki at every push to the default branch that
  touches it (it adds and changes pages, never deletes one), so the wiki is
  never edited on GitHub. `wiki/help-topics.json` (format
  `caraslabdb-help-topics/1`) maps a topic key to a page and a heading; a
  heading a topic names is plain letters, digits and spaces and unique on its
  page, since its text is its anchor. Rules a change must keep: **a change to a
  page, a label, a shortcut or a message is made in `wiki/` in the same
  change** (`tests/check_wiki.py`, no database: every link, anchor and topic
  resolves, no page is outside the sidebar, the web pages' tables of help topics
  say what `help-topics.json` says, and every bold or italic phrase is
  a label of the pages' own source, listed in its `LABELS` with the file and
  the text that proves it, or plain emphasis listed in `PLAIN`); nothing
  planned or future; examples are gerbils with ids like `SUBJ-ID-0123`; no
  real person, protocol number, host, path or spreadsheet id (the wiki is
  public).

Read `design_docs/overview.md` first for the conceptual model, then
`design_docs/database-design.md` for the table-by-table rationale — both are
short and are the intended entry point, not just reference material.

**Production target:** a MECM-managed (Microsoft Endpoint Configuration
Manager) Windows 11 machine used as the lab's server;
`design_docs/deployment-windows.md` is the primary deployment guide (Linux and
Synology guides are alternatives). Role model (`grants.sql`): the schema is
owned by a dedicated non-superuser admin role that also applies migrations;
`lab_rw` and `lab_ro` are group roles, never logins; each lab member has
their own login `IN ROLE lab_rw`, and the dashboard and MCP server each have a
login inheriting `lab_ro`; the scheduled NAS search has `lab_scanner`, in
`lab_rw` plus INSERT on the three scan logs, which `lab_rw` lacks; the master
log sync has a login in the group role `lab_log_sync`, which is in `lab_rw`,
holds no privilege of its own and only marks that login (`lab.colony_entry`
goes by the mark). Never
document or code a shared `lab_rw` login.

## Core design: events, not files

The schema is organized around an **append-only event log**, not mutable
records:

- **`event`** is a base table; each of the 9 event types (`birth`, `surgery`,
  `recording`, `behavior`, `husbandry`, `endpoint`, `histology`, `analysis`,
  `observation`) has its own detail table (class-table inheritance). Type correctness is
  enforced declaratively via `UNIQUE(event_id, event_type)` + a composite FK
  on each detail table — not by trigger.
- **`artifact`** rows are files on the NAS (path + checksum), each pointing at
  the `event` that produced it. **`event_input`** records which artifacts an
  event consumed. Together these form the provenance DAG, walkable via the
  recursive `fn_artifact_lineage(artifact_id, 'up'|'down')` SQL function.
- **Immutability.** `UPDATE`/`DELETE` are blocked by triggers
  (`fn_forbid_mutation()`) on `event`, every `*_event` detail table,
  `artifact`, `event_input`, and the logs `artifact_verification`,
  `maintenance_log`, `row_history`, `schema_version`, `tag_assignment`,
  `variable_value`, `retraction`, `artifact_disposition`, `artifact_copy`,
  `project_lock`, `form_version`, the NAS-search logs `scan_run`, `scan_run_result` and `scan_file`, and the
  protocol log `protocol_assignment` with `protocol_assignment_withdrawal`.
  Corrections are made
  by inserting a new row whose `supersedes` column points at the row it
  replaces. `event_active` / `artifact_active` views filter to current rows
  (neither superseded nor retracted); a partial unique index on `supersedes` keeps correction
  chains linear (no forks). An artifact correction may describe the same file
  as the row it replaces (that is how a corrected event's files are
  re-pointed); only one *active* row per file is allowed.
- **Retraction** withdraws an event or artifact entered in error:
  `lab.fn_retract('event'|'artifact', id, reason)` appends a `retraction`
  row; the row stays, leaves the `*_active` views, and superseding it later
  restores it (the successor is active; a form entry's correction is refused
  instead with `CLB10`, by `fn_record_observation` and, for every other way,
  `trg_event_supersede_same_type`). Not a substitute for a correction.
  `trg_retraction_policy` decides under an advisory lock per row
  (`lab.supersedes:<kind>:<id>`) that a correction's insert takes too
  (`trg_event_supersede_same_type`; `trg_artifact_acyclic`, after the
  provenance lock and before `trg_artifact_unique_active`'s file lock), so a
  retraction never passes while a correction of the row is uncommitted.
- **File disposition** records what became of a registered file:
  `lab.artifact_disposition` (`replaced` / `moved` / `deleted` / `restored`,
  with a successor row for a move, and for a replacement when it is
  registered) is an append-only log that belongs to the *file* (root, path,
  checksum), like verifications; `artifact_disposition_latest` is each file's
  state and `artifact_present` the active rows whose file is still where the
  row says. The row stays active -- a disposition is neither a correction
  (lineage would follow it to the new bytes) nor a retraction -- and
  `trg_artifact_disposition_policy` (advisory lock per file) allows a
  disposition only while the file is present and `restored` only while it is
  not. The integrity checks of files (`artifact_verification_failed`,
  `artifact_never_verified`, `duplicate_active_path`) read `artifact_present`,
  and `tools/verify_artifacts.py` checks only present files.
- **Copies** (`lab.artifact_copy`, `database-design.md` §4.5): an
  append-only log that the file of `artifact_id` was copied from the file of
  `source_artifact_id` (both stay present; it is neither a disposition nor a
  correction). It belongs to the files, like a disposition.
  `trg_artifact_copy_policy` (one advisory lock for all copy records)
  requires the same checksum and algorithm at another place, one source per
  file (through any of its rows), and no cycle. `provenance_edge` lists each
  as a `copy_of` edge (copy to source); `fn_artifact_lineage` does not follow
  them. `recorded_login` / `recorded_by` are stamped like the other logs'.
  On a copy or a move the file's current tags and variables are carried onto
  its row at the new place, in the same transaction;
  `lab.fn_carry_variables(kind, old, new, p_skip_existing)` keeps each
  value's `set_at` / `set_by`, and with `p_skip_existing` leaves a variable
  the row there already has as it is.
- **A correction, a move and a copy are each one function**:
  `lab.fn_supersede_event`, `fn_supersede_artifact`,
  `fn_record_artifact_move`, `fn_record_artifact_copy` (their comments in
  `schema.sql` are the full rule). They write the successor or the row at the
  new place and everything it takes over (edges, files, tags, variables, the
  check, the disposition or copy record), and answer what was carried and
  what was not; none of it is in a client. Rules a change must keep: a
  carried column never leaves the database (`INSERT ... SELECT` of the old
  row through `jsonb_populate_record`, so a new column is carried without a
  change here; one that is NOT NULL with a default is added to the defaults
  of a correction given whole, and one of a new type to
  `lab.fn_record_columns` -- `schema_test.sql` fails otherwise); a caller's
  key is compared with the table's columns as data, never put into a
  statement; the row that is made keeps the producing event its source row
  names. Their errors are `CLB02` (as `fn_record_event`'s) and `CLB05` to
  `CLB09`, each with a beginning no other error has, on which the R client
  relies. **Lock order**, theirs, the triggers' and `fn_record_event`'s: the
  event's `lab.supersedes` lock, the provenance lock (shared by a move or
  copy), the artifacts' `lab.supersedes` locks by id, the file locks sorted
  by key; what is carried is read after them (`check_schema_concurrency.py`
  runs them against each other).
- The mutable tables (reference, project, `subject`, `session`) are edited in
  place, and the `fn_log_row_change` triggers record every UPDATE/DELETE in
  `row_history`.
- Two timestamps per event: `occurred_at` (when it happened) vs. `recorded_at`
  (when the row was inserted) — they routinely differ.
- **Recording an event with its files: `lab.fn_record_event(p_record jsonb,
  p_digest text, p_skip_missing boolean DEFAULT false) RETURNS jsonb`** is the
  write path of an analysis, recording, behavior or husbandry event with its
  detail row, input edges and output files (the contract is §5 of
  CarasLabDB-client's `docs/architecture.md`; the function's comment in
  `schema.sql` is the full rule). The clients check their arguments, call it
  and return its answer; none of its rules about tables is in a client. It is
  idempotent by the caller's event id and digest (`attributes.client_digest`,
  stored in lower case): the same id and digest is `existing`, sent again by
  two writers at once too (an advisory lock per event id, so the second waits
  and is told `existing`, never a key violation); another digest is `CLB01`.
  Value problems are `CLB02` (DETAIL a JSON array of `{field, problem}`, all
  reported together, before anything is locked or written): a time without
  its offset or outside 1990-2200, a fraction in a whole-number column, a member that is not in
  the fixed lists, a reserved `attributes` key, a duplicate input or output.
  A file only withdrawn rows describe is `CLB04`, never reused. **One piece
  of work is one event**: a record may name its work (`work_key`, 1 to 200
  printable ASCII characters without a space, compared byte for byte; kept in
  `attributes.work_key`, one event that is no correction per event type and
  key, `uq_event_work_key_original`). A record under a new id whose work an
  event of its type records already is a second record of that work, from
  another sender: nothing is written, the outcome is `same_work` and
  `event_id` that event's version in force, with what the record names that
  the database lacks reported as `existing` reports it (an output no active
  row describes has `artifact_id` null). The first record stands and the two
  are not compared, except that a retracted event, or a record that names
  another session or subject than the event's, is `CLB14`, nothing written.
  A record without `work_key` is treated as before there was one. The four
  messages begin exactly `the record cannot be stored: `, `event <uuid> is in
  the database already as a different record`, `outputs[N]: no active row
  describes the file ` and `the work is recorded already as event <uuid>, and
  this record cannot join it: `, and no other error the function raises
  begins like one: the R client has no SQLSTATE and tells them apart by those beginnings
  (`schema_test.sql` asserts each with its SQLSTATE). Detail columns come
  from a fixed list per event type inside the function (static `INSERT`s;
  never a caller's key used as a name), numbers are read from the JSON text
  and keep every digit, a file already registered with the same bytes keeps
  its active row (`attributes.unchanged_outputs`), an output's `replaces` is
  recorded as a `replaced` disposition and a file written again after a
  `deleted` one as `restored`, and with `p_skip_missing` what is not in the
  database yet is left out and reported (`skipped_inputs`,
  `skipped_replaces`, reported again by `existing`). It is `SECURITY
  INVOKER` (a `lab_ro` login is refused at the first `INSERT`). **Lock
  order**, so two senders never wait for each other in a circle: the
  event's id, then for a new id that names its work the work's lock
  (`lab.record_work:<type>:<key>`, which nothing else takes), then when there
  are inputs the event's `lab.supersedes` lock
  (shared) and the provenance lock, as `trg_event_input_acyclic` takes them,
  then the file locks of `trg_artifact_unique_active` and
  `trg_artifact_disposition_policy` for every file the record names, sorted
  by key; the triggers then take the same locks again. Its helpers
  (`fn_record_value_check`, `fn_record_members`, `fn_record_file_state`) pin
  `search_path` like every function. A new detail column of one of the four
  types is added to the function's list and its `INSERT`, with an assertion
  in `schema_test.sql`. The other writes of a client (a session, a subject, a
  storage root, a later input edge, a later file, a disposition) are single
  statements or existing functions.
- **Who wrote a row.** `recorded_by` / `created_by` / `verified_by` /
  `applied_by` / `retracted_by` / `set_by` / `assigned_by` / `withdrawn_by`
  name a person. The database also
  stamps the login: `event.recorded_login`, `artifact.created_login`,
  `event_input.recorded_login` (with `recorded_at`, the database's clock),
  `subject.created_login`, `session.created_login` and the `created_login` of
  `project`, `breeder_pair`, `litter` and `protocol` (never changed
  afterwards, `trg_*_created_login_guard`),
  `artifact_verification.verified_login`, `tag_assignment.applied_login`,
  `retraction.retracted_login`, `variable_value.set_login`,
  `protocol_assignment.assigned_login`,
  `protocol_assignment_withdrawal.withdrawn_login` and, for the NAS
  search, `scan_directory.created_login` and `scan_run.run_login` are set to
  `session_user` by the `trg_*_stamp_login` triggers whatever the client
  sends (NULL only on rows older than pre-launch schema version 4). Clients never send them
  and do not carry them forward in a correction. `lab.person.db_login` maps a
  login to a person (`lab.fn_current_person()`); the database fills the
  person column from it when the client names nobody, and the clients use it
  to resolve the current person. Only the admin may set `db_login`
  (`grants.sql`). Onboarding = a login `IN ROLE lab_rw` + a person row with
  `db_login`; offboarding = `ALTER ROLE ... NOLOGIN`, never `DROP ROLE` (the
  name is in the log). `lab_rw` cannot change `subject.subject_id`,
  `UPDATE lab.person`, set `db_login`, or `INSERT lab.event_type`. The only
  rows it may `DELETE` are a project's membership and documents
  (`lab.project_member`, `lab.project_artifact`; the removed row stays in
  `row_history`). A project is never deleted: it is set `is_active = false`.
- **Corrections and the graph.** Provenance edges are immutable, so after a
  correction they still name superseded rows. `fn_artifact_lineage(id, dir,
  follow_corrections := true)` therefore resolves every node to its current
  version by default (`fn_event_current` / `fn_artifact_current`,
  `fn_event_versions` / `fn_artifact_versions`); pass `false` for the rows as
  recorded (a NULL direction or NULL `follow_corrections` raises).
  `'up'` and `'down'` walk one graph: a retracted row is walked
  through and returned in both directions (never pruned, so nothing beyond
  it is hidden), and the result does not mark it. The graph stays acyclic:
  `trg_event_input_acyclic` checks each edge, `trg_artifact_acyclic` each
  artifact correction (which may re-point a file at another event), under one
  advisory lock. `event_version` / `artifact_version` are the full-history views
  with `superseded_by`, `is_current` and `is_retracted`. Verification belongs to the *file*:
  `artifact_verification_latest` gives each artifact row the latest check of
  its (root, path, checksum) across every row describing it, so a correction
  does not lose a failed check; "latest" is `verified_at` (when the check was
  made), and `trg_verification_not_future` refuses a `verified_at` more than
  five minutes ahead of the database's clock; `trg_verification_observed`
  refuses an `ok` whose `observed_checksum` is not the artifact row's
  checksum and a `mismatch` whose `observed_checksum` is (NULL is allowed
  for `ok`). `trg_artifact_matches_event` requires an
  artifact's subject/session to agree with its producing event's.
  **A check is recorded through `lab.fn_record_verification`**: a check
  that finds the file's latest result again (same status and observed
  checksum, not dated before that result was last seen) is counted in
  `lab.artifact_verification_repeat` against that result's log row (count,
  latest time, person, login) instead of appending a row, so the log grows
  with files and changes of result, not with checks; the view reports
  `verified_at` / `verified_by` of the latest repeat, `result_since` and
  `n_checks`; `artifact_verification_history` is the log with each row's
  `n_checks` and latest check, which the clients' and the MCP server's
  history reads use. The repeat table is mutable but only forward
  (`trg_verification_repeat_guard`: one more repeat per change, never an
  earlier time or another log row, no DELETE / TRUNCATE, login stamped, and
  only of the file's latest result, decided under the file's lock: a repeat
  written by hand against an older `ok` would bring it back over a later
  `mismatch` with no row added to the log) and
  is deliberately not in `row_history`. A check's `verification_id` is the
  database's (`trg_verification_id`), whatever the row came with: it breaks
  the tie between two checks of one file made at the same time. A plain `INSERT` into the log is
  still a check, appended; the NAS importer's unattended run records its
  first check of a file that way, since it only adds rows (its statement
  audit in `tests/check_import_nas_files.py` holds it to SELECT and INSERT).
- **Nothing is written to a version a correction has replaced.** A value, a
  tag (add or remove) or an input edge on a superseded event or artifact, and
  a new artifact row (no `supersedes`) that names a superseded event as its
  producer (unless an active file of that event has the same bytes: another
  place of it), is refused by `lab.fn_require_in_force`, the one definition (SQLSTATE `23514`,
  message beginning `event <uuid> was corrected by <uuid>: ` or `artifact
  <uuid> was corrected by <uuid>: `, on which clients rely). It takes the
  correction's lock (`lab.supersedes:<kind>:<id>`), shared, and a caller takes
  it **before** any lock a correction may ask for later (the provenance lock,
  a newly registered tag's row), or the two deadlock
  (`check_schema_concurrency.py`). A correction reads the edges and tags it
  carries after it has inserted its row, never before.
- **Dates and times a client gives are finite and from 1990 up to 2200**:
  `lab.fn_time_in_range` / `lab.fn_date_in_range`, in a `<table>_time_range_ck`
  per table (functions, not constants in the CHECK: `pg_dump` prints a
  `timestamptz` constant in the session's zone, and the drift check would
  differ). A new date or time column gets one, or is listed in
  `schema_test.sql` as the database's own. The two `fn_record_*` functions
  report such a time as `CLB02`.
- **Names that look the same are one name.** `subject_id` is printable ASCII
  without a space at either end and unique whatever the case of `A`-`Z` and the
  leading zeros of each run of digits (`uq_subject_id_key` on
  `lab.fn_subject_id_key`, the one definition; folded with `translate`, never
  `lower()`): `SUBJ-ID-597` and `SUBJ-ID-0597` are one animal. The key only
  compares: an id is stored and looked up as written, never padded or stripped,
  and `fn_rename_subject` may respell a subject's own id;
  `person.full_name`, `project.name` and `storage_root.name` are not empty, without control
  characters, and without white space of any kind at either end;
  `storage_root.name` is unique whatever the case of `A`-`Z` too.
- **File and folder names are printable ASCII.** The five path CHECKs
  (`session`, `artifact`, `project_artifact`, `scan_directory`,
  `scan_file`) refuse a character outside space..`~` and the characters
  Windows does not allow in a name (`< > : " | ? *`), never rewriting it:
  outside ASCII one name has several spellings (NFC / NFD, case folding by
  collation), so one file could be two rows. They also refuse a file or
  folder name that ends in a period or a space (`[. ](/|$)`): Windows drops
  both, so `REV-1.` and `REV-1` would be one folder there and two rows here.
  Variable, form and tag names are
  ASCII too: `lab.fn_canonical_variable` folds only `A`-`Z` and ASCII white
  space (never `lower()` or `\s`, which follow the collation:
  `lower('İ')` is `i` under one, two characters under another) and the
  name CHECKs refuse the rest; `lab.fn_canonical_tag` folds only `A`-`Z` the
  same way and leaves any other letter for the tag CHECKs to refuse; the
  clients' variable-name and tag normalizers and the
  forms page's `canonicalName` fold exactly that and refuse a no-break space
  or an accented letter. NaN and the infinities are refused in every numeric
  column of a detail table (`weight_g > 0` alone lets them in: NaN sorts
  above every number), as `variable_value_number_ck` refuses them. The clients judge a path as the CHECKs do; the NAS
  importer's `layouts._common.unstorable_reason` (`path_not_storable`).
- **Every function pins `search_path`** (`SET search_path = pg_catalog,
  pg_temp`), trigger or not, and refers to `lab` objects by qualified name.
  This is a security boundary: a subject rename cascades into the
  append-only tables as their owner, and a privileged role (a restore's
  superuser, the owner) calls `fn_check_integrity` and the others; an
  unpinned function would resolve names with the caller's search path, where
  a member could have planted a better-matching overload of a built-in.
  `grants.sql` also takes CREATE on schema `public` from PUBLIC (a
  cluster upgraded from 14 grants it). Any new function must pin it (`tests/roles_test.sql`
  asserts both). **A `SECURITY DEFINER` function is REVOKEd from PUBLIC**
  in `schema.sql` (`roles_test.sql` asserts it for every one in schema
  `lab`), a trigger function too: PostgreSQL checks EXECUTE on a trigger
  function only when a trigger is created, so a member could otherwise
  attach it to a table of their own and run it with the owner's privileges
  (`fn_log_row_change` would append forged `row_history`). Such a trigger
  function also refuses a table it was not written for (`fn_log_row_change`:
  outside schema `lab`; `fn_project_badge_on_insert`: other than
  `lab.project`). Checks that are triggers rather than
  constraints (tag policy, one active row per file, acyclic provenance) take
  a transaction-level advisory lock so they hold under concurrent writers.
  **Lock, then read, is sound only in READ COMMITTED**: every function that
  takes such a lock calls `lab.fn_require_read_committed()` first, which
  refuses the write (SQLSTATE `0A000`) in a REPEATABLE READ or SERIALIZABLE
  transaction, where the read after the lock would not see what the lock's
  previous holder committed. A new function that takes
  `pg_advisory_xact_lock` calls it too (`schema_test.sql` asserts it for
  every function in `lab`; `check_schema_concurrency.py` shows the refusal).
- **Renaming a subject** is `lab.fn_rename_subject` only. `grants.sql` gives
  `lab_rw` column-level `UPDATE` on `lab.subject` without `subject_id`, and
  `trg_subject_id_guard` refuses the change for any role that may not execute
  that function. The function is `SECURITY DEFINER` (pinned `search_path`),
  so `EXECUTE` on it is the whole permission to rename: a delegate is granted
  that alone, never `UPDATE` on `subject_id` or `INSERT` on
  `maintenance_log`, whose `performed_by` is `session_user`.
- **Tags** (`namespace:value`, e.g. `stage:raw`; a colon-less *bare* tag is
  stored as `tag:<x>` in the reserved `tag` namespace) follow the same pattern:
  `tag_assignment` is an append-only log of `add`/`remove` rows, and current
  tags are the `tag_current` view (latest row per entity and tag, kept if an
  `add`) — never a mutable "tags" column. The vocabulary (`tag_namespace`
  with its mutability / cardinality / open_vocabulary / applies_to policy, and
  `tag`) is mutable and in `row_history`; a namespace's policy is frozen once
  it is in use. **`lab.fn_tag` is the write path** (it canonicalises,
  auto-registers in open namespaces, and replaces the value of a mutable
  single-valued namespace); `fn_tag_match` is the one definition of filter
  semantics (for one entity; `fn_find_by_tags` gives the same answer for all
  of a kind at once and is what a query over many rows uses, never
  `fn_tag_match` per row; a change to one is a change to both), and
  `fn_tag_filter_problems` the check every client runs first so a mistyped token is an error rather than a silently wrong result.
  "Latest" in `tag_current` is insertion order (`assignment_id`), never
  `applied_at`; the policy trigger draws the id after it holds its lock,
  never the client's (also in `variable_value`, `artifact_disposition`,
  `scan_run`, `scan_file`: every log read "latest by id"). **No derived `entity_id` column on `tag_assignment`:** the
  subject-rename hatch in `fn_forbid_mutation` passes only if every column
  except `subject_id` is unchanged under the cascade, so a stored copy of the
  id would make `fn_rename_subject` fail for tagged subjects — `entity_id` is
  computed in the views and functions. A correction does not inherit tags by
  itself: `lab.fn_supersede_event` / `fn_supersede_artifact` copy them forward
  (raw SQL must, too), and `fn_check_integrity` warns
  `tag_not_carried_forward` otherwise.
- **Variables** (user-defined named values, e.g. `probe depth` = 1200 um on
  a session) use the same pattern as tags: mutable definitions (`variable`,
  in `row_history`; name never changes, `value_type` and `units` frozen once
  it has a value or a form version binds a field to it, under a lock per
  variable the value writers share) and an append-only value log (`variable_value`, `set` /
  `unset` rows); `variable_current` is the latest value per entity and
  variable, `entity_variables` all of an entity's values as one jsonb object.
  **`lab.fn_set_variable` is the write path** (defines on first use; setting
  again is an update); `fn_unset_variable` clears; `fn_variable_number` /
  `fn_variable_text` read one value inside a query. No stored `entity_id`,
  for the tag reason above. A correction's variables are carried forward **by
  trigger** (`trg_event_carry_variables` / `trg_artifact_carry_variables`),
  not by the client — a client must not also copy them. A value belongs to
  the version in force: `trg_variable_value_policy` refuses a set or unset on
  an event or artifact a correction has replaced (nothing would read it),
  under the correction's own lock (`lab.supersedes:<kind>:<id>`, shared), so
  a value is either written before the correction copies it or refused
  after. The same trigger holds the text of a form entry (an `observation`
  event's text values, its note included) to `lab.fn_formula_problem`
  whichever way it is written.
- **Forms** (`database-design.md` §3.9, `forms.md`). A template is `form`
  (mutable, in `row_history`; name never changes) with append-only versions
  in `form_version` (`trg_form_version_policy` numbers them and refuses a
  definition `fn_form_definition_problems` faults, so a raw INSERT is held to
  the same rules). `subject_form` is a template put to use for one subject in
  one project (mutable `form_version` / `notes` / `retired_at`; subject,
  project and template fixed by `trg_subject_form_guard`, a rename cascade
  excepted). An entry is an `observation` event (`observation_event`: subject
  form, template, version, free `session_label`) whose field values are
  **variables on the event** and whose note is the reserved variable
  `entry note` (changed later by `fn_set_entry_note`, no correction; its
  definition is frozen for everyone, the owner included: `trg_variable_guard`
  refuses a change of its `value_type`, `units`, `applies_to` or
  `retired_at`, while label and description stay editable).
  **`lab.fn_record_observation` is the write path**: idempotent by
  client-minted id plus `attributes.client_digest` (same id and digest is
  `existing`, checked before validation; otherwise SQLSTATE `CLB01`), value
  problems are `CLB02` with JSON in DETAIL, correcting a corrected entry
  `CLB03`, a withdrawn one `CLB10` (so do its note and tags: an entry
  withdrawn never comes back through a form, unlike a retracted event at
  large); a correction keeps the subject form and version, sets changed
  values, unsets cleared ones and carries tags. Values are the text typed: a
  JSON number is refused, and a number only in the form `numeric::text` gives
  back (`fn_form_number_ok`; `1.50` stays `1.50`, `1e3` is refused, never
  rewritten). A date or date and time value is held to
  `fn_date_in_range` / `fn_time_in_range` (`rangeProblem` in `forms.js`
  repeats it exactly). Text a spreadsheet would run as a formula is refused in a
  value, an option, the note and the session label: `lab.fn_formula_problem`
  is the one rule (a start of `=`, `@`, tab, CR, or `+`/`-` not followed to
  the end by a plain number by `fn_form_number_ok`), never a rewrite. A
  subject id, a project name and a person's name (the CSV's "Entered by")
  are held to the same rule
  (`trg_subject_formula_guard` / `trg_project_formula_guard` /
  `trg_person_formula_guard`,
  `lab.fn_name_formula_guard`), a rename by `fn_rename_subject` too: they
  reach the forms CSV's cells, so `=x`, `@x` and `+3` are refused with the
  function's reason, `-12` is not. A
  correction locks the entry it corrects, the lock `fn_set_entry_note` /
  `fn_set_entry_tags` take before deciding the entry is current, then the
  one a retraction takes, before it looks whether the entry was withdrawn.
  `observation_active` and `fn_subject_project_columns` are the
  reads (never `entity_variables`, which turns numbers into JSON numbers).
  **Tags of an entry** are ordinary tags on its event, written through
  `lab.fn_tag`, never a column: a template version's `definition.tags`
  (canonical; checked by `fn_form_definition_problems` with
  `lab.fn_tag_problem`; registered by `fn_publish_form`) go on every new
  entry made on it (one retired since is left off), and `p_tags` are the
  tags chosen for the one entry. `lab.fn_entry_tag_problems` is the one
  definition of what may be chosen, narrower than `fn_tag` in two ways that
  must stay: **an entry takes existing tags only** (nothing is registered on
  the way, also not in an open namespace), and a second tag in a
  single-valued namespace is refused, never a replacement (a chosen tag
  must not displace the form's own). `lab.fn_set_entry_tags` changes the
  chosen tags of a stored entry (the form's own are never removed, an
  immutable namespace's cannot be); a correction carries its entry's tags
  and, with `p_tags`, is then set to them. The digest covers `p_tags` only
  when the caller gives a list, so a call without one has the digest it
  always had. `observation_active.tags` is the read.
  **A form changed while it is in use.** Rules a change must keep: versions are
  append-only, no publication moves a subject form, and an entry keeps its
  version. `lab.fn_form_changes` is the one comparison of two versions (the
  builder, the version list, a move and the page's explanations read it; its
  `asks` rows are confirmed before publishing). `fn_publish_form` with
  `p_expect_version` refuses a definition made from an older version (`CLB12`,
  beginning `form <name> has version `), never merges. `fn_record_observation`
  puts a new entry on another version than its subject form's only when
  `p_form_version` says so and `row_history` proves that the subject form used
  it; `p_added_values` lets a correction fill in fields later versions added
  (`fn_form_later_fields`; not named is kept, null clears), and both are in the
  digest only when given. A variable that a subject form in use has a field for
  is not retired (`trg_variable_guard`), and no subject form comes onto a version
  with a retired one (`trg_subject_form_version_policy`), both under the lock per
  variable; `form_variable_retired` reports the state.
- **Directory searches** (`database-design.md` §3.10, `nas-import.md`).
  `scan_directory` is the administrator's list of NAS directories to search
  (mutable, in `row_history`, as is `scan_layout`); `scan_run`,
  `scan_run_result` and `scan_file` are append-only logs, never a mutable
  "status" column; their ids and a run's `started_at` / `finished_at` are
  the database's (`trg_scan_run_policy`, `trg_scan_run_result_policy`,
  `trg_scan_file_policy`; only a role with the owner's privileges keeps the
  times it gives). `scan_file` is the scan memory: a row is appended only
  when what is seen of a file differs from its latest row for that path
  (`status` `pending` / `registered` / `known` / `held` / `cleared`; a
  `pending` row also carries a `reason`: the pairing state of an ePsych
  session, or, with reason code `changed_during_scan`, what a read found);
  `scan_file_latest` is each path's state and `scan_held` the held ones.
  Like tags it stores no derived id (no subject column: a rename would have
  to follow it); its composite FK `(artifact_id, storage_root_id,
  relative_path)` to the `UNIQUE` on `lab.artifact` keeps a memory row from
  naming another path's artifact. A prefix search over `artifact` or
  `scan_file` paths is `starts_with` with its index range beside it, on the
  stored column (`path ~>=~ p AND path ~<~ p || chr(127)`, exact because
  paths are printable ASCII; under a directory, `d/` to before `d0`, which
  the importer's `database._under` writes; the comment at `ix_artifact_path`
  in `schema.sql`). `trg_scan_directory_policy` (advisory lock
  per storage root) allows no two directories that are not `off` on one root
  to be equal or nested -- compared with `lower()` and `starts_with`, never
  `LIKE` -- freezes root, path, layout and time zone once the directory has a
  run (`trg_scan_run_policy` takes the lock it needs, shared), keeps
  `mode_changed_at` the database's and requires a `pg_timezone_names` zone;
  `scan_directory_overlap` is its integrity check. **`lab.fn_scan_status(p_now)`
  is the one definition of the schedule** (due, `due_at`, overdue, running,
  all in minutes, never the session's `TimeZone`); `scan_directory_status`,
  `fn_scan_due` and `fn_scan_window_open` are views of it, and no client
  does interval arithmetic. `grants.sql` revokes INSERT on all five tables
  and the views from `lab_rw` and grants no UPDATE: a member who could write
  `scan_run` could postpone a search, one who could write `scan_file` could
  hide a file. The tool's login is granted INSERT on the three logs by name
  (`lab_scanner`), a member who may manage the list INSERT / UPDATE on
  `scan_directory`; `lab_rw` may write none of the five. Invariants a change
  to the importer must keep:
  - **An unattended run only adds.** It never supersedes, retracts or
    records a disposition, never creates a subject, never writes to the NAS
    and never follows a link. Whatever would need one of those is held with a
    reason code (`would_correct`, `content_changed`, `late_recording`,
    `path_case_conflict`, `registered_but_withdrawn`, `copy_partial`, ...) and
    left to `scan` / `apply` (which resolve only some of them and hold the
    rest as well). Anything uncertain is held and reported, never guessed.
    A listed path the database cannot store (`unstorable_reason`: outside
    printable ASCII, `< > : " | ? *`, not UTF-8, ...) or a modification time
    it cannot hold (`unstorable_mtime`: beyond `bigint` nanoseconds) gets **no
    memory row**, since none could hold it: its group is held
    `path_not_storable` / `mtime_not_storable`, and the
    file is told in the report (`not_storable`) and in the run's
    `details.not_storable`, by `ids.shown` (bytes that are not UTF-8 as
    `\xNN`), never stored under another spelling. Every sentence that may
    quote a file (`ContentProblem`, `HeldItem`, `ReportedItem`, `Hold`,
    `Note`, `MemoryWrite`, a run's message and details) goes through
    `names.shown` when it is made (NUL, control characters, surrogates
    visibly); a value that is stored as data never does: one that cannot be
    stored as read holds its file.
  - **The stability rule** (`engine.stability`). A group is registered by a
    run only when every file listed in it has a latest memory row written by
    an earlier run that equals what this run would write (so this run appends
    no row for the group), no file of it is gone without a `cleared` row,
    and `min_age_min` has passed, by the database's clock, since the start of
    the latest run that wrote one of those rows. The first sighting never
    registers (also with `min_age_min = 0`); a file added, changed or gone
    restarts the wait for the whole group. Modification times never decide.
    What a row "equals" (`engine.differs`) includes the reason of a `pending`
    row: for an ePsych session judged with a recordings directory it is the
    pairing state (`engine.pairing_token`), so one listing without the
    recording folder does not release the session. A file found changed while
    it is read gets a `pending` row with reason code `changed_during_scan`,
    which no listing writes: it never equals the next listing's row, so the
    wait restarts at the next listing that shows the state, never at the read.
    Every file of the group is looked at once more after its last read
    (`engine.look_again`), before its transaction.
  - **Only what the acquisition system writes is raw.** A recording's group
    holds the files its layout knows the system to write, by name and place
    (`acquisition_file` of `layouts/intan.py` and `layouts/openephys.py`);
    anything else in the folder, at any depth, is a loose item held
    `not_acquisition_output`: never in the group, its signature or a plan's
    basis, never blocking it, and left alone (no row) once another client
    registered it (`engine.registered_apart`).
  - **An incomplete listing fails the run** (`failed`), of the directory or
    of the directory it is paired with (which is listed and judged whatever
    its mode): nothing is registered and nothing is concluded from what is
    absent.
  - **The copy rule.** A group with no event of its own is added to the one
    active event of another client that holds every one of its raw files (by
    SHA-256); a clash with a session of another client does not hold it
    before the files are read. An ePsych session paired with a recording is
    added only to an event in the recording's session (else
    `copy_session_mismatch`, by `run` and `scan`), never apart from it.
    Some but not all of its data files in other events is `copy_partial` (in
    an event this tool wrote: `duplicate_content`):
    `run` never adds part of a recording to another event, and `scan` plans
    `attach_copy` with the rest only when every matching file is in one event
    of the same type and subject. A file another client registered with md5 is
    compared by md5, one registered with blake3 is held `checksum_unsupported`;
    a group of more than `engine.MAX_GROUP_FILES` files is held
    `group_too_large` before it is read.
  - **`apply` re-checks before it writes.** It takes the directory's lock,
    compares the plan's storage-root name with the database's, lists the
    directory and its partner again and interprets them again with the
    overrides the plan carries (headers only), and refuses every group of a
    directory it cannot list completely. A group is refused, nothing written,
    unless its `reviewed.group_basis` equals the plan's (files with sizes and
    mtimes, subject, session, time, detail, pairing), the plan's listing is at
    least the directory's current `min_age_min` old, and the database is as
    the scan found it (`expect`); a paired ePsych session (`register`,
    `attach_copy`, `correct`, `move_session`) also needs its recording's
    event still active and in the session the plan names, checked inside the
    group's transaction (`reviewed.paired_recording`). It reads files to their
    end again only with `--reread`; otherwise every SHA-256 comes from the
    plan. The plan's digest line is a plain SHA-256 (accident, not
    tampering), its database identity cannot tell a physical clone, and
    `reviewed.FORMAT` changes with the plan's shape.
  - **One transaction per group** (session, event, artifacts, `ok`
    verifications, memory rows). Ids are `uuid5` of fixed text under a
    namespace that never changes, the event keeps its digest in
    `attributes.client_digest`; the advisory lock per directory only saves
    work.
  - **Reason codes are an interface** (all of them in `model.REASON_CODES`,
    the interpretation's and the "database side" ones; the engine keeps no
    list of its own; stored in `scan_file.reason_code`): add, never rename.
    `not_a_subject_folder` is retired and stays listed. The result counters
    are defined once, in `database.RESULT_COUNTERS`.
  - What interprets a tree is database-free (`walk`, `names`, `content`,
    `mat5`, `rhd`, `openephys`, `layouts/`, `subjects`, `pairing`, `interpret`, `ids`,
    `model`): it reads the tree (and the overrides file), writes nothing and
    keeps no state between calls. `cache.py` is the header cache, a JSON
    file. Every statement the tool sends is in `database.py`;
    the stability rule, the holds against the database and the registration
    are in `engine.py`; `reviewed.py` is `scan`, `apply` and the plan file
    (and writes their reports); `report.py` writes `run`'s CSV and text
    reports. A layout is one module of `layouts/` plus a `scan_layout` row,
    inserted by the owner (seeded: `epsych` and `intan` -- traditional and
    both split formats; `openephys` is a module without its row, enabled by
    the owner once a real folder was checked with `scan`; TDT has none until
    its folders are profiled), and its data files a line in `engine.is_data_file` (the copy
    rule). The header cache is an optimisation only: nothing
    may depend on it for correctness.
  - **A reader's unforeseen failure holds the file, never the run.** A
    number read from a file is bounded by its exponent and digit count
    before any arithmetic (`openephys.rate_problem`: 1e-6 to 1e12 Hz, at
    most 32 digits; `mat5.MAX_NUMEL` = 2^48-1 elements, `MAX_TRIALS` =
    2^31-1). Anything else a reader raises (`cache._UNFORESEEN`; never
    `OSError`, which stays the transient `unreadable_file`) holds that file
    with the reader's bad-file code (`cache._BAD_FILE`) and is never written
    to the header cache.
  - **A pair has one time zone.** A directory and the one it is judged with
    must have the same `time_zone` text (two names of one zone are a
    mismatch too). Otherwise the run of each fails (`pairing.zone_mismatch`,
    checked in `interpret` before anything is read), nothing is paired or
    guessed, and `check` reports it.
  - **A group that wrote only held rows is held.** With an event to add to,
    a group whose files to write are all held is counted in `groups_held`
    and reported held; one with some files new or known registers those and
    holds the rest beside them (counted once, in `groups_registered`).
- **The breeding colony and IACUC protocols** (`database-design.md` §3.11).
  `breeder_pair`, `litter`, `protocol` and `protocol_species_limit` are
  mutable records in `row_history`; `birth_event.litter_id` refers to
  `litter`. Which protocol a subject is on is the append-only
  `protocol_assignment` (never a subject column or variable); its current
  row is the latest by id that is not withdrawn
  (`protocol_assignment_current`). **`lab.fn_add_litter_pups` registers a
  litter's pups** (a subject and a birth event each, all or none; date, dam
  and sire from the litter and its pair, never changing `n_pups`; at noon
  America/New_York with `occurred_precision` `day`). **`lab.fn_assign_protocol` and
  `fn_withdraw_protocol_assignment` are the write path** of the log; the policy
  triggers (lock per subject, ids and times the database's) refuse the
  protocol the subject is on now and a date earlier than the current one's.
  `assigned_on` NULL means "not recorded"; never make one up. A withdrawal
  is a row of `protocol_assignment_withdrawal` (the shape of `retraction`),
  never an update. Expired is `lab.fn_protocol_expired` (in force through
  `expires_on`, by the date in America/New_York, never `current_date`).
  `protocol_usage` counts per protocol and species.
- **Where the colony is entered: `lab.colony_entry`** (`database-design.md`
  §3.11): one row, `entered_in` `database` (a fresh install) or `master_log` (the
  transition), changed by the owner only, by a plain UPDATE in a transaction of
  its own. **`lab.fn_require_colony_entry` is the one refusal** (SQLSTATE `CLB11`,
  beginning `colony records are entered in the master log until cut-over: `, on
  which clients may rely): while it is `master_log` only a login in `lab_log_sync`
  (`session_user`) and a role with the owner's privileges (`current_user`) write
  what `lab.fn_colony_entry_guard` holds, on the tables' `trg_*_colony_entry`
  triggers. What is held is what `tools/master_log/` writes, `person`, `probe`,
  `virus`, `rig` and `project` rows excepted, and nothing else: a column, table or variable the
  sync starts to write is added to the guard (`check_master_log_sync.py` compares
  the lists), and a member's other work is never held. The role is looked up in
  `pg_roles`, never named, since `schema.sql` is applied without it. Writers take
  the switch's lock shared, a change exclusive. The triggers' names sort first,
  so a plain statement takes it before any other advisory lock; a function that
  holds one already asks for it after, which is safe because a change takes
  nothing after it.
- **The master log sync** (`tools/master_log/`, `design_docs/master-log-sync.md`).
  Rules a change must keep:
  - `sync` writes only while `lab.colony_entry` says `master_log`: it takes the
    switch's lock, shared, for the whole run (`Database.hold_switch`) and reads it
    before anything else; otherwise nothing is written, exit 1. `check`, `verify`
    and `--dry-run` work in both states and say which.
  - Google is only read: scope `spreadsheets.readonly`, the token POST and GETs
    of the one spreadsheet, all tabs in one `spreadsheets.get`; the answer is
    saved before it is judged. The key, the account and the spreadsheet's id are
    in no log, report, snapshot, status file, test or document; the account's
    address is added to a message on a terminal only. A failure is told apart by
    what is answered (`google.py`), never by a guessed cause.
  - An answer byte for byte the newest snapshot's is not saved again; the run is
    made from that file and judged as read now. `snapshot.prune` removes only
    what was not read for `--keep-snapshots` days (90), never the newest, the
    run's own or one a recent report names, and never changes the exit status.
  - `lab.virus` and `lab.rig` take the tabs' names as written: added, never
    renamed or retired; a clash in the case of `A`-`Z` is held.
  - Nothing of the real log is in the repository; the test's log is synthetic.
  - Values as written: no trimming, folding or padding; a conversion is exact
    (`log.py`) or the record waits, a date's too: an unreadable cell holds its
    own record and what needs it, and is neither a removal nor a change of
    identity. Only the structural preconditions (typed ids, no id twice, exact
    headers) and too many identity changes stop the run before any write.
  - What the database is known to refuse by a read is reported and not sent
    (`State.refusals`: its own CHECK expression evaluated in a SELECT, never the
    rule written again in Python; a protocol that is not registered).
  - It changes only what its own login wrote: `Engine.decide` is the one place,
    from the stamped logins and `row_history.changed_by` (`created_by`, a person
    a client may name, decides nothing). Everything else is reported. It never
    deletes, retracts, withdraws, unsets or renames, and never replaces a value
    written after its snapshot was read.
  - Every statement is in `database.py`, one transaction per record; a write that
    replaces a value takes the schema's own lock for it and looks again. Event
    ids are `uuid5` under `engine.NAMESPACE`, which never changes.
  - `verify` does not use the sync's conversions or comparisons.
- **Project badges** (`database-design.md` §3.2). `project_badge` holds
  each project's picture as SVG text, one row per project (mutable, in
  `row_history`). The database draws it: `trg_project_badge` (AFTER INSERT on
  `lab.project`) calls `lab.fn_assign_project_badge`, which under one
  advisory lock takes the design of the first attempt
  (`lab.fn_project_badge_attempt`: SHA-256 of the project id as text, then
  `#n`, nine bytes each modulo its radix) that no other project has
  (`design_no`, 0-276479, `UNIQUE`: 120 colour orders of the five-colour
  palette x 4 backdrops x 8 turns x 6 emblems x 4 turns x 3 centres), and
  stores
  `lab.fn_project_badge_svg`'s text. Rules a change must keep: clients only read the text
  (byte for byte) and never draw a badge; only the owner changes one (`fn_assign_project_badge`
  and the SECURITY DEFINER trigger function are REVOKEd from PUBLIC, `lab_rw`
  has no INSERT or UPDATE on the table); a badge is not an identifier (the
  name is); the drawing rules of a `generator_version`
  never change (`schema_test.sql` pins a digest of all version-1 designs,
  the text of the lab's generator byte for byte); a change is a
  new version, and stored badges stay as drawn; a page shows the SVG as an
  image (`<img src="data:image/svg+xml,...">`), never as markup inserted into
  the page. The dashboards and the forms page show them (above, and
  `web/forms/`), and the MATLAB app (CarasLabDB-app).
- **A locked project** (`database-design.md` §3.2). `project_lock` is an
  append-only log of `lock` / `unlock` rows, `project_locked` the projects whose
  latest row is a `lock`; written by `lab.fn_lock_project` / `fn_unlock_project`,
  by any member (`trg_project_lock_policy` draws ids and times). **`lab.fn_project_lock_guard`
  is the one refusal** (SQLSTATE `CLB13`, beginning `the project is locked, nothing
  in it can be changed: `, on which clients may rely), the owner held too, on a
  `trg_<table>_project_lock` trigger of every table that holds something of a
  project; `lab.fn_entity_projects` is the one definition of which projects an
  entity belongs to (a form entry: its subject's and its subject form's). Rules a
  change must keep: a new table with rows of a subject, session, event, file or
  project gets the trigger (`schema_test.sql` fails for one that has neither it nor
  a line in its list of those not held); checks of files, the scan logs, an input of
  another project's event, an UPDATE that changes nothing and a record sent again
  (`existing`) are never held; writers take the project's lock shared, a lock or
  unlock and a subject's change of project exclusive. The NAS search holds a locked
  project's group unread (`project_locked`).
- `lab.fn_check_integrity()` has 20 checks (see `database-design.md` §4.2);
  a new invariant that a constraint cannot enforce gets a check there.

Any schema change must preserve this pattern: never add a mutable column
where append + supersede would do, and never let a new detail table skip the
`(event_id, event_type)` composite-FK trick. A schema change also needs:
`grants.sql` updated if the new table needs anything beyond read/insert;
assertions in `tests/schema_test.sql`; and, for anything a role may or may not
do, in `tests/roles_test.sql`.

Until launch, the change is made in `schema.sql` only and the version stays 1.
From launch on, it also needs: a new numbered script in
`design_docs/migrations/` (from `002`) that inserts its `lab.schema_version`
row; the seeded version in `schema.sql` bumped (a fresh install and an
upgraded database must give identical `pg_dump --schema-only` output — so a
column added to an existing table goes last in its `CREATE TABLE`, where
`ALTER TABLE ADD COLUMN` puts it, and a `SELECT *` view over that table is
re-created in the migration); the MCP server's `db.SCHEMA_VERSION` and the
forms server's `SCHEMA_VERSION` bumped, and the clients' schema-version
constants bumped in a pull request of their own in CarasLabDB-client; and `tests/check_migrations.py` passing (CI runs it:
the schema as launched, frozen in `design_docs/migrations/launch/` with
`--freeze-launch`, plus every migration must give what a fresh install gives;
`design_docs/migrations/README.md`). Function and view bodies in a migration
must be byte-identical to `schema.sql`.

## What the clients rely on

CarasLabDB-client (MATLAB, Python, R) and the MATLAB app read and write only
through these, found in their source; renaming or changing one is a change
the clients must follow (a pull request there). Write paths (functions):
`lab.fn_record_event`, `fn_supersede_event`, `fn_supersede_artifact`,
`fn_record_artifact_move`, `fn_record_artifact_copy`, `fn_record_verification`, `fn_tag`, `fn_set_variable`, `fn_unset_variable`,
`fn_define_variable`, `fn_carry_variables` (a file's variables onto its row at
a new place, on a copy or a move), `fn_retract`, `fn_add_litter_pups`,
`fn_assign_protocol`,
`fn_withdraw_protocol_assignment`, `fn_record_observation` (forms entries),
`fn_lock_project`, `fn_unlock_project`, `fn_assign_project_badge` (owner only), `fn_rename_subject` (delegated
administrators only). Pure helpers they call: `fn_normalized_path`,
`fn_canonical_tag`, `fn_canonical_variable`, `fn_tag_match`,
`fn_tag_filter_problems`, `fn_find_by_tags`, `fn_artifact_lineage`,
`fn_event_current`, `fn_current_person`,
`fn_check_integrity`, `fn_scan_status`, `fn_protocol_expired`,
`fn_next_pup_ids(p_count integer) RETURNS TABLE (ordinal integer, subject_id
text)` (the next pups' ids; it reserves nothing). Views:
`event_active`, `event_version`, `artifact_active`, `artifact_version`,
`artifact_present`, `artifact_disposition_latest`,
`artifact_verification_latest`, `artifact_verification_history`,
`tag_current`, `variable_current`,
`subject_current`, `provenance_edge`, `project_locked`, `protocol_assignment_current`,
`protocol_assignment_history`, `protocol_usage`, `scan_directory_status`,
`scan_file_latest`. Tables read or inserted directly: `event` and the nine
detail tables, `artifact`, `event_input`, `artifact_verification`,
`artifact_verification_repeat`,
`artifact_disposition`, `session`, `subject`, `project`, `project_member`,
`project_artifact`, `project_badge`, `person`, `storage_root`, the reference
tables (`species`, `probe`, `pipeline`, `event_type`, `artifact_role`,
`acquisition_system`, `scan_layout`), `tag`, `tag_namespace`, `variable`,
`variable_value`, `tag_assignment`, `retraction`, `artifact_copy`, `litter`, `breeder_pair`,
`protocol`, `protocol_species_limit`, `protocol_assignment`,
`protocol_assignment_withdrawal`, `scan_directory`, `scan_run`,
`scan_run_result`, `scan_file`, `schema_version` (checked at connect time),
and `row_history`. The mutable tables' column privileges are in `grants.sql`.
No client reads `colony_entry` yet; any may (`entered_in`), and each passes on
the refusals `CLB11` and `CLB13` (a locked project) with the database's message.

## Running things

CI (`.github/workflows/tests.yml`) runs on PostgreSQL 17 and 18: **17 is the
minimum, and only 17 and newer are tested**, here and by hand, and a new major version is added to the
matrix (the lint, code version, NAS parsing and live dashboard page checks once, without a
database, in the `static` job). It applies the schema, runs `tests/schema_test.sql` and, on a database of its
own, `tests/check_schema_concurrency.py` (two writers at once: the policy
triggers' locks), applies `grants.sql` twice
and runs `tests/roles_test.sql` (as members of `lab_rw` / `lab_ro`), runs the
migration check and its self-test (`tests/check_migrations.py`; the checkout
has the full history) and the drift check end to end
(`tests/check_schema_drift.py`), runs the
artifact verifier end to end
(`tests/check_verify_artifacts.py`) and the integrity report
(`tests/check_integrity_tool.py`), backs up `lab_test`, checks the set,
checks that a dump cut short fails `--check` and restores it with
`--no-roles` (`tests/check_backup_restore.py`, through the service
container's own programs with `--pg-exec`, and with the runner's where they
are the server's version), runs the point-in-time recovery drill once, with
the runner's own PostgreSQL programs (`tests/check_pitr.py`), runs the NAS
importer's `run`, `check`,
`scan` and `apply` end to end against its own database
(`tests/check_import_nas_files.py`, as the superuser: it creates throw-away
roles and backdates its own run rows), runs the master log sync end to end
against its own database and a stand-in for Google
(`tests/check_master_log_sync.py`, as the superuser), runs `lab_data.sql` and checks the JSON
shape,
runs the forms server end to end against its own database
(`tests/check_forms_server.py`, as the superuser: it creates throw-away
logins), runs the MCP server's pytest suite (a skipped test fails the
step). The `forms-page` job drives the forms page in
a headless browser (`tests/check_forms_page.py`, Playwright's Chromium)
against a PostgreSQL 17 service, and the dashboards' help links
(`tests/check_dashboard_page.py`). The `windows` job runs the NAS importer,
master log sync, verifier, integrity report, backup and restore, drift, forms server and forms page checks and the
point-in-time recovery drill on Windows with the runner image's PostgreSQL (not
the schema and role assertions). The clients' and the app's CI are
in their own repositories. There is no package.json. Practical ways to exercise the
code:

- **Database schema**: `createdb lab && psql -d lab -f design_docs/schema.sql`,
  then `psql -X -v ON_ERROR_STOP=1 -d lab -f tests/schema_test.sql` (rolls
  itself back). After `psql -d lab -f design_docs/grants.sql`, run
  `tests/roles_test.sql` the same way, as a superuser (it creates and rolls
  back throw-away logins).
- **Artifact verifier**: `python tools/verify_artifacts.py --root
  <storage_root name>=<mount path>` (connection from the `PG*` environment;
  needs psycopg). It only reads files and appends verification rows. Exit
  0 all ok; 1 a file missing or mismatched; 3 none, but a file could not be
  checked; 2 usage, connection or a database error during the run.
- **Integrity report**: `python tools/check_integrity.py [--log-file F]
  [--status-dir D]` (connection from the `PG*` environment; needs psycopg).
  End to end: `createdb lab_integrity`, apply `schema.sql` and `grants.sql`,
  then `PGDATABASE=lab_integrity PGHOST=localhost python
  tests/check_integrity_tool.py` as a superuser (a new database each time:
  it commits integrity errors).
- **Status check**: `python tests/check_task_status.py` (no database, no
  network; prints `check_task_status: OK`).
- **Backup / restore**: as a PostgreSQL superuser, `python
  tools/backup_lab.py -d lab <dir>` (`--check 26` to test freshness, with
  `--second-copy` for the copy,
  `--copy-to <dir>` for a second copy, `--also-copy PATH` for server files,
  `--pull-from <dir>` on another computer), then `python tools/restore_lab.py
  <dir>/lab_<stamp>.dump lab_restored` (never overwrites; exit 0 when the row
  counts and content digests match the manifest), or `python
  tools/restore_lab.py --drill <dir> -d lab --no-roles` (restores the newest
  set into a database of its own, compares, drops it). End to end: `PGDATABASE=<scratch db with
  schema.sql and grants.sql> python tests/check_backup_restore.py
  [--pg-exec CMD]` as a superuser (needs psycopg; commits two `lab.project`
  rows; prints `check_backup_restore: OK`). A change to what a backup task
  reports is a change to its detail file's facts, which the dashboard's
  Backups page reads by name (`web/lab-dashboard.html`, `renderBackupsPage`):
  add a fact, never rename one.
- **Point-in-time recovery**: `python tests/check_pitr.py [--pg-bin DIR]`
  as an account that is not root, with the PostgreSQL server programs
  installed (`initdb`, `pg_ctl`, `pg_basebackup`, `pg_verifybackup`, ...);
  it builds its own clusters on free ports and uses no `PG*` variable
  (prints `check_pitr: OK`; on Windows as any account, an administrator too).
  In `pitr_lab.py` no folder is made with mode 0700 or `tempfile.mkdtemp`
  (on Windows, from Python 3.12.4, that drops the parent's grants), and
  `prepare-restore` grants its account the new data directory by name
  (`pg_ctl` runs the server without the Administrators group). The tool: `python tools/pitr_lab.py
  init-archive | archive-wal | restore-wal | base-backup | check |
  prepare-restore` (its docstring; deployment-windows.md §4.5, §5.1).
- **Migrations and drift**: as a superuser, `python tests/check_migrations.py`
  (prints `check_migrations: OK (...)`; before launch it reads files only,
  and from `FREEZE_DUE`, 2027-02-01, it fails until the launched schema is
  frozen),
  `python tests/check_migrations.py --self-test` and `python
  tests/check_schema_drift.py [--pg-exec CMD]` (they create and drop their
  own databases; the last also throw-away roles). The tool: `python
  tools/check_schema_drift.py -d lab [--expected-grants F] [--report-dir D]
  [--status-dir D]` as `postgres`, or the schema owner given `CREATEDB`.
- **NAS importer**: `python tests/check_nas_import_parsing.py` (standard
  library only; prints `check_nas_import_parsing: OK`). End to end:
  `createdb lab_nas && psql -X -q -v ON_ERROR_STOP=1 -d lab_nas -f
  design_docs/schema.sql -f design_docs/grants.sql`, then
  `PGDATABASE=lab_nas python tests/check_import_nas_files.py [name ...]` as a
  superuser (needs psycopg; it commits rows, so a database of its own;
  prints `check_import_nas_files: OK`). The tool itself: `python
  tools/import_nas_files.py run --root <storage_root name>=<mount path>
  [--now] [--dry-run] [--directory ID] [--report-dir DIR] [--cache-file F]
  [--overrides F] [--log-file F]` as `lab_scanner` or the owner (connection
  from the `PG*` environment), and `check [--root ...] [--log-file F]`; both
  take `--status-dir D`.
  `--dry-run` writes nothing; `--now` is a run by hand that never moves the
  schedule. A new directory starts in `report` mode, which registers nothing.
  The reviewed path: `scan --root N=P --directory ID --out DIR [--overrides F]
  [--cache-file F]` writes nothing to the NAS, the database or the cache and
  leaves a plan (`plan_<stamp>.jsonl`, format `caraslabdb-nas-plan/2`, with a
  digest line `apply` checks, plus a CSV and a text report); `apply PLANFILE
  --root N=P [--only GROUP_KEY] [--dry-run] [--reread] [--cache-file F]
  [--report-dir DIR] [--log-file F]` as `lab_scanner` or the owner writes
  exactly that plan, one transaction per group, and refuses a group that is no
  longer as the scan found it: its files, listing age, pairing, subject or
  detail, or the database rows (`tools/nas_import/reviewed.py`). The files
  are read to their end again only with `--reread`.
- **Master log sync**: `createdb lab_mlog`, apply `schema.sql` and
  `grants.sql`, then `PGDATABASE=lab_mlog python
  tests/check_master_log_sync.py` as a superuser (needs psycopg and
  `cryptography`; a new database each time: it commits rows and creates
  throw-away logins; prints `check_master_log_sync: OK (...)`). The tool:
  `python tools/sync_master_log.py check|sync|verify` with `--credentials KEY
  --spreadsheet-id ID --snapshot-dir D` or `--from-snapshot FILE`, and
  `--report-dir R`; `sync` as a login in `lab_log_sync` with a person row, once
  the owner has set `lab.colony_entry` to `master_log`.
- **Forms server**: `PGDATABASE=<db> python web/forms/server.py --csv-root
  <dir> --insecure-cookie` (the `lab-forms` launch config), then sign in on
  `http://127.0.0.1:8779/` with a login in `lab_rw`. End to end:
  `PGDATABASE=lab_forms python tests/check_forms_server.py` on a database
  with `schema.sql` and `grants.sql`, as a superuser.
- **Forms page, in a browser**: `PGDATABASE=lab_formspage python
  tests/check_forms_page.py [--channel msedge] [--only a,b] [--forms-js F]
  [--work-dir D] [--visible]` on a database of its own with `schema.sql`
  and `grants.sql`, as a superuser, on a server that asks the member logins
  for their password (not `trust`). It needs psycopg and Playwright
  (`playwright install chromium`, or an installed browser with `--channel`).
  It starts `server.py` as a process of its own on a free port and uses the
  page as a person does, headless unless `--visible`; each check prints one
  line and the last line is `check_forms_page: OK (...)`. A change to the
  page's behaviour gets a check there, and `--forms-js <the file before the
  change>` is the negative control: the new check must fail with it.
  Layout, and what only MATLAB shows, stay with the manual checklist,
  `design_docs/testing-locally.md` §4.1.
- **Dashboards' help links, Backups page and project export, in a browser**: `python
  tests/check_dashboard_page.py [--channel msedge] [--page F] [--live F]` (no
  database; needs Playwright; `--page` / `--live` serve an earlier file as the
  negative control; prints `check_dashboard_page: OK`).
- **MCP server**: `cd mcp-server && pip install -e .[test] && python -m pytest
  tests` (set `CARASLABDB_TEST_DB` to a scratch database to include the
  integration tests)
- **Web dashboard**: static file server, e.g. `python -m http.server 8777
  --directory web` (already configured as the `lab-web` launch config in
  `.claude/launch.json`), then open `http://localhost:8777/lab-dashboard.html`.
  It renders entirely from in-page synthetic data — no server-side changes
  are needed to iterate on it.

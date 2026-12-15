# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

A metadata/provenance system for the Caras Lab's extracellular electrophysiology
data. It has nine parts:

- **`design_docs/schema.sql`** — the canonical PostgreSQL 14+ DDL (schema `lab`).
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
  `artifact_disposition`, the NAS-search tables (`scan_layout`,
  `scan_directory`, `scan_run`, `scan_run_result`, `scan_file`) and the
  colony and protocol tables (`breeder_pair`, `litter`, `protocol`,
  `protocol_species_limit`, `protocol_assignment`,
  `protocol_assignment_withdrawal`) and `project_badge`; `design_docs/tagging.md`, `design_docs/variables.md`,
  `design_docs/forms.md` and `design_docs/nas-import.md` are the user-facing
  guides.
- **`@CarasLabDB/`** — a MATLAB class-folder wrapper (`CarasLabDB` class) that
  connects to that database and exposes typed insert/retrieve methods for
  every table.
- **`python/`** and **`r/caraslabdb/`** — the same interface for Python (package
  `caraslabdb`, class `CarasLabDB`, psycopg 3) and for R (package
  `caraslabdb`, an R6 class `CarasLabDB`, DBI with RPostgres): every public
  method of the MATLAB class under its name in `snake_case`, with the same
  arguments, sending the MATLAB class's SQL. `design_docs/python-r-clients.md`
  is the guide; the rules are under "The Python and R clients" below.
- **`web/lab-dashboard.html`** — a standalone HTML/JS dashboard that
  visualizes the schema's data model with seeded synthetic data
  (`window.LAB_DATA`, generated in-page by a mulberry32 PRNG). It has no
  backend/API calls — it does not talk to the live Postgres database. Its one
  network dependency is Chart.js from a CDN; without it the page shows a
  notice in place of the charts and everything else works. Keep it that way:
  no backend, no other external resources. Timestamps are shown in the
  viewer's time zone (`fmtDate` / `fmtDateTime` / `localDay`).
  **The Overview** leads with what a person acts on: *Needs attention* (`a`;
  lab-wide), the projects, *Lab web tools*, *Recently active*, *System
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
  other side of 80 or 85). **Exports** write a cell as stored, except that
  in the CSV a text a spreadsheet would run as a formula (the rule of
  `lab.fn_formula_problem`: a start of `=`, `@`, tab or CR, or `+`/`-`
  that is not a plain number by `fn_form_number_ok`) gets one `'` in front
  (`csvCell`); the workbook's String cells need no guard, since a formula
  there is only an `ss:Formula` attribute, never written from data. "On NAS", the storage chart and the Integrity
  tiles count present files (`isArtifactPresent`, each file once) and a
  tile lists exactly the rows it counts; Age is calendar days to the
  viewer's date at `NOW` (`ageDays`). A subject page shows each of its
  projects' badge, and so do the Projects table, the Overview's project
  cards, a project page's heading, the project dialog's title and the Go to
  results (`projectBadges`, `projectBadge`: an `img` from a `data:`
  URL of the stored SVG text, never markup); the demo's four are the texts
  the database drew for its synthetic projects, embedded, never drawn in the
  page. Lineage follows
  `fn_artifact_lineage`: every node the end of its correction chain,
  retracted ones included and marked.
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
  `projectBadges` (`svg` as stored), the whole value log as
  `variableValues` (values as text, exactly as stored), `retractions`,
  `dispositions` and `subjectForms` (`lab.subject_form` with the template's
  label: a subject's association with a project other than its own), and
  `bodyWeightFields` (each template version's `"body_weight": true` field).
  Current tags, current variable values and "active" are derived in the
  browser, in the same way as `tag_current`, `variable_current` and the
  `*_active` views. The `integrity` summary is not in `lab_data.sql`: it comes
  from `web/live/lab_integrity.sql`, which `server.py` runs on its own
  5-minute cache and splices into the payload (`server.py --dump` prints the
  full payload). So is `status`: `database` from `web/live/lab_status.sql`
  (`archive_mode` + `pg_stat_archiver`, `lab.scan_directory_status`; 1-minute
  cache) and `tasks`, the scheduled tools' status files in `--status-dir`
  (`<task>.json`, format `caraslabdb-task-status/1`, a contract shared with
  `tools/`: do not change it; read on a 5-minute cache, every expected task
  listed, a bad file reported with its problem, never dropped); and `links`
  (`--forms-url`, default `forms/`, and `--link LABEL=URL`; relative or
  http(s) only). `web/live/lab-dashboard-live.html`
  is *generated* from the offline demo (swap the synthetic `<script>` for the
  loader, wrap the app IIFE as `window.__initDashboard`); regenerate it if the
  offline demo's app logic changes, rather than editing it by hand. The
  script writes CRLF line endings; the repository stores the file with LF.
  `server.py` serves only the page and `/api/data`, caches the export for 5 s
  and gzips it.
- **`web/forms/`** — the browser data-entry tool (`design_docs/forms.md`).
  `server.py` (standard library plus psycopg 3) serves `forms.html` /
  `forms.js` / `forms.css` and a JSON API over the SQL write paths
  (`lab.fn_publish_form`, `fn_add_subject_form`, `fn_record_observation`,
  `fn_set_entry_note`, `fn_set_entry_tags`, `fn_register_tag`,
  `fn_retract`, and `fn_set_variable` for a subject's baseline weight).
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
  page does not show. Only a lost connection (closed, or SQLSTATE class 08)
  signs a member out; a timeout or deadlock is a retryable 503. A successful
  sign-in ends the session the request's cookie named (`SessionStore.remove`,
  as sign-out); a session's connection is never closed under a request that
  holds its lock (`Session.close` defers it to `with_conn`). Failed sign-ins
  pause a login after `FAILED_LOGIN_LIMIT` within `FAILED_LOGIN_PAUSE` of
  each other; once the pause has passed the count starts again. The outbox's
  sends have a timeout (`SEND_TIMEOUT_MS`) and take the network-error path;
  Discard and `flush` hold one lock (`caraslab-forms-outbox`) and write back
  an item only if it is still there unchanged (`obIfStill`). A correction
  sends a datetime value or session time the person did not change as the
  text the server gave. JSON bodies
  refuse fractional numbers, since every
  value travels as the text typed. After each change `csv_export.py`
  regenerates the subject's CSV for the project (`<root>/<project>/<subject>.csv`,
  each name made printable ASCII without what Windows forbids by
  `sanitize_component`, `~` and a hash added when it had to change)
  from the database: atomic replace, `_manifest.json` of the hashes it wrote,
  hand-edited files renamed aside, locked files retried every minute as the
  `PG*` login (`lab_forms`, `lab_ro`), `--rebuild-csv` for all (with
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
  event id. Shortcuts: Ctrl+S, Ctrl+K, Ctrl+E, Alt+P, Alt+1..3, Ctrl+O,
  Ctrl+?. **Offline** (`forms.md` §7, §8): `forms-sw.js`, a service worker,
  keeps only `forms.html` / `forms.js` / `forms.css` (hashes written into it
  by the server, a cache per version), never an `api/` answer; every JSON
  answer states the cookie's session (`X-CarasLab-Session-Login` /
  `-Expires-In`), and while the server cannot be reached the page lets new
  entries into the outbox only for that login and only until that stated
  end, using what it read (IndexedDB `caraslab-forms-context`, cleared by an
  explicit sign-out; never a password). An entry sends `form_version`; one
  whose subject form has moved since is 409, not stored. *Import (JSON)*
  checks every item's shape, never writes over an id with other content, and
  holds what it adds until its author, signed in, checks and sends it.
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
  typed is rewritten beyond case and surrounding spaces (a spelling that
  would fit is offered, never applied); the CSV's `Tags` column and every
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
  text stored and does no arithmetic. **Project badges**: `api/subject`
  and `api/context` carry `project_badge` (the stored SVG text, NULL when
  none) on the subject and each subject form; `badgeImg` shows it on the
  subject card, each subject form and the entry form's title, as an `img`
  from a `data:` URL, never as markup. The MATLAB husbandry grid colours a
  typed weight by the same rule (`CarasLabDBApp.weightBand`, BigDecimal):
  keep the two in step.
- **`mcp-server/`** — a Python **read-only** Model Context Protocol server
  (`src/caraslabdb_mcp/`) that gives an LLM agent typed `get*` tools mirroring
  `@CarasLabDB`'s read surface (reference tables, subjects/sessions, events and
  their detail rows, artifacts, verifications, `fn_artifact_lineage`,
  provenance edges, `fn_check_integrity`, and the tag tools `get_tag_namespaces`,
  `get_tags`, `get_entity_tags`, `find_by_tags` plus `tags`/`any_tags`/`none_tags`
  filters on the entity tools, and the NAS-search tools `get_scan_directories`,
  `get_scan_runs`, `get_scan_files` in `tools/scans.py`, over
  `lab.scan_directory_status`, `scan_run` + `scan_run_result`, `scan_file` and
  `scan_file_latest`, and `get_breeder_pairs`, `get_litters` (`tools/breeding.py`),
  `get_protocols`, `get_protocol_assignments`, `get_protocol_usage`
  (`tools/protocols.py`)). Its one hard invariant is that it cannot write: no write
  tools, every query inside a rolled-back `SET TRANSACTION READ ONLY`
  transaction, and a `SELECT`-only role. No tool accepts a table/column name or
  raw SQL, and every list tool is bounded by `limit` (default 200, max 1000).
  The schema's table and column names are hard-coded — the event-detail
  tables/columns in `src/caraslabdb_mcp/schema_map.py`, the rest in the
  per-tool filter signatures under `src/caraslabdb_mcp/tools/` — so a schema
  change must be mirrored there (and, after launch, `db.SCHEMA_VERSION`
  bumped; a new table or view also needs its `db.DEFAULT_ORDER_BY` entry).
  See
  `design_docs/mcp-server.md`.
- **`tools/`** — Python scripts, cross-platform, standard library only except
  that the verifier and the NAS importer need psycopg: `backup_lab.py` (database + roles +
  manifest; a psql session that reads no table exports a snapshot and holds
  it open while `pg_dump --snapshot` dumps it and the manifest is counted in
  it, so both have the same rows; the dump is verified by reading it to its
  end, never `pg_restore --list` alone;
  prunes only after success, `--check HOURS` for monitoring, which reads
  the newest dump to its end too, `--copy-to` for an off-machine copy;
  `--pg-exec` keeps working: every program goes through the prefix, and
  a dump made through it is written through a pipe, never given the file),
  `restore_lab.py` (roles +
  database into a NEW database, checked against the manifest),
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
  appends `artifact_verification` rows; needs a login inheriting `lab_rw`;
  `missing` only for a path not found while its root still looks mounted --
  same device, not empty, looked at again before each `missing` -- any other
  error skips the file, a root that drops skips its remaining files; exit 0
  / 1 missing or mismatch / 3 a file not checked / 2 usage, connection or a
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
  for monitoring; `prepare-restore` builds a NEW data directory recovered
  to a zoned time or the end of the archive, pausing at the target, never in
  a non-empty folder; no `--pg-exec`: it runs where the cluster's files
  are), `task_status.py` (the status files of the scheduled tasks,
  `--status-dir DIR` writes `DIR/<task>.json`, format
  `caraslabdb-task-status/1`, atomically, whatever the outcome; a failure to
  write one never changes the exit code; `finished_at` is never earlier than
  `started_at` (the writer clamps it: the wall clock can step back during a
  task); `run_task(task, body, argv)` and
  `write_status(...)` are its API, `DEFAULT_STALE_HOURS` the task names),
  `import_nas_files.py` with its package `tools/nas_import/` (searches the
  directories listed in `lab.scan_directory` for files not yet registered and
  registers a session, an event and `artifact` rows with `ok` verifications:
  `run` is the scheduled, unattended search of the directories that are due
  (`lab.fn_scan_due()`), needs a login inheriting `lab_rw` that also holds
  INSERT on the three scan logs (`lab_scanner`) or the owner, and exits 0 / 1
  (a directory `failed` or `unreachable`, or a report that could not be
  written) / 2 (usage, connection, missing privilege); `check` is its
  monitor and only reads: exit 1 when a directory is overdue, two overlap,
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
  with nothing written)). See `design_docs/nas-import.md` and the invariants
  under "Directory searches" below.

Read `design_docs/overview.md` first for the conceptual model, then
`design_docs/database-design.md` for the table-by-table rationale — both are
short and are the intended entry point, not just reference material.

**Other repositories** (`design_docs/integrating-external-tools.md`):
CarasLabDB is never a git submodule, subtree or vendored copy in another
repository, and is never customized for one: no toolbox-specific table,
method, option or branch, and `+labclient` names no toolbox. A tool depends
on the one checkout on the computer's MATLAB path (checking
`labclient.Api.atLeast(n)`) or on the installed Python / R package, and a
need it has is met by a general change here. That guide's §7 is the block of
instructions for a consuming repository's agents; keep it in step with the
rules here.

**Production target:** a MECM-managed (Microsoft Endpoint Configuration
Manager) Windows 11 machine used as the lab's server;
`design_docs/deployment-windows.md` is the primary deployment guide (Linux and
Synology guides are alternatives). Role model (`grants.sql`): the schema is
owned by a dedicated non-superuser admin role that also applies migrations;
`lab_rw` and `lab_ro` are group roles, never logins; each lab member has
their own login `IN ROLE lab_rw`, and the dashboard and MCP server each have a
login inheriting `lab_ro`; the scheduled NAS search has `lab_scanner`, in
`lab_rw` plus INSERT on the three scan logs, which `lab_rw` lacks. Never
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
  `variable_value`, `retraction`, `artifact_disposition`, `form_version`,
  the NAS-search logs `scan_run`, `scan_run_result` and `scan_file`, and the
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
  restores it (the successor is active). Not a substitute for a correction.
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
  and `tools/verify_artifacts.py` checks only present files.- The mutable tables (reference, project, `subject`, `session`) are edited in
  place, and the `fn_log_row_change` triggers record every UPDATE/DELETE in
  `row_history`.
- Two timestamps per event: `occurred_at` (when it happened) vs. `recorded_at`
  (when the row was inserted) — they routinely differ.
- **Who wrote a row.** `recorded_by` / `created_by` / `verified_by` /
  `applied_by` / `retracted_by` / `set_by` / `assigned_by` / `withdrawn_by`
  name a person. The database also
  stamps the login: `event.recorded_login`, `artifact.created_login`,
  `artifact_verification.verified_login`, `tag_assignment.applied_login`,
  `retraction.retracted_login`, `variable_value.set_login`,
  `protocol_assignment.assigned_login`,
  `protocol_assignment_withdrawal.withdrawn_login` and, for the NAS
  search, `scan_directory.created_login` and `scan_run.run_login` are set to
  `session_user` by the `trg_*_stamp_login` triggers whatever the client
  sends (NULL only on rows older than pre-launch schema version 4). Clients never send them
  and do not carry them forward in a correction. `lab.person.db_login` maps a
  login to a person (`lab.fn_current_person()`); the database fills the
  person column from it when the client names nobody, and the MATLAB class
  uses it to resolve the current person. Only the admin may set `db_login`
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
- **File and folder names are printable ASCII.** The five path CHECKs
  (`session`, `artifact`, `project_artifact`, `scan_directory`,
  `scan_file`) refuse a character outside space..`~` and the characters
  Windows does not allow in a name (`< > : " | ? *`), never rewriting it:
  outside ASCII one name has several spellings (NFC / NFD, case folding by
  collation), so one file could be two rows. Variable and form names are
  ASCII too: `lab.fn_canonical_variable` folds only `A`-`Z` and ASCII white
  space (never `lower()` or `\s`, which follow the collation:
  `lower('İ')` is `i` under one, two characters under another) and the
  name CHECKs refuse the rest; the three clients' `normalizeVariableName` /
  `normalize_variable_name` and the forms page's `canonicalName` fold
  exactly that and refuse a no-break space or an accented letter. The
  clients' judgment of a path is `labclient.Roots.pathProblem`; the NAS
  importer's `layouts._common.unstorable_reason` (`path_not_storable`).
- **Every function pins `search_path`** (`SET search_path = pg_catalog,
  pg_temp`), trigger or not, and refers to `lab` objects by qualified name.
  This is a security boundary: a subject rename cascades into the
  append-only tables as their owner, and a privileged role (a restore's
  superuser, the owner) calls `fn_check_integrity` and the others; an
  unpinned function would resolve names with the caller's search path, where
  a member could have planted a better-matching overload of a built-in.
  `grants.sql` also takes CREATE on schema `public` from PUBLIC (granted by
  PostgreSQL 14). Any new function must pin it (`tests/roles_test.sql`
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
  semantics, and `fn_tag_filter_problems` the check every client runs first
  so a mistyped token is an error rather than a silently wrong result.
  "Latest" in `tag_current` is insertion order (`assignment_id`), never
  `applied_at`; the policy trigger draws the id after it holds its lock,
  never the client's (also in `variable_value`, `artifact_disposition`,
  `scan_run`, `scan_file`: every log read "latest by id"). **No derived `entity_id` column on `tag_assignment`:** the
  subject-rename hatch in `fn_forbid_mutation` passes only if every column
  except `subject_id` is unchanged under the cascade, so a stored copy of the
  id would make `fn_rename_subject` fail for tagged subjects — `entity_id` is
  computed in the views and functions. A correction does not inherit tags: the
  MATLAB class copies them forward, and `fn_check_integrity` warns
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
  not by the client — do not also copy them in MATLAB.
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
  `CLB03`; a correction keeps the subject form and version, sets changed
  values, unsets cleared ones and carries tags. Values are the text typed: a
  JSON number is refused, and a number only in the form `numeric::text` gives
  back (`fn_form_number_ok`; `1.50` stays `1.50`, `1e3` is refused, never
  rewritten). Text a spreadsheet would run as a formula is refused in a
  value, an option, the note and the session label: `lab.fn_formula_problem`
  is the one rule (a start of `=`, `@`, tab, CR, or `+`/`-` not followed to
  the end by a plain number by `fn_form_number_ok`), never a rewrite. A
  subject id and a project name are held to the same rule
  (`trg_subject_formula_guard` / `trg_project_formula_guard`,
  `lab.fn_name_formula_guard`), a rename by `fn_rename_subject` too: they
  reach the forms CSV's cells, so `=x`, `@x` and `+3` are refused with the
  function's reason, `-12` is not. A
  correction locks the entry it corrects, the lock `fn_set_entry_note` /
  `fn_set_entry_tags` take before deciding the entry is current.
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
  naming another path's artifact. `trg_scan_directory_policy` (advisory lock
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
    printable ASCII, `< > : " | ? *`, not UTF-8, ...) gets **no memory row**,
    since none could name it: its group is held `path_not_storable`, and the
    file is told in the report (`not_storable`) and in the run's
    `details.not_storable`, by `ids.shown` (bytes that are not UTF-8 as
    `\xNN`), never stored under another spelling.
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
    inserted by the owner (`epsych`, `intan` -- traditional and both split
    formats -- and `openephys`; TDT has none until its folders are
    profiled), and its data files a line in `engine.is_data_file` (the copy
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
  (`protocol_assignment_current`). **`lab.fn_assign_protocol` and
  `fn_withdraw_protocol_assignment` are the write path**; the policy
  triggers (lock per subject, ids and times the database's) refuse the
  protocol the subject is on now and a date earlier than the current one's.
  `assigned_on` NULL means "not recorded"; never make one up. A withdrawal
  is a row of `protocol_assignment_withdrawal` (the shape of `retraction`),
  never an update. Expired is `lab.fn_protocol_expired` (in force through
  `expires_on`, by the date in America/New_York, never `current_date`).
  `protocol_usage` counts per protocol and species.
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
  (`getProjectBadge` / `get_project_badge`, `File=` writes it byte for byte)
  and never draw a badge; only the owner changes one (`fn_assign_project_badge`
  and the SECURITY DEFINER trigger function are REVOKEd from PUBLIC, `lab_rw`
  has no INSERT or UPDATE on the table); a badge is not an identifier (the
  name is); the drawing rules of a `generator_version`
  never change (`schema_test.sql` pins a digest of all version-1 designs,
  the text of the lab's generator byte for byte); a change is a
  new version, and stored badges stay as drawn; a page shows the SVG as an
  image (`<img src="data:image/svg+xml,...">`), never as markup inserted into
  the page. The dashboards and the forms page show them (above, and
  `web/forms/`), and the MATLAB app on the Subjects tab's `project_id` cells
  and in the subject editor's Project list (`pProjectBadgeFiles`: written
  with `getProjectBadge(File=)` into a folder of the app's own, read once
  per session, again on Refresh).
- `lab.fn_check_integrity()` has 19 checks (see `database-design.md` §4.2);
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
re-created in the migration); `CarasLabDB.SchemaVersionExpected`, the MCP
server's `db.SCHEMA_VERSION`, the Python and R clients'
`SCHEMA_VERSION_EXPECTED` / `schema_version_expected` and the forms server's
`SCHEMA_VERSION` bumped; and `tests/check_migrations.py` passing (CI runs it:
the schema as launched, frozen in `design_docs/migrations/launch/` with
`--freeze-launch`, plus every migration must give what a fresh install gives;
`design_docs/migrations/README.md`). Function and view bodies in a migration
must be byte-identical to `schema.sql`.

## The MATLAB interface (`@CarasLabDB`)

`CarasLabDB.m` is the class definition; large methods are split into their own
files under `@CarasLabDB/` and declared in the `methods` signature block near
the top of `CarasLabDB.m` (the standard MATLAB class-folder pattern — do not
inline a large method back into `CarasLabDB.m`, and do not add a new large
method without also adding its signature to that block).

Key behaviors baked into the class:

- Connects via the **native `postgresql()`** Database Toolbox interface (no
  ODBC/JDBC config).
- Resolves a **"current person"** at construction (`PersonId`/`PersonEmail`/
  `PersonName`, or else the person mapped to the login by
  `lab.fn_current_person()`) and auto-populates `created_by`/`recorded_by` on
  inserts unless overridden per call.
- `UseActiveViews` (default `true`) controls whether `get*` methods read
  `*_active` views or full history; overridable per call with `ActiveOnly=`.
- All SQL is built by hand and values are escaped via the static
  `sqlLiteral` helper (quote-doubling, typed casts for `timestamptz`/`jsonb`,
  non-integer numbers as the shortest decimal that round-trips the double,
  timestamps to microseconds).
  **Table/column identifiers are always supplied internally, never from
  end-user input** — preserve that invariant in any new method.
- `pSet`/`pIsProvided` implement "omit unset Name=Value args from the INSERT
  so the DB default/NULL applies" — MATLAB's `missing` string / `NaN` / `NaT`
  / `[]` all mean "not provided."
- Event inserts go through `pInsertEvent`, which writes the base `event` row
  and its detail row in one transaction (via `pTransact`), matching the
  schema's paired base+detail design.
- At connection the class sets the session time zone to the workstation's
  zone (unzoned datetimes read back are then local) and reads the schema
  version; a mismatch is an error unless `AllowSchemaMismatch=true`. It warns
  when no current person resolves.
- Tags: `addTag`/`removeTag`/`setTag`/`registerTag`/`addTagNamespace`/
  `getEntityTags`/`findByTags` (own files) and `getTagNamespaces`/`getTags`/
  `updateTagNamespace`/`retireTag` (inline) write through `lab.fn_tag` or the
  vocabulary tables; `Tags=`/`AnyTags=`/`NotTags=` on the `get*` methods call
  `lab.fn_tag_match` via `pTagWhere`. Static `normalizeTag`/`parseTag`/
  `displayTag` mirror `fn_canonical_tag` locally (keep them in step with it);
  the kind-to-(table, pk) map `pTagEntity` is fixed, like the other
  identifiers.
- `pTransact(fn)` runs a multi-statement write as one transaction (manual
  `AutoCommit` toggle + commit/rollback); use it for any new method that writes more than
  one statement. `pInsertEvent`, `supersedeArtifact`, `addArtifact(Supersedes=)`
  and multi-tag `addTag`/`removeTag` go through it. It marks the transaction
  (`SET LOCAL caraslabdb.txn`) and reads the mark back before `COMMIT`: when a
  statement fails, the Database Toolbox rolls back by itself, starts another
  transaction and, for a `fetch`, runs the statement again, so without the
  check a transaction could commit its second half without its first
  (`CarasLabDB:transactionInterrupted`). Never catch a database error inside
  a `pTransact` body and continue.
- Three ways to send SQL, and which to use (see
  `design_docs/matlab-database-toolbox-notes.md`): `pSelect` for a read (it
  drops a trailing semicolon, which would make the driver's `SELECT * FROM
  (...) as temp LIMIT 0` probe a syntax error in the server log); `pWrite`
  for a statement that writes and returns rows (`INSERT`/`UPDATE ...
  RETURNING`, `SELECT lab.fn_...()`), which always runs inside `pTransact`;
  `pExec` for a statement that returns nothing.
  `VariableTests/fetchedWritesAreInTransactionsAndReadsAreBare` checks it.
- `supersedeEvent`/`supersedeArtifact` implement the correction workflow:
  read the old row(s) as exact text (`pRowsAsText`, via
  `jsonb_each_text(to_jsonb(row))`), carry every column forward except
  explicit overrides, set `supersedes`, insert as new. Carried values never
  pass through a MATLAB double or datetime. `supersedeEvent` also copies the
  event's `event_input` edges (unless `CarryInputs=false`) and supersedes each
  active artifact it produced with one pointing at the new event — moved to
  the new subject/session when the correction changes them — all in one
  transaction. `Supersedes=` on an `add*Event` method carries provenance the
  same way. Any insert that sets `supersedes` also copies the predecessor's
  current tags onto the successor (`pCarryTags`), skipping retired tags with
  a warning. The database-stamped `*_login` columns are never carried, and
  variables are not copied by the class (the database's trigger does it).
- Variables: `setVariable(kind, id, name, value, Units=, Label=,
  Description=, Note=)`, `getVariables(kind, id, History=)` and
  `defineVariable` (own files); `unsetVariable`, `getVariableValues(name,
  Kind=)`, `getVariableDefinitions`, `updateVariableDefinition`,
  `retireVariable` (inline). Writes go through `lab.fn_set_variable` /
  `fn_unset_variable` / `fn_define_variable`; static `normalizeVariableName`
  mirrors `fn_canonical_variable` (in all three clients: `A`-`Z` to lower
  case and ASCII white space folded, nothing outside ASCII, which is
  refused; the name sent is the canonical one).
- Projects: `addProject(Name=, Description=, ProtocolIds=, StartedOn=,
  IsActive=, Notes=)` and `updateProject(id, ..., Clear=)` (own file) write
  `lab.project` (`protocol_ids` is free text: the approvals the work is done
  under, several separated by commas); who works on it is
  `addProjectMember` / `updateProjectMember` (the role) /
  `removeProjectMember`, and its documents and logs `addProjectArtifact` /
  `updateProjectArtifact(id, ..., Clear=)` (own file) /
  `removeProjectArtifact`. All are in-place edits of the mutable layer, like
  `updateSubject`; a statement that returns rows (`UPDATE` / `DELETE ...
  RETURNING`) goes through `pWrite`, and a key that matches nothing is an
  error (`CarasLabDB:projectNotFound`, `projectMemberNotFound`,
  `projectArtifactNotFound`).
- Retraction and housekeeping: `retractEvent(id, reason)` /
  `retractArtifact(id, reason)` (through `lab.fn_retract`), `checkIntegrity()`
  (`lab.fn_check_integrity()`), `addHusbandryBatch(T, OccurredAt=)` (one
  weigh-in sheet in one transaction), `addArtifactFromFile(path,
  ProducedByEventId=, StorageRootId=, RootPath=)` (computes size and SHA-256).
- Clients that record work while the server may be unreachable (the
  ephys_analysis toolbox): ids minted by the caller (`EventId=` on every
  `add*Event`, `ArtifactId=` on `addArtifact`/`addArtifactFromFile`,
  `SessionId=` on `addSession`; `pCheckUuid`), and `recordEvent(type,
  EventId=, Digest=, ...)` (own file), which writes an analysis, recording or
  behavior event with its inputs and output files in one `pTransact` and is
  safe to send again: the digest is stored in `event.attributes.client_digest`;
  the same id and digest is "existing", another digest
  `CarasLabDB:idConflict`; a file already registered with the same bytes at
  the same path is reused (its *active* row, in `artifact_active`) and listed
  in `attributes.unchanged_outputs`, and a file whose rows are all withdrawn
  (retracted, or corrected to another file) is refused
  (`CarasLabDB:fileWithdrawn`), never reused; `MissingInputs="skip"` leaves
  out inputs not yet in the database (`addEventInput(..., IfExists="skip")`
  adds them later), and an "existing" answer reports again the inputs that
  still have no edge and the `replaces` rows not recorded (`SkippedInputs`,
  `SkippedReplaces`), so a sender whose first answer was lost still queues
  them (`FakeBackend` does the same). Its Detail and
  Outputs field names are checked against fixed column lists (the Detail
  columns are `CarasLabDB.recordEventColumns(type)`, static, the one list),
  and their values, like a correction's overrides (`pMergeOverrides`), are
  held to the column's kind by `pColumnValue` (the clients' `column_value`
  rule: `_at` a zoned datetime, never text; the whole-number columns a whole
  number). Every datetime it is given must be zoned (`CarasLabDB:unzonedTime`);
  a NaN or Inf in a struct sent to jsonb is `CarasLabDB:invalidJson`, never
  null, and a value of several elements in Detail, Inputs or Outputs (a
  string array, a cell) is `CarasLabDB:scalarExpected`, never left out.
  A whole number of an integer class (`int64`, `uint64`, ...) is written
  from its own class, never through a double (`sqlLiteral`: `string(v)`,
  not `sprintf("%d")`, which prints a large `uint64` in exponent form).
  **A path is looked up as the database writes it**:
  `lab.fn_normalized_path` (backslashes to `/`, white space at the ends, `//`,
  `.` segments and a trailing `/` removed) is the one definition, applied by
  the `trg_*_normalize_path` triggers; every client lookup by a given path
  (`recordEvent` outputs, `recordArtifactMove`, `RelativePath=` of
  `getArtifacts` / `getSessions`, in all three clients) compares with
  `lab.fn_normalized_path(<given>)` in SQL, never with the text as given.
  `CarasLabDB.jsonText(text)` (a `CarasLabDBJson` value, at the repository
  root) sends JSON text to a jsonb column as written, never through
  `jsonencode`. The constructor takes `ConnectTimeout=` (sets
  `PGCONNECT_TIMEOUT` for the `postgresql()` call only), `StatementTimeout=`
  and `LockTimeout=` (session settings). `getArtifacts` takes
  `StorageRootId=`, `RelativePath=`, `PathPrefix=`, `PresentOnly=`;
  `getSessions` `RelativePath=`. `addArtifactDisposition` /
  `getArtifactDispositions(LatestPerFile=)` (inline) write and read the
  disposition log; `recordEvent` records an output's `replaces` row as
  `replaced` and a reused file that was gone as `restored`.
  `recordArtifactMove(id, StorageRootId=, RelativePath=, OccurredAt=,
  ObservedChecksum=, VerifiedAt=, Note=)` (own file) records a file found at
  another path with the same bytes in one `pTransact`: the row there (an
  active present one, else a new row copied as exact text from the old one,
  not a correction, no tags or variables), the caller's `ok` check of it,
  and the `moved` disposition. `getArtifactVerifications(ByFile=true)` lists
  the checks of the file across every row describing it.
- Colony and protocols (inline): `getBreederPairs`, `getLitters`,
  `getProtocols` (with `is_expired`), `assignProtocol(subjectId,
  protocolCode, AssignedOn=, Note=, Attributes=, AssignedBy=)`,
  `withdrawProtocolAssignment(id, reason)`, `getProtocolAssignments(SubjectId=,
  ProtocolCode=, CurrentOnly=true)`, `getProtocolUsage`.
- NAS directory searches: `getScanLayouts`, `getScanDirectories` (reads
  `lab.scan_directory_status`, so the schedule is the database's),
  `getScanRuns`, `getScanFiles(Status=, StorageRootId=, PathPrefix=,
  ScanRunId=, LatestPerFile=)` (`mtime_ns` comes back as text), and
  `addScanDirectory` / `updateScanDirectory(id, ..., Clear=)` (own files;
  `Clear=` sets `"window"`, `"rig"`, `"pair_with"` or `"notes"` to NULL, the
  others cannot be) write `lab.scan_directory`, which `lab_rw` may not:
  `canEditScanDirectories()` asks INSERT and UPDATE separately (for
  `current_user`) and the database's refusal reaches the caller with its own
  message. Intervals and the minimum age travel as whole minutes and window
  times as `HH:mm` text; the class checks the window and the mode before any
  SQL, and never the overlap, the time zone or the freeze, which are the
  database's. `PathPrefix=` is `starts_with`, never `LIKE`.
- The GUI (`@CarasLabDBApp`, a programmatic `uifigure` app, not App
  Designer) has a Projects browse tab and a project editor
  (`showProjectEditor`: Add Project, Ctrl+Shift+P, or Edit, Ctrl+D, on a
  project row) that holds a project's details, its people with their roles
  and its links in one window: Save details (Ctrl+S) adds the project or
  writes the changed details after `confirmChanges`; Set and Save link write
  one person or one link (an edit is confirmed, an add is not); Remove asks
  first; a new project gets people and links once its details are saved;
  Open hands only http(s) links to the browser. It adds per-row editors for tags (Ctrl+T) and variables (Ctrl+L), a
  retract action (Ctrl+Delete), a file-disposition dialog (Ctrl+Shift+F), a
  daily husbandry entry grid (Ctrl+H; a typed weight orange below 85% of
  the subject's baseline, red at 80% or lower, exactly, by
  `CarasLabDBApp.weightBand`), a NAS-directory dialog (Ctrl+Shift+D,
  toolbar "Scan directories…", `showScanDirectoriesDialog`: the list with its
  schedule, a form for `addScanDirectory` / `updateScanDirectory` (an existing
  directory's update sends only the fields edited since the form was loaded,
  never a stored value the form shows trimmed) -- interval and minimum age as
  number and unit, hours `HH:mm`, root / path / layout / time zone disabled
  once the directory has runs -- and tabs of its runs and held files; Ctrl+S,
  Ctrl+N, Ctrl+R, Esc; read-only unless `canEditScanDirectories`) and an
  integrity view (Ctrl+I) with File… (Ctrl+Shift+F) and Find files… (Ctrl+F,
  `showFindFileDialog`, window "Find missing files": lists a mounted
  storage root folder by folder, reads only candidates -- files of a
  missing file's size, narrowed by an optional file-name regex, which is
  also how a file with no recorded size is looked for -- matches by
  checksum only, shows a progress window with counts, bytes, time and Stop
  for every phase, and records a move or an `ok` check after a
  confirmation). Missing-file recovery is one path, in plain language:
  Locate file… (Ctrl+O, Artifacts tab, `showFileAccessDialog`) says
  whether the selected file is where it is recorded, by
  `CarasLabDBApp.fileAccess` (database-free: "missing" only when the
  storage root is reachable, not empty, not another root's marker, and the
  file's folder can be listed; otherwise `unavailable` / `root_empty` /
  `wrong_root` / `folder_unreadable` / `access_denied`, never "missing"),
  follows recorded moves, and its Find this file opens the same
  `showFindFileDialog(MountPath=, SearchFolder=)` in the deepest folder
  still there. Rules a change must keep: a result is classed by
  `CarasLabDBApp.recoveryVerdict` (Verified / Multiple / Possible /
  Search incomplete / No match; a name or size alone is never a match,
  and a search with an unlistable folder, a Stop, or the root gone during
  it is never "No match"); only a verified match can be recorded; with
  several identical copies the confirmation's answer is "Use this copy";
  the file is looked at again (exists, same size and modification time
  as when it was hashed) before anything is written, and that look is
  repeated after the person confirms; the modification time kept as "when
  it was hashed" is the one taken before the read, and a read during which
  the size or modification time changed is refused (`changedWhileRead`); the
  confirmation and
  the summary say that only the database's record changes, never the
  file. In the tag editor the Delete key removes only a tag selected in the
  list (the Remove button also takes the typed one). `fileChecksum(ProgressFcn=)`
  reports bytes read per chunk, and a file not read whole to the size it had
  when the read began is `CarasLabDB:fileReadIncomplete`. Ctrl+? lists the shortcuts. Its settings persist
  through `getpref`/`setpref` (`loadPrefs`/`savePrefs`).

## The shared client (`+labclient`)

`+labclient/` (a MATLAB package at the repo root, beside `@CarasLabDB`) is the
one client the lab's MATLAB toolboxes (ephys_analysis, EPsych) record through
when the database may be off or out of reach. It was extracted from
ephys_analysis (`LabDB` -> `labclient.DB`, `LabDBSettings` -> `Settings`,
`LabDBSecrets` -> `Secrets`, `LabRoots` -> `Roots`, `LabBundles` -> `Bundles`,
`LabOutbox` -> `Outbox`, `LabHasher` -> `Hasher`, `LabDBBackend`/`CarasBackend`/
`FakeBackend`, `LabDBPanel`/`LabDBLamp` -> `Panel`/`Lamp`, the generic part of
`LabSync` -> `Sync`) and adds `Prefs`, `SubjectCache`, `pathKey`. The invariant
is the old one: **nothing waits for the database and nothing fails because of
it** — `DB.connect` returns `[]` (never an error), every record is written to
the outbox first, and the sender sends once (the database keeps id + digest).
Rules a change must keep:

- **One setup per computer.** Settings are one struct in the MATLAB preference
  group `CarasLabDBClient` (`labclient.Prefs`; tests use `Prefs.useTemporary`,
  env `CARASLABDB_CLIENT_PREFS_FILE`), the password is in the MATLAB vault, the
  client folder is `%LOCALAPPDATA%\caraslabdb\client` (env
  `CARASLABDB_CLIENT_DIR`; `DB.useTemporary` in tests). Never reintroduce a
  toolbox-specific store. Read prefs with `ispref` before `getpref`.
- **No dependency on a toolbox.** The package may not name a toolbox, its
  classes or its files (`EphysDataset`, `AppPrefs`, `LabCapture`, `EPsych`,
  `ephys_analysis`...), in code or in comments — a toolbox is reached only
  through **tool hooks**: `Sync.registerTool(name, struct(readSession=,
  copyOfSession=, assignSubject=), TakesUntagged=)` for records about a
  dataset *folder* (`dataset.tool`). A dataset record that names no tool
  (written before records named their tool) is `Bundles.Untagged`: no tool is
  assumed for it, and it is sent only through the one tool per MATLAB that
  registered with `TakesUntagged=true` (the toolbox that wrote such records
  says so itself); with none it waits untouched. Private JSON helpers live in
  `+labclient/private`.
- **A record whose transaction fails for now steps aside.** `Sync.stepsAside`
  (a deadlock, a serialization failure, a statement cancelled -- SQLSTATE
  40P01 / 40001 / 57014) puts it
  back to pending as `waiting: will try again: …`, tried again once another
  record was sent or after `EdgesRetry`, so it holds up none behind it, and
  the connection is kept. A server out of reach (`:Unreachable`), a broken
  connection, `CarasLabDB:transactionInterrupted` (a toolbox's tests of a
  commit whose answer was lost rely on it) or the database starting up
  (57P03) keeps the record's place,
  `DB.lost`, and nothing else is sent. An edges record waits only while an
  end of its edge is not in the database (`Sync.bothEndsThere`); any other
  refusal fails it with the database's reason.
- **The shared-outbox rule.** Two MATLAB processes (of different toolboxes) may
  run over one outbox. A process never claims a record it cannot fully send:
  `Sync.nextIds` skips an event whose tool is not registered here (untouched:
  not claimed, not failed); a record of no dataset needs no hooks. The claim is
  an atomic rename (`Outbox.take`/`claim`); a claim keeps a heartbeat
  (`Sync.beat` during long sends) and `recoverStale` gives back one whose
  MATLAB stopped; the old owner then neither finishes nor beats it
  (`Outbox.owns`: a claim is owned only while its heartbeat file names it).
  `recoverStale` ages a claim with no heartbeat from when it first saw it
  (never by the bundle file's time, which a rename keeps), deletes a stale
  heartbeat before it moves the bundle back (so a new owner's is never
  deleted) and keeps the note's flags. Double sends are harmless by id +
  digest.
- **`Outbox.put`** returns `added|unchanged|replaced`; a record not sent yet
  (pending, held, failed) is replaced through a take (never half old, half
  new; hash jobs dropped), and `labclient:Outbox:Claimed|Sent|Discarded`
  are raised for the rest. `Outbox.update` ignores a capture that was replaced.
- **A record the database would refuse is kept, held, never dropped and never
  thrown back.** `Bundles.problems(b)` is the one judgment (no time, a
  `Detail` field that is not a column of the event's type, a bad analysis
  `status` -- any value given, a number too, as `CarasLabDB.recordEvent`
  judges it -- a husbandry event with no measure, a dataset's
  `recording_start` that is not time text, an output placed under a root
  whose path breaks `Roots.pathProblem`); `Outbox.put` writes such a
  record in `held` with the sentences as the reason and the flag
  `Outbox.NotSendable`, and returns them as its second output. A path the
  record cannot be judged on when it is made (an output not placed under a
  root yet, a files record's outputs, a dataset's folder) is judged by the
  sender with the same `Roots.pathProblem` and the record held, before
  anything of it is sent. A toolbox's
  capture must not fail and its record must not be lost, so `Bundles.event`
  stays permissive and `problems` never throws. Two rules: `problems` judges
  exactly what the send path judges (a husbandry field that
  `Bundles.notMeasured` is not sent, so its name is not looked at) and never
  faults what the database would take; and `Bundles.detailColumns` is a copy
  of `CarasLabDB.recordEventColumns` (the package has no database at hand
  when a record is made), held equal by
  `LabClientTests/theDetailColumnsAreTheOnesRecordEventTakes`. `FakeBackend`
  refuses the same things as `recordEvent`, so a toolbox's tests against the
  fake see them.
- **The interface has a version**: `labclient.Api.Version`, a whole number,
  with `[ok, why] = labclient.Api.atLeast(n)`. Raise it by one, and add a line
  to the list in `Api.m`, in any change that adds something a toolbox can
  call or changes what a call means (one raise per pull request is enough).
  A toolbox states the version it needs where it decides the client is
  usable; a package from before the class (versions 1 and 2) has no
  `labclient.Api`.
- **Records of no dataset** (`Bundles.event(..., SubjectId=)`): sent for that
  subject, no session; an unknown subject holds the record
  (`NeedsSubject`), and `Sync.subjectHolds`/`release` and the subject dialog
  re-target it (rewrite `record.subject_id`, re-seal). Optional bundle members
  (`dataset.tool`, `record.subject_id`) are left out of the JSON while empty,
  so older records and the golden bundle `tests/matlab/testdata/
  bundle_event_v1.json` stay byte-exact; `caraslabdb-bundle/1` stays. A JSON
  detail column (`Bundles.JsonDetail`: `parameters`, `environment`,
  `hardware_config`) travels as `<name>_json` text, sent with
  `CarasLabDB.jsonText`; one given as a value is encoded once, by
  `Bundles.event` (a bundle is decoded and encoded again before it is sent).
- **Copies.** A record whose raw file is byte for byte a file of a recording
  or behavior event already in the database (`Sync.copyOf`) is recorded as a
  copy of that event, whichever toolbox sent it first: every output becomes a
  file of that event and its inputs that event's (an edges record), nothing
  dropped. It is held when that event is not in force (read with
  `ActiveOnly=false`: retracted, or corrected while its files stayed with it;
  a withdrawn event's files stay active rows), or when the subject the record
  is about -- the one it names, or the one its dataset's session, session
  file or folder name gives -- is not that event's.
- **Replacement files**: `Bundles.files(EventId=E, Outputs=items)` with an
  item's `Replaces` registers new bytes at the same path of an event already
  sent and records the old file `replaced` (`Sync.sendFiles`). `Replaces` may
  name any earlier version (EPsych names the first at every save):
  `Sync.replaceFile` follows a version that was replaced since, by its
  `replaced` dispositions, to the one present at the path, and a row that a
  correction superseded since (a correction of the event re-points its files
  to new rows of the same file) to its version in force first
  (`Sync.versionInForce`; a retracted version, or one at another place, is
  noted and left). Whether a file is gone is the file's (`Backend.fileDisposition`,
  `lab.artifact_disposition_latest`), whichever of its rows a disposition was
  recorded against, as the database's policy reads it. Two rules a change
  must keep: a hop is followed only when it happened no later than this
  record's `captured_at` (records can arrive out of order; when the hop is
  later, the file sent late is the one recorded as replaced, never the newer
  bytes by the older), and a time that does not read as a datetime means
  nothing is recorded. `FakeBackend` keeps `occurred_at` and refuses what
  `fn_artifact_disposition_policy` refuses, so the tests hold the sender to
  the database's rules. An EVENT record's output is different:
  `recordEvent`'s `replaces` must name the row present at the path. A files
  record waits only while its event is not in the database: an event
  corrected since gets the files as files of its version in force, a
  retracted one holds the record. A send cut off half way is finished when it
  is sent again (a copy registered before still records what it overwrote).
- **Husbandry** events (`measure`, `weight_g`, `water_ml`, `health_status`)
  go through `Bundles.event`, `Sync`, both backends and `CarasLabDB.recordEvent`.
- `SubjectCache` keeps `lab.subject_current` + the `baseline weight` subject
  variable in a JSON file; `status` never touches the network, `refresh` probes
  first and never throws. Since interface version 8 it also keeps each
  subject's current tags and variable values (`Backend.entityTags` /
  `entityVariables`, read by `refresh` while its budget lasts; when they
  cannot be read the ones in the file stay), given back by `tags` and
  `variables`, each with an as-of time so "none" and "never asked" stay
  apart. `labclient.Tags` is the tag syntax and the filter grammar of
  `design_docs/tagging.md` (§1, §2, §7) for tags held on a computer: pure, no
  vocabulary, so a token nothing carries matches nothing and `unmatched`
  names it. The package only READS tags and variables; they are written
  through `@CarasLabDB` and the GUI.

Tests: `tests/matlab/LabClientTests.m` (`FakeBackend`, temp prefs/vault/folder;
no server, no Database Toolbox). Backend methods are the only seam to
`@CarasLabDB`; keep `Backend`, `CarasBackend` and `FakeBackend` in step.
`tests/matlab/BackendContractTests.m` holds them to it: every test runs twice
(`Kind` `fake` and `real`) with the same lines, sending records with
`labclient.Sync` and reading through the backend, the real kind connecting
as the client connects (`Settings`, the vault's fake, `DB.connect()`, no
`useBackend`) to the scratch database of `LabScratchDb`. It is the only test
of the send path against PostgreSQL. When the two kinds disagree the database
is right: change `FakeBackend` (or the client), never the assertion for one
kind. A test there keeps to itself on the shared scratch database: its own
subject (`makeWorld`), paths under its own key, bytes no other test writes
(equal bytes are, rightly, a copy of the other event's file).

See `examples/carasLabDB_demo.m` for the intended usage flow end-to-end
(connect → reference data → subject/session → recording event → artifact →
analysis event consuming it → retrieval → supersede correction). It's a
walkthrough script, not an automated test, and assumes a reachable database.

## The Python and R clients (`python/`, `r/caraslabdb/`)

Two more clients of the same schema, for the lab's Python and R users. They
add no table, function or privilege. `python/src/caraslabdb/` is a class
`CarasLabDB` assembled from mixins (`_base.py` connection and SQL plumbing,
`_reference.py`, `_events.py`, `_artifacts.py`, `_tags.py`, `_variables.py`,
`_scans.py`; `_values.py` the helpers that need no database, `_rows.py` the
result type). `r/caraslabdb/R/` is an R6 class defined in `client.R`, its
methods added with `CarasLabDB$set(...)` in the other files, which
`DESCRIPTION` lists under `Collate` (a new file goes there). Rules a change
must keep:

- **One surface, three languages.** A public method of `@CarasLabDB` is in
  both clients under its name in `snake_case` with its arguments in
  `snake_case`, the positional ones first and in the MATLAB order.
  `tests/check_clients.py` reads the three sources as text and fails
  otherwise, also when an argument's default or a constructor option
  differs; it counts a Python method only on the class `CarasLabDB` (its
  bases in `client.py`) and an R one only in a `Collate` file (a helper
  also exported in `NAMESPACE`). An intended difference is listed there with
  its reason (`ONLY_MATLAB`, `RENAMED`, `EXTRA`, `DEFAULTS_DIFFER`), never
  left to drift. A method added
  to the MATLAB class is added to both clients in the same change, and the
  reverse. Where MATLAB returns several outputs or a struct, both clients
  return one dict / named list with the same keys in `snake_case`.
- **The SQL is the MATLAB class's.** Port a statement, do not redesign it:
  the same views, the same `ORDER BY` (total, so a limit is stable), the same
  write path (`lab.fn_tag`, `fn_set_variable`, `fn_unset_variable`,
  `fn_define_variable`, `fn_retract`), `starts_with` never `LIKE`, `applies_to`
  as comma-separated text, `mtime_ns` as text.
- **Values are bound, never formatted into SQL.** Python: `_values.bind`
  (psycopg `%s`); R: `binder()` / `bind_value` (`$n`, every parameter sent as
  text with the cast it needs). Identifiers in a statement are the package's
  own; a name that comes from a caller (an override key, a `record_event`
  detail or output key, `clear=`) is checked against the row's columns or a
  fixed list first (`_only_keys` / `only_names`, `check_identifier`), and
  its value is held to the column's kind (`column_value` in both: a column
  ending in `_at` takes a date-time, never text, which the session's zone
  would read; `WHOLE_NUMBER_COLUMNS` take a whole number, which PostgreSQL
  would otherwise round). Text carried from the database (`Text` /
  `as_stored`) passes as it is.
- **Nothing loses digits on the way in.** A float is sent as the shortest
  decimal that reads back as the same double (`Decimal(repr(x))`;
  `number_text`), a whole one as a whole number at any size (`exact_number`;
  `72`, not `72.0`; `2.0**53` not `...992.0`), a timestamp with microseconds
  and its offset (`time_text`
  in R). R's `number_text` writes the digits itself from the double's exact
  expansion (`exact_digits`, never `sprintf`, which is not exact on Windows)
  and decides "reads back" by exact decimal arithmetic (`reads_back`), never
  with `as.numeric()`, which is not correctly rounded and accepts texts
  PostgreSQL reads as the neighbouring double; a text exactly half-way
  between two doubles is never used (the next length is: `1e23` is sent as
  `9.999999999999999e+22`), and a bit64 `integer64` is sent as its own
  digits, also inside JSON. An `add_*` argument with a default (a flag, or a
  choice such as `sex` or `kind`) given as None / NaN / NULL / NA takes that
  default (Python leaves the column out; R uses `flag_or` / `text_or`),
  never an explicit NULL and never a refusal. A Python `datetime` without a zone is refused (`unzonedTime`), also
  in a JSON value, as is a numpy `datetime64`; text
  is not a timestamp argument. JSON is encoded by the clients' own encoders
  (`json_encode`), which keep every digit; `JsonText` / `json_text` send
  text as written. A correction carries columns as the text PostgreSQL
  prints (`_rows_as_text` / `rows_as_text`, values wrapped as `Text` /
  `as_stored`), exactly like `pRowsAsText`.
- **What a read returns.** Python: `Rows` (list of dicts with `columns`),
  uuid as `str`, `numeric` as `Decimal`, jsonb parsed with fractions as
  `Decimal` (loaders registered on the client's cursors only, never on a
  connection it was given). `Rows.to_frame` types each column itself: letting
  pandas infer from an object column passes whole numbers through float64
  when a NULL is among them. R: a data frame, `bigint` as double
  (`bigint = "numeric"`), jsonb as JSON text, driver-specific classes removed
  (`tidy`).
- **Transactions.** Every write of more than one statement runs in
  `_transaction()` (Python, `connection.transaction()`) or
  `private$transact()` (R, `BEGIN` / `COMMIT`, rollback on any exit). A
  connection handed to the client must be in autocommit mode (Python) or
  outside a transaction (R); the client refuses otherwise rather than commit
  somebody else's work, and while the owner has a transaction open a write
  of several statements is refused (`transactionInProgress`), never made a
  savepoint of it (Python: the connection is not idle and the client is not
  inside its own `_transaction`). R finds out with a setting made local to the
  transaction (`foreign_transaction`): `transaction_timestamp() <>
  statement_timestamp()` is true for every prepared statement and must not
  come back.
- **R values may carry names.** `digests["run1"]` is not `identical()` to
  the same text without a name: compare text with `same_text`, and let the
  typed-argument helpers (`as_text`, `check_uuid`) drop names. An empty
  `list()` given for a JSON column is `{}`, not "not given" (`is_provided`,
  `bind_value`), as an empty dict is in Python. A `TRUE` / `FALSE` argument
  given as `NULL` or `NA` takes its default (`flag_or`): `isTRUE(x)` makes
  `NA` FALSE, which is the default only where the default is `FALSE` (it
  would make `active_only = NA` read the full history).
- **R evaluates arguments lazily.** `private$send` forces the SQL text before
  it looks at the parameters, because a caller may build the text while
  binding them; keep that, and prefer building the text into a variable
  before the call.
- **A refused statement must leave nothing open.** With RPostgres a
  statement with parameters is prepared and then bound (`private$send`);
  binding executes it, and when the database refuses it there the result
  object is cleared before the error is passed on. Without that the next
  statement on the connection warns "Closing open result set, cancelling
  previous query". Every statement goes through `private$fetch` /
  `private$run`, never straight to DBI.
- **Errors.** What a client refuses itself carries the MATLAB identifier
  without the `CarasLabDB:` prefix (`CarasLabDBError.identifier`; an R
  condition of class `CarasLabDB_<identifier>`). A database error is never
  wrapped or caught and continued.
- **The R driver.** The client is written against DBI and supports RPostgres
  (CI). Its tests can also run through a connection opened by RPostgreSQL
  (`CARASLABDB_TEST_DRIVER=RPostgreSQL`), which is how they are run on a
  computer that has only the Ubuntu packages; that driver cannot bind NULL
  and does not refuse several commands in one text, so nothing may depend on
  it. This repository's development container has no access to CRAN.

Tests: `python/tests` (pytest) and `r/caraslabdb/tests/testthat` (testthat;
`tests/run_r_client_tests.R` runs them against the installed package). In
both, the tests of values need no database and the rest need
`CARASLABDB_TEST_DB`, a scratch database with `schema.sql` and `grants.sql`,
as a superuser; they commit their rows under random names. Assertions about
what was stored read it back as text in SQL (`weight_g::text`), not through
the client. `examples/caraslabdb_demo.py` and `examples/caraslabdb_demo.R`
are the walkthroughs, and each suite runs its own.

## MATLAB coding conventions (enforced, not optional)

- Target **MATLAB R2024b or later** (developed on R2025a; the database-free code and GUI were checked on R2024b).
- Parse all function inputs with the `arguments` block syntax (Name=Value
  style throughout this codebase).
- `arguments` default values are validated eagerly (R2024b and later), so
  `double {mustBeInteger} = NaN` fails even when the argument is omitted —
  use `double {mustBeInteger, mustBeScalarOrEmpty} = []` for optional
  integer scalars (see `NChannels` in multiple files for the pattern).
- Split large methods into their own file under `@CarasLabDB/`, signature
  declared in `CarasLabDB.m`'s `methods` block — do not grow
  `CarasLabDB.m` itself with large method bodies.
- Any official MathWorks toolbox may be assumed available (this project
  relies on Database Toolbox).
- Use `getpref` and `setpref` to store user-specific configuration for all GUIs.
- All GUIs should be efficient and intuitive --- avoid unnecessary clicks.
- All GUIs should include keyboard shortcuts for common actions (e.g., Ctrl+S to save), including Ctrl+? to display a help dialog with the current keyboard shortcuts. Use similar keyboard shortcuts across all GUIs for consistency.
- Use `uidatepicker​` entry fields in the Matlab GUI.

## Running things

CI (`.github/workflows/tests.yml`) runs on PostgreSQL 14, 15, 16 and 17. It
applies the schema, runs `tests/schema_test.sql` and, on a database of its
own, `tests/check_schema_concurrency.py` (two writers at once: the policy
triggers' locks), applies `grants.sql` twice
and runs `tests/roles_test.sql` (as members of `lab_rw` / `lab_ro`), runs the
migration check and its self-test (`tests/check_migrations.py`; the checkout
has the full history) and the drift check end to end
(`tests/check_schema_drift.py`), runs the
artifact verifier end to end
(`tests/check_verify_artifacts.py`), backs up `lab_test`, checks the set,
checks that a dump cut short fails `--check` and restores it with
`--no-roles` (`tests/check_backup_restore.py`, through the service
container's own programs with `--pg-exec`, and with the runner's where they
are the server's version), runs the point-in-time recovery drill once, with
the runner's own PostgreSQL programs (`tests/check_pitr.py`), runs the NAS
importer's parsing check (`tests/check_nas_import_parsing.py`, no database) and its `run`, `check`,
`scan` and `apply` end to end against its own database
(`tests/check_import_nas_files.py`, as the superuser: it creates throw-away
roles and backdates its own run rows), runs `lab_data.sql` and checks the JSON
shape, checks that the live dashboard page is up to date with its generator,
runs the forms server end to end against its own database
(`tests/check_forms_server.py`, as the superuser: it creates throw-away
logins), runs the MCP server's pytest suite (a skipped test fails the
step), checks that the three clients
have the same methods (`tests/check_clients.py`, text only) and runs the
Python client's tests against its own database (`python/tests`; a skipped
test fails the step). The `r-client` job installs `r/caraslabdb` with
RPostgres and runs its tests against a PostgreSQL 16 service
(`tests/run_r_client_tests.R`, which fails on a failed or skipped test and
on a warning no test expects). The `forms-page` job drives the forms page in
a headless browser (`tests/check_forms_page.py`, Playwright's Chromium)
against a PostgreSQL 16 service. The
`matlab` job runs
`tests/matlab/` in MATLAB R2024b, R2025a and the latest release on Linux
(`matlab-actions`, free for a public repository) against a PostgreSQL
service, under Xvfb for the GUI tests; `tests/run_matlab_tests.m` is its
entry point and fails the job if a test fails or a database test did not
run. It does not run on Windows. A separate job parses every MATLAB file
with GNU Octave (`tests/check_matlab_syntax.py`), which is a syntax check and
nothing more -- Octave cannot run this code. The `consumers` job clones the
toolboxes that record through `+labclient` (epsych2, ephys_analysis; their
default branches) and runs `tests/check_consumers.py` on them: every
`labclient.` reference in their code must name a class or function of the
package, a member usable from outside its class (Static method, Constant
property, public) and only `Name=Value` options the method declares. It reads
text; a method called on an object the package returned is beyond it. A red
`consumers` job on a change here means the change breaks a toolbox (or a
toolbox already calls what is not here): fix the call's target or coordinate
the toolbox, do not loosen the check. There is no package.json. Practical ways
to exercise the code:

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
- **Backup / restore**: as a PostgreSQL superuser, `python
  tools/backup_lab.py -d lab <dir>` (`--check 26` to test freshness,
  `--copy-to <dir>` for a second copy), then `python tools/restore_lab.py
  <dir>/lab_<stamp>.dump lab_restored` (never overwrites; exit 0 when the row
  counts match the manifest). End to end: `PGDATABASE=<scratch db with
  schema.sql and grants.sql> python tests/check_backup_restore.py
  [--pg-exec CMD]` as a superuser (needs psycopg; commits two `lab.project`
  rows; prints `check_backup_restore: OK`).
- **Point-in-time recovery**: `python tests/check_pitr.py [--pg-bin DIR]`
  as an account that is not root, with the PostgreSQL server programs
  installed (`initdb`, `pg_ctl`, `pg_basebackup`, `pg_verifybackup`, ...);
  it builds its own clusters on free ports and uses no `PG*` variable
  (prints `check_pitr: OK`). The tool: `python tools/pitr_lab.py
  init-archive | archive-wal | restore-wal | base-backup | check |
  prepare-restore` (its docstring; deployment-windows.md §4.5, §5.1).
- **Migrations and drift**: as a superuser, `python tests/check_migrations.py`
  (prints `check_migrations: OK (...)`; before launch it reads files only),
  `python tests/check_migrations.py --self-test` and `python
  tests/check_schema_drift.py [--pg-exec CMD]` (they create and drop their
  own databases; the last also throw-away roles). The tool: `python
  tools/check_schema_drift.py -d lab [--expected-grants F] [--report-dir D]
  [--status-dir D]` as `postgres`, or the schema owner given `CREATEDB` (not
  on PostgreSQL 14).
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
  from the `PG*` environment), and `check [--root ...] [--log-file F]`.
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
- **MCP server**: `cd mcp-server && pip install -e .[test] && python -m pytest
  tests` (set `CARASLABDB_TEST_DB` to a scratch database to include the
  integration tests)
- **Python client**: `pip install -e "python[test]"`, then `python
  tests/check_clients.py` (prints `check_clients: OK`) and, on a database of
  its own with `schema.sql` and `grants.sql`, as a superuser,
  `CARASLABDB_TEST_DB=lab_pyclient python -m pytest python/tests` (it commits
  rows and creates a throw-away login). `python examples/caraslabdb_demo.py`
  walks through the main paths against the `PG*` database.
- **R client**: `R CMD INSTALL r/caraslabdb` (needs DBI, RPostgres, R6,
  jsonlite, digest), then `CARASLABDB_TEST_DB=lab_rclient Rscript
  tests/run_r_client_tests.R` on a database of its own, as a superuser
  (prints `run_r_client_tests: OK`).
- **MATLAB tests**: `runtests("tests/matlab")` — `TagTests` (tags,
  corrections, transactions, the demo script), `VariableTests` (variables,
  retraction, husbandry batch, file registration), `ScanDirectoryTests` (the
  scan-directory methods and the database's refusals), `ProtocolTests` (the
  colony and protocol methods) and `TagGuiTests` (the
  app's browse filters, tag editor, variables editor and scan-directories
  dialog, driven with `matlab.uitest`). The shared fixture `tests/matlab/LabScratchDb.m`
  creates and drops a scratch `lab_mtest` database; it is opt-in through
  `CARASLABDB_MTEST_ADMIN` (see its help), and without it only the
  database-free tests run. `LabClientTests` tests the shared client (`+labclient`) against its own `FakeBackend`, needing no database; `BackendContractTests` runs one set of assertions against that fake and, when the scratch database is there, against `labclient.CarasBackend`. `RecordingConnection` is the fake connection of
  the database-free tests. The GUI tests drive modal windows from a timer
  callback, where `matlab.uitest` does not wait for the app: steps there use
  `typeIn`/`pressOn`/`chooseIn`/`dismissAlert`, not the plain gestures. See
  `design_docs/testing-locally.md` §2.7. On Windows run them with
  `tests\Run-MatlabTests.ps1 [-Admin <login>] [Class[/methodPattern] ...]`:
  MATLAB then runs on a desktop that is never shown (`-Visible` to watch),
  with its own preferences folder, a log, a timeout, and exit 3 with an
  `ACTION NEEDED` block if a dialog waits for a person. A window a test
  opens from inside a modal window's callback cannot be driven (the gesture
  never returns), which is why the project editor edits people and links in
  the window itself instead of in a form of their own.
- **MATLAB class**: add the repo root to the MATLAB path (so `@CarasLabDB` is
  visible as a class folder), then adapt `examples/carasLabDB_demo.m` — it
  needs a real reachable Postgres instance with the schema applied.
- **Web dashboard**: static file server, e.g. `python -m http.server 8777
  --directory web` (already configured as the `lab-web` launch config in
  `.claude/launch.json`), then open `http://localhost:8777/lab-dashboard.html`.
  It renders entirely from in-page synthetic data — no server-side changes
  are needed to iterate on it.

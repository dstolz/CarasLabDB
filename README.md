<p align="center">
  <img src="docs/assets/logo.svg" alt="CarasLabDB" width="560">
</p>

# CarasLabDB

> **This repository is the server, and it is never a dependency.** Never add
> it as a git submodule, never put it on a path, never copy it, and never look
> for it beside a program. A program (ephys_analysis, epsych2, MABR, ...) uses
> [CarasLabDB-client](https://github.com/dstolz/CarasLabDB-client) as a git
> submodule (its `INTEGRATING.md` says how). To connect a program to the
> database, work in that program's repository and in CarasLabDB-client, not
> here; a schema change the clients must follow is a separate pull request
> there. The MATLAB app is [CarasLabDB-app](https://github.com/dstolz/CarasLabDB-app).

A metadata and provenance system for the Caras Lab's extracellular
electrophysiology data. It records **what happened** in the lab — births,
surgeries, recordings, behavior, analyses — as an append-only event log, and
treats the files on the NAS as *artifacts* produced by those events. The raw and
derived data are never the source of truth about an experiment; the event log
is.

Guides for lab members and for whoever runs the server are in the
[wiki](https://github.com/dstolz/CarasLabDB/wiki); its pages are the files of
`wiki/` in this repository.

## Why an event log instead of files?

- **Provenance.** Every derived file traces back through the analysis that
  produced it, its inputs, and the recording and subject it came from — a
  walkable directed acyclic graph (`event → artifact → analysis → artifact`).
- **Reproducibility.** Analysis events carry the pipeline name, code version,
  parameters, and input artifacts needed to rerun them.
- **Auditability.** Events are immutable. `UPDATE`/`DELETE` are blocked by
  database triggers; mistakes are corrected by appending a *superseding* event
  that points at the row it replaces, and a row entered in error is
  *retracted* (withdrawn with a reason) rather than deleted. History is
  retained; queries filter to the active version. The database records which
  login wrote every row.

A file being renamed, moved, or re-derived does not change what happened in the
lab. Separating the two makes provenance tractable and makes reruns a matter of
reading an analysis event rather than reverse-engineering a folder.

## Components

| Component | Role |
|---|---|
| `design_docs/schema.sql` | Canonical PostgreSQL 14+ DDL (schema `lab`) — the single source of truth for the data model |
| `web/lab-dashboard.html` | Standalone HTML/JS dashboard visualizing the data model with seeded synthetic data (no backend) |
| `web/live/` | Live version of the dashboard: same UI, backed by the real database through a small `/api/data` server |
| `web/forms/` | Browser data entry: build named, reusable form templates and fill them in for one session of one subject, under each member's own login; a CSV file per subject per project is kept up to date |
| `mcp-server/` | **Read-only** Model Context Protocol server exposing typed `get*` query tools over the `lab` schema to an LLM agent |
| `tools/` | Python scripts: `backup_lab.py` / `restore_lab.py` (backup and restore of the database and its roles), `verify_artifacts.py` (checks the files on the NAS against their checksums) and `import_nas_files.py` (searches the NAS directories the administrator lists in the database and registers the files it has not seen; holds everything uncertain for a person; `scan` and `apply` write what needs a correction, after a person has read a plan), and, for the transition only, `sync_master_log.py` (copies the lab's master log, a Google Sheet, into the database, one way) |

## The data model

The schema is built around an **append-only event log**:

- **`event`** is a base table. Each of the 9 event types — `birth`, `surgery`,
  `recording`, `behavior`, `husbandry`, `endpoint`, `histology`, `analysis`,
  `observation` (an entry made on a form) —
  has its own detail table (class-table inheritance). Type correctness is
  enforced declaratively with `UNIQUE(event_id, event_type)` plus a composite
  foreign key on each detail table.
- **`artifact`** rows are files on the NAS (relative path + checksum), each
  pointing at the `event` that produced it. **`event_input`** records which
  artifacts an event consumed. Together they form the provenance DAG, walkable
  via the recursive `fn_artifact_lineage(artifact_id, 'up'|'down')` function.
- **Immutability** is enforced by triggers on `event`, every `*_event` detail
  table, `artifact`, `event_input`, `tag_assignment`, `variable_value`,
  `retraction` and the audit logs. Corrections use a `supersedes` link; a row
  entered in error is withdrawn with `lab.fn_retract` and stays in the
  database; the `event_active` / `artifact_active` views filter to current
  rows (neither superseded nor retracted). The descriptive tables (`subject`,
  `session`, the project and reference tables, the tag vocabulary, the
  variable definitions) are edited in place, and every edit is kept in
  `lab.row_history`.
- **Attribution.** Every lab member connects with their own database login.
  The database stamps that login on every event, artifact, verification,
  tag, variable value and retraction it stores, and `lab.person.db_login`
  maps the login to a person (`lab.fn_current_person()`).
- Every event carries two timestamps: `occurred_at` (when it happened) and
  `recorded_at` (when the row was inserted) — they routinely differ.
- **Tags** — hashtag-style `namespace:value` labels (`stage:raw`, `cohort:a`,
  `qc:fail`; a bare `auditory_cortex` is `tag:auditory_cortex`) on events,
  artifacts, subjects, sessions and projects. Each namespace carries a policy
  (mutable or permanent, one value or many, open or closed vocabulary). Tag
  assignments are an append-only log written through `lab.fn_tag`; current tags
  are a view. See `design_docs/tagging.md`.
- **Variables** — user-defined named values (`probe depth` = 1200 um on a
  session, `housing` = `pair` on an animal) with units and full history,
  written through `lab.fn_set_variable`; `lab.variable_current` holds the
  latest values, and a correction carries them forward automatically. See
  `design_docs/variables.md`.
- **Forms** — named, reusable data-entry templates (`form`, immutable
  versions in `form_version`) put to use for a subject in a project
  (`subject_form`). Each entry is an `observation` event whose values are
  variables on the event, stored exactly as typed. See
  `design_docs/forms.md`.
- **Directory searches** — the list of NAS directories a scheduled tool
  searches for files it has not seen and how often (`scan_directory`), its
  run log (`scan_run`, `scan_run_result`) and its memory of each file
  (`scan_file`). The list is edited by the administrator; an unattended run
  only adds, and holds what it is unsure of. What needs a correction is
  written only after a person has read a plan. See
  `design_docs/nas-import.md`.

Read `design_docs/overview.md` first for the conceptual model, then
`design_docs/database-design.md` for the table-by-table rationale.

## The clients and the app

The clients (MATLAB, Python and R) and the MATLAB desktop app are not in this
repository: they are
[CarasLabDB-client](https://github.com/dstolz/CarasLabDB-client) and
CarasLabDB-app. What they rely on here is the schema's functions and views
(`CLAUDE.md` lists them) and the schema version, which a client checks when it
connects. A client records an event with its files through one function,
`lab.fn_record_event`, which is idempotent by the caller's event id and digest
(`CLAUDE.md`, "Recording an event"), so a program that records work while the
server is out of reach can send the same record again.

## Getting started

**Apply the schema and privileges** (for a quick local trial; a real
deployment applies both as a dedicated non-superuser owner role and gives
every member their own login, see `design_docs/deployment-windows.md`):

```sh
createdb lab && psql -X -v ON_ERROR_STOP=1 -d lab -f design_docs/schema.sql
psql -X -v ON_ERROR_STOP=1 -d lab -f design_docs/grants.sql
```

What happens at launch is listed in [LAUNCH.md](LAUNCH.md).

The schema is at version 1: the database has not been launched yet, and
changes are made in `schema.sql` directly. From launch on, an existing
database is upgraded by applying the scripts in `design_docs/migrations/` in
order, as the owner, after a backup (`tools/backup_lab.py`). The pre-launch
upgrade scripts are kept, untested, in `design_docs/migrations/pre-launch/`.

**Run the tests:** `tests/schema_test.sql` checks the schema's constraints and
triggers against a freshly loaded database, `tests/roles_test.sql` what
members of `lab_rw` and `lab_ro` may do (run as a superuser after
`grants.sql`), `tests/check_verify_artifacts.py` the
file verifier, `tests/check_lab_data.py` the live dashboard's export,
`tests/check_forms_server.py` the forms server and its CSV files,
`tests/check_forms_page.py` the forms page in a headless browser (it needs
Playwright),
`tests/check_nas_import_parsing.py` (no database) and
`tests/check_import_nas_files.py` (`run`, `check`, `scan` and `apply` end to
end) the NAS importer, `tests/check_master_log_sync.py` the sync of the master
log, and
`mcp-server/tests/` the MCP server. CI runs them on PostgreSQL 14, 15, 16
and 17 (`.github/workflows/tests.yml`). The clients' and the app's tests are
in their own repositories.

```sh
psql -X -v ON_ERROR_STOP=1 -d lab_test -f tests/schema_test.sql
psql -X -v ON_ERROR_STOP=1 -d lab_test -f tests/roles_test.sql
cd mcp-server && pip install -e .[test] && CARASLABDB_TEST_DB=lab_test python -m pytest tests
```

**Use the database from MATLAB, Python or R:** through
[CarasLabDB-client](https://github.com/dstolz/CarasLabDB-client) (install
instructions and examples there), never by SQL of your own.

**View the dashboard (synthetic):** serve the `web/` directory statically and
open `lab-dashboard.html`. It renders entirely from in-page synthetic data — no
backend required. Its charts load Chart.js from a CDN; without network access
the page shows a notice in their place and everything else still works.

```sh
python -m http.server 8777 --directory web
# then open http://localhost:8777/lab-dashboard.html
```

**View the dashboard (live):** the same UI backed by the real database. With the
schema applied to database `lab`, run the bundled server as a login that
inherits `lab_ro` and open the page it prints. It has no authentication: in
production it stays bound to 127.0.0.1 behind a reverse proxy that provides
HTTPS and login. See `web/live/README.md` for connection settings and details.

```sh
PGDATABASE=lab PGUSER=lab_dashboard python web/live/server.py --port 8778
# then open http://127.0.0.1:8778/
```

**Enter session data in the browser:** `web/forms/server.py` serves a page
for building form templates and filling them in for one session of one
subject. Members sign in with their own database login; every entry goes to
the database, and the server keeps one CSV file per subject per project under
`--csv-root`. In production it stays bound to 127.0.0.1 behind the HTTPS
proxy. See `design_docs/forms.md`.

```sh
PGDATABASE=lab python web/forms/server.py --csv-root /srv/lab-forms
# then open http://127.0.0.1:8779/ (add --insecure-cookie to test over plain http)
```

**Back up and check:** `tools/backup_lab.py` backs up the database and its
roles (run as a PostgreSQL superuser; `--check HOURS` for monitoring),
`tools/restore_lab.py` restores a backup into a new database and checks it
against the backup's manifest, and `tools/verify_artifacts.py` checks the
files on the NAS against their checksums. `SELECT * FROM
lab.fn_check_integrity();` lists anything that needs attention. The
deployment guides schedule all four.

**Register the files already on the NAS:** the administrator lists the NAS
directories to search, and how often, in `lab.scan_directory` (or in the
MATLAB app's (CarasLabDB-app) "Scan directories…" dialog, Ctrl+Shift+D). `tools/import_nas_files.py
run`, scheduled every 15 minutes as the `lab_scanner` login, searches the
directories that are due, reads only files it has not seen, and registers a
session, an event and an artifact per file when a group of files has been
seen unchanged long enough; everything uncertain is held and reported.
`import_nas_files.py check` is its monitor. A new directory starts in
`report` mode, which registers nothing. Some of what `run` holds (a
correction, a changed file, part of a copy) is written by hand: `scan` reads
the directories and writes a plan, a person reads it, and `apply` writes
exactly that plan (and refuses a group that is no longer as the scan found
it). See `design_docs/nas-import.md`.

**While the lab still keeps its master log in a Google Sheet:**
`tools/sync_master_log.py sync`, scheduled daily, reads the Sheet (read-only, as a
service account) and brings the colony in the database in line with it: it adds
what is new, changes only values it wrote itself, by the correction paths that
keep the old value, and reports every other difference. `verify` compares the two
cell by cell for the cut-over. It writes only while `lab.colony_entry` says
`master_log`, during which the database refuses members' own colony entries. See
`design_docs/master-log-sync.md`.

**Query the schema from an LLM agent:** `mcp-server/` is a **read-only** MCP
server that exposes typed `get*` tools (subjects, sessions, events, artifacts,
lineage, tags, variables) over the `lab` schema — no insert, update or supersede surface, and no
tool takes a table name or raw SQL. It connects as a login that inherits
`lab_ro` (`lab_mcp` below). Install it and register it with your own MCP
client; see `mcp-server/README.md` and `design_docs/mcp-server.md`.

```sh
cd mcp-server && pip install -e .
claude mcp add caraslabdb -e PGDATABASE=lab -e PGUSER=lab_mcp -- python -m caraslabdb_mcp.server
```

See `design_docs/deployment-requirements.md` for the server-side requirements
summary written for IT staff (plus the deployment-related design concerns),
`design_docs/testing-locally.md` for a full local-testing guide,
`design_docs/performance-estimates.md` for measured growth and performance
at light to heavy daily use,
`design_docs/mcp-server.md` for the MCP server's design and setup,
`design_docs/deployment-windows.md` for the lab's production deployment (a
MECM-managed Windows 11 server: roles, TLS, the dashboard behind a reverse
proxy, scheduled backups and checks, restore and upgrade runbooks), and
`design_docs/deployment-linux.md` / `design_docs/deployment-synology.md` for
the Linux and Synology alternatives.

## Repository layout

```
design_docs/         Schema DDL and design documentation
  schema.sql           Canonical PostgreSQL DDL (schema `lab`), latest version
  grants.sql           Roles and privileges (lab_rw, lab_ro)
  migrations/          Upgrade scripts for existing databases (from launch;
                       pre-launch/ holds the archived pre-launch ones)
  overview.md          Conceptual model — read this first
  database-design.md   Table-by-table rationale
  tagging.md           Tags: syntax, policy flags, filters, corrections
  variables.md         User-defined variables: names, units, history, queries
  forms.md             Browser forms: templates, entries, CSV files, outbox
  nas-import.md        NAS import: the list of directories, the schedule, held files
  testing-locally.md   Local testing guide
  mcp-server.md        Read-only MCP server: design and setup
  deployment-requirements.md   Server-side requirements summary for IT
  deployment-windows.md        Production deployment (Windows 11, MECM-managed)
  deployment-linux.md
  deployment-synology.md
web/                 Standalone dashboard (synthetic data)
  live/                Live dashboard: /api/data server + query
  forms/               Forms: server, page and per-subject CSV export
mcp-server/          Read-only MCP server (Python): typed query tools for LLM agents
tools/               Backup, restore, file verification and NAS import (Python)
tests/               Schema and role assertions (psql), tool checks (Python)
wiki/                The pages of the GitHub wiki, published from here
                     (.github/workflows/wiki.yml), and the map of help topics
VERSION              The code version of this repository (below)
CLAUDE.md            Repo conventions for Claude Code / coding agents
```

## Version

The code version is in [VERSION](VERSION): the last two digits of the year
and a capital letter, **27A** first, then 27B, and 28A the first of 2028
(`python tools/code_version.py` checks every place that states it; the
servers print it at startup and with `--version`). CarasLabDB-client and
CarasLabDB-app use the same scheme. It is not the schema version of the
database (`lab.schema_version`).

## License

BSD 3-Clause; see [LICENSE](LICENSE).

The software is provided as is, without warranty of any kind. The authors
accept no liability for its use, including for loss of data, and offer no
support, maintenance or updates. Their names may not be used to endorse or
promote anything derived from it.

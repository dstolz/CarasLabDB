<p align="center">
  <img src="docs/assets/logo.svg" alt="CarasLabDB" width="560">
</p>

# CarasLabDB

A metadata and provenance system for the Caras Lab's extracellular
electrophysiology data. It records **what happened** in the lab — births,
surgeries, recordings, behavior, analyses — as an append-only event log, and
treats the files on the NAS as *artifacts* produced by those events. The raw and
derived data are never the source of truth about an experiment; the event log
is.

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
| `@CarasLabDB/` | MATLAB class wrapping the database with typed insert/retrieve helpers for every table |
| `python/` | Python client (package `caraslabdb`): the MATLAB class's methods under `snake_case` names, over psycopg 3 |
| `r/caraslabdb/` | R client (package `caraslabdb`, an R6 class): the same methods and arguments as the Python client, over DBI and RPostgres |
| `+labclient/` | The shared MATLAB **client** every lab toolbox (ephys_analysis, EPsych) records through when the database may be out of reach: settings, vault password, storage roots, outbox, sender, lamp, Database window, subject cache |
| `@CarasLabDBApp/` | MATLAB GUI (programmatic `uifigure` app) for interactive metadata entry and browsing |
| `web/lab-dashboard.html` | Standalone HTML/JS dashboard visualizing the data model with seeded synthetic data (no backend) |
| `web/live/` | Live version of the dashboard: same UI, backed by the real database through a small `/api/data` server |
| `web/forms/` | Browser data entry: build named, reusable form templates and fill them in for one session of one subject, under each member's own login; a CSV file per subject per project is kept up to date |
| `mcp-server/` | **Read-only** Model Context Protocol server exposing typed `get*` query tools over the `lab` schema to an LLM agent |
| `tools/` | Python scripts: `backup_lab.py` / `restore_lab.py` (backup and restore of the database and its roles), `verify_artifacts.py` (checks the files on the NAS against their checksums) and `import_nas_files.py` (searches the NAS directories the administrator lists in the database and registers the files it has not seen; holds everything uncertain for a person; `scan` and `apply` write what needs a correction, after a person has read a plan) |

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

## The MATLAB interface

`@CarasLabDB` is a thin, opinionated wrapper over the schema:

- Connects via the **native `postgresql()`** Database Toolbox interface — no
  ODBC DSN or JDBC `.jar` configuration required.
- Resolves a **"current person"** at construction (from the login's
  `lab.person.db_login`, or `PersonEmail=` etc.) and auto-populates the
  `created_by` / `recorded_by` provenance columns on inserts. A database at a
  schema version the class was not written for is an error unless
  `AllowSchemaMismatch=true`.
- Read helpers default to the `*_active` views; set `UseActiveViews=false`
  globally or `ActiveOnly=false` per call to see full history.
- `supersedeEvent` / `supersedeArtifact` implement the correction workflow:
  carry every column of the old row forward exactly as stored except explicit
  overrides, set `supersedes`, insert as new. `supersedeEvent` also carries
  the event's inputs over and re-points the files it produced at the
  correction, in the same transaction, and copy the tags across.
  `retractEvent` / `retractArtifact` withdraw a row entered in error.
- `setTag` / `addTag` / `removeTag` label rows, `findByTags` and the `Tags=` /
  `AnyTags=` / `NotTags=` options on the `get*` methods filter by them.
- `setVariable` / `getVariables` / `getVariableValues` / `unsetVariable` set
  and read variables; `checkIntegrity()` returns the database's integrity
  report; `addHusbandryBatch` enters a day's weigh-ins in one transaction;
  `addArtifactFromFile` registers a file, computing its size and SHA-256.
- `getScanDirectories` / `getScanRuns` / `getScanFiles` read the list of NAS
  directories searched for new files, its runs and its memory of each file;
  `addScanDirectory` / `updateScanDirectory` edit the list, for the schema
  owner or a login granted that (`canEditScanDirectories`).

```matlab
db  = CarasLabDB(Username="jdoe", Password=secret, ...   % your own login
                 Server="nas-main.lab", DatabaseName="lab", ...
                 PersonEmail="dstolz@umd.edu");

% Every subject belongs to a project, so create (or look up) one first.
pid = db.addProject(Name="Gerbil AC plasticity");

db.addSubject(SubjectId="G-0421", ProjectId=pid, ...
                    SpeciesCode="meriones_unguiculatus", Sex="M");
sid = db.addSession(SubjectId="G-0421", Label="2026-07-02_pen1", ...
                    StorageRootId=1, RelativePath="G-0421/2026-07-02_pen1");
eid = db.addRecordingEvent(SubjectId="G-0421", SessionId=sid, ...
                    OccurredAt=datetime("now","TimeZone","local"), ...
                    AcquisitionSystemCode="intan_rhx", SampleRateHz=30000, ...
                    NChannels=64, DurationS=1800);

% Checksums are stored as hex of the declared algorithm's exact width
% (sha256/blake3 = 64 chars, md5 = 32) and normalised to lower case; the
% database rejects anything else, so a placeholder value will not insert.
sha = "96856fa7376e06ee8614e194b4ca38a6372e1f7a32861a99b0ab10e680391bd7";
aid = db.addArtifact(ProducedByEventId=eid, StorageRootId=1, ...
                    RelativePath="G-0421/2026-07-02_pen1/raw.dat", ...
                    Checksum=sha, Role="raw", Format="dat", SizeBytes=1.2e10);
T   = db.getArtifacts(SubjectId="G-0421");
L   = db.artifactLineage(aid, Direction="up");
```

The GUI (`@CarasLabDBApp`) is a `uifigure` front end over the same class: search
and browse projects, subjects, sessions, events and artifacts (including by tag, e.g.
`stage:raw -qc:fail`); add and correct events; add a project and edit its
details (protocol IDs, description, notes), who works on it and its links to
documents and logs (Ctrl+Shift+P, or Edit on the Projects tab); edit a row's tags (Ctrl+T) and
variables (Ctrl+L); retract a row (Ctrl+Delete); record that a file was replaced,
moved or deleted (Ctrl+Shift+F); check whether a selected file is where it is
recorded and, when it is missing, find it by its contents and update its recorded
location after a confirmation (Locate file…, Ctrl+O: a NAS that is not connected
or a folder that cannot be read is said as such, never as "missing"); enter the day's husbandry
for all animals in one grid (Ctrl+H); show the integrity report (Ctrl+I), where
missing files can be looked for in the same way (Find files…, Ctrl+F); see and, for the owner,
edit the NAS directories searched for new files, with their held files
(Scan directories…, Ctrl+Shift+D); run
vetted read-only custom SQL. Ctrl+? lists the shortcuts. Because the schema is append-only, "editing" an
event creates a superseding correction rather than mutating in place.

**Requirements:** MATLAB R2024b or later with the Database Toolbox.

### The shared client (`+labclient`)

A toolbox that records work while the server may be switched off or out of
reach (the lab's ephys pipeline, the EPsych behavior rig) must never wait for
the database and never fail because of it. `+labclient`, beside `@CarasLabDB`
at the repository root, is the one client they share, so a computer is set up
**once**, whichever toolbox records:

| | |
|---|---|
| `labclient.Settings`, `Secrets`, `Roots`, `Prefs` | one settings struct (MATLAB preference group `CarasLabDBClient`), the password in MATLAB's vault, the map of storage roots to folders on this computer |
| `labclient.DB` | the connection and its state (`off`, `connected`, `offline`, `attention`), probed with a bounded timeout first; never an error |
| `labclient.Bundles`, `Outbox`, `Hasher` | what is recorded, as `caraslabdb-bundle/1` files in `%LOCALAPPDATA%\caraslabdb\client\outbox`, SHA-256 taken in or out of process |
| `labclient.Sync` | sends the outbox when the server answers (a timer, `flush`), once each: the database keeps every record's id and digest |
| `labclient.Panel`, `Lamp`, `SubjectAssignDialog` | the Database window, the status-bar lamp, the window for a subject the database does not have |
| `labclient.SubjectCache` | what the database last said about each subject (endpointed, last and baseline weight), read from a file with no network |
| `labclient.Backend` / `CarasBackend` / `FakeBackend` | the one seam to `@CarasLabDB`, and an in-memory database for tests |
| `labclient.Api` | the version of the package's interface, for a toolbox to require the one it needs |

Events of type `analysis`, `recording`, `behavior` and `husbandry` (weights,
water; `@CarasLabDB/recordEvent`) can be recorded. Things a caller needs to know:

- **Records of no dataset name their subject**: `labclient.Bundles.event(...,
  SubjectId="G-0421")` is sent for that subject with no session; a subject the
  database does not have holds the record until a person creates it or
  assigns another (`Sync.subjectHolds`, `Sync.release`, the subject window).
- **Tools and hooks.** A record about a dataset *folder* needs the toolbox
  that made it for reading and writing the folder's session file. A toolbox
  registers three function handles once (`labclient.Sync.registerTool(name,
  struct(readSession=, copyOfSession=, assignSubject=))`); its records say
  `dataset.tool`. The package knows no toolbox by name: a dataset record that
  names no tool (written before records named their tool) is sent only through
  the tool that registered with `TakesUntagged=true`, and waits untouched
  while none has. **The shared-outbox rule:** several MATLABs may run over one
  outbox; a process never claims a record it cannot fully send, so a record
  whose tool is not registered in this MATLAB is left untouched for one that
  has it. Records of no dataset need no hooks: any process sends them.
- **Replacing an unsent record.** `Outbox.put` of an id that is already there
  and not sent (to send, held, failed) replaces it (`"replaced"`); one being
  sent, sent or discarded raises `labclient:Outbox:Claimed`, `:Sent`,
  `:Discarded` (a sent record is corrected by a new event that supersedes it).
- **A record the database would refuse is kept, held.** `Outbox.put` asks
  `labclient.Bundles.problems(b)` what cannot be recorded: no time it
  happened, a `Detail` field that is not a column of that type of event, an
  analysis `status` that is none of the three, a husbandry event with no
  measure, a dataset's `recording_start` that is not time text. Such a
  record is written all the same, in `held`, with the
  sentences as its reason and the flag `Outbox.NotSendable`, and `[status,
  why] = Outbox.put(b)` returns them. Nothing a toolbox recorded is dropped,
  and what is wrong shows on the lamp at once instead of as a failed record
  when the database is reached. A corrected record under the same id replaces
  it. `FakeBackend` refuses the same things, so a toolbox's tests see them.
- **A replacement file for an event already sent**: `labclient.Bundles.files(
  EventId=E, Outputs=items)` with each item's `Replaces` the artifact id of
  the file it takes the place of registers the new bytes at the same path as a
  file of E and records the old one as replaced. `Replaces` may name any
  earlier version (the first one, every time the file is saved again): a
  version replaced since is followed to the one at the path now. When a later
  save reached the database first, the file sent late is the one recorded as
  replaced, never the newer bytes.
- **Files already in the database.** A record whose raw file is, by its
  SHA-256, a file of a recording or behavior event already there (from either
  toolbox) is recorded as a copy of that event's file, not as a second event:
  its other files become that event's too and its inputs that event's
  inputs. It is held when that event was retracted (or corrected while its
  files stayed with it), or is another subject's.

**The interface has a version.** `labclient.Api.Version` is a whole number
that goes up whenever something a toolbox can call, or the meaning of
something it calls, changes (the class's help lists what each version added).
A toolbox asks once, where it decides whether the lab database can be used:

```matlab
ok = exist("labclient.Api", "class") == 8;          % a package from before versions has none
if ok; [ok, why] = labclient.Api.atLeast(3); end    % WHY says to update the checkout
```

Tests: `tests/matlab/LabClientTests.m` (the fake backend, no server) and
`tests/matlab/BackendContractTests.m` (the same assertions against the fake
backend and against PostgreSQL through `labclient.CarasBackend`, records sent
with `labclient.Sync`).

**A toolbox's calls are checked from here.** The package and the toolboxes are
separate repositories, so `python tests/check_consumers.py <checkout> ...`
reads a toolbox's code and compares every `labclient.` reference with the
package: the name exists, is usable from outside its class, and takes the
`Name=Value` options passed. CI runs it on the default branches of epsych2 and
ephys_analysis for every change here (job `consumers`). It reads text and runs
nothing; its header lists what it cannot see (a method called on an object the
package returned, for one).

**Connecting another repository.** CarasLabDB is never a git submodule or a
copy inside another repository, and it is not customized for any one of them:
a computer has one checkout (or one installed Python / R package) that every
tool on it uses, and a need is met by a general change here. How a toolbox,
pipeline or coding agent depends on it, and how it reads and writes the
database, is in
[design_docs/integrating-external-tools.md](design_docs/integrating-external-tools.md),
with a block of instructions for a consuming repository's `CLAUDE.md` /
`AGENTS.md`.

## Getting started

**Apply the schema and privileges** (for a quick local trial; a real
deployment applies both as a dedicated non-superuser owner role and gives
every member their own login, see `design_docs/deployment-windows.md`):

```sh
createdb lab && psql -X -v ON_ERROR_STOP=1 -d lab -f design_docs/schema.sql
psql -X -v ON_ERROR_STOP=1 -d lab -f design_docs/grants.sql
```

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
end) the NAS importer, and
`mcp-server/tests/` the MCP server, `python/tests/` the Python client, and
`tests/check_clients.py` (no database) that the MATLAB, Python and R clients
have the same methods and arguments. CI runs them on PostgreSQL 14, 15, 16
and 17 (`.github/workflows/tests.yml`), and the R client's tests
(`r/caraslabdb/tests/`, run by `tests/run_r_client_tests.R`) with RPostgres
on PostgreSQL 16. The MATLAB tests in `tests/matlab/`
run in CI too, in MATLAB R2024b, R2025a and the latest release on Linux
against a PostgreSQL service, and locally with `runtests("tests/matlab")`
(`design_docs/testing-locally.md` §2.7).

CI runs MATLAB on Linux only, and its GUI tests cover the browse filters, the
tag editor and the variables editor. What that leaves for a person at a
Windows workstation is listed in
[design_docs/matlab-first-run-checklist.md](design_docs/matlab-first-run-checklist.md).
How the Database Toolbox's PostgreSQL connection behaves, and what the class
does about it, is in
[design_docs/matlab-database-toolbox-notes.md](design_docs/matlab-database-toolbox-notes.md).

```sh
psql -X -v ON_ERROR_STOP=1 -d lab_test -f tests/schema_test.sql
psql -X -v ON_ERROR_STOP=1 -d lab_test -f tests/roles_test.sql
cd mcp-server && pip install -e .[test] && CARASLABDB_TEST_DB=lab_test python -m pytest tests
```

**Use Python or R:** `pip install -e python` or
`install.packages("r/caraslabdb", repos = NULL, type = "source")`, then
`db = CarasLabDB(...)` / `db <- CarasLabDB$new(...)` and the MATLAB class's
methods in `snake_case` (`db.add_recording_event(subject_id=...)`,
`db$get_artifacts(tags = "stage:raw")`). The guide is
[design_docs/python-r-clients.md](design_docs/python-r-clients.md); the
walkthroughs are `examples/caraslabdb_demo.py` and `examples/caraslabdb_demo.R`.

**Use the MATLAB class:** add the repo root to the MATLAB path (so `@CarasLabDB`
and `@CarasLabDBApp` are visible as class folders), then adapt
`examples/carasLabDB_demo.m` — a connect → reference data → subject/session →
recording event → artifact → analysis event → retrieval → supersede walkthrough.
It needs a reachable Postgres instance with the schema applied.
`examples/carasLabDBApp_demo.m` launches the GUI.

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
MATLAB app's "Scan directories…" dialog, Ctrl+Shift+D). `tools/import_nas_files.py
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
`design_docs/mcp-server.md` for the MCP server's design and setup,
`design_docs/python-r-clients.md` for the Python and R clients,
`design_docs/integrating-external-tools.md` for connecting another
repository (a toolbox, a pipeline, a coding agent) to the database,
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
  python-r-clients.md  Python and R clients: install, naming rule, types, differences
  integrating-external-tools.md  Other repositories and coding agents: depending on CarasLabDB, reading, writing
  deployment-requirements.md   Server-side requirements summary for IT
  deployment-windows.md        Production deployment (Windows 11, MECM-managed)
  deployment-linux.md
  deployment-synology.md
@CarasLabDB/         MATLAB class: typed DB interface
python/              Python client (package caraslabdb): the same interface
r/caraslabdb/        R client (package caraslabdb): the same interface
+labclient/          MATLAB shared client: outbox, sender, settings, lamp (see "The shared client")
@CarasLabDBApp/      MATLAB GUI (uifigure)
web/                 Standalone dashboard (synthetic data)
  live/                Live dashboard: /api/data server + query
  forms/               Forms: server, page and per-subject CSV export
mcp-server/          Read-only MCP server (Python): typed query tools for LLM agents
tools/               Backup, restore, file verification and NAS import (Python)
examples/            End-to-end demo scripts
tests/               Schema and role assertions (psql), tool checks (Python)
  matlab/              MATLAB unit and GUI tests (CI and local)
CLAUDE.md            Repo conventions for Claude Code / coding agents
```

## License

BSD 3-Clause; see [LICENSE](LICENSE).

The software is provided as is, without warranty of any kind. The authors
accept no liability for its use, including for loss of data, and offer no
support, maintenance or updates. Their names may not be used to endorse or
promote anything derived from it.

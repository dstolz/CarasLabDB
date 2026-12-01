# Testing CarasLabDB locally before server deployment

This document describes how to stand up and exercise the **entire** package on a
single local machine so you can catch problems before rolling the database out
to a shared lab server. It complements [`deployment-windows.md`](deployment-windows.md):
that guide is about *installing* the system; this one is about *proving it works*.

The goal of local testing is a throwaway `lab` database on `localhost` that you
can create, exercise end-to-end through both the MATLAB class and the GUI, then
drop — repeatedly — without touching production data. The schema, the
privileges, the Python tools and the MCP server have
automated tests (`tests/schema_test.sql`, `tests/roles_test.sql`,
`tests/check_verify_artifacts.py`, `tests/check_backup_restore.py`,
`tests/check_lab_data.py`, `tests/check_nas_import_parsing.py`,
`tests/check_import_nas_files.py`, `mcp-server/tests/`), which CI (`.github/workflows/tests.yml`) runs on
PostgreSQL 14, 15, 16 and 17. The MATLAB class and GUI have a
`matlab.unittest` suite in `tests/matlab/` (§2.7), which CI runs on Linux in
MATLAB R2024b, R2025a and the latest release; beyond it, "testing" them here
means a disciplined manual walkthrough with explicit pass/fail checks.

Before the first real use of the MATLAB class and GUI, also work through [matlab-first-run-checklist.md](matlab-first-run-checklist.md): CI runs the MATLAB tests on Linux only, and most of the GUI is not covered by any automated test.

The parts this guide covers and how each is tested:

| Part | What you verify | Needs a live DB? |
|------|-----------------|------------------|
| PostgreSQL schema (`design_docs/schema.sql`) | DDL loads; append-only triggers, views, and lineage function behave | — |
| Privileges (`design_docs/grants.sql`) | Members of `lab_rw` / `lab_ro` can do exactly what they should | — |
| Tools (`tools/`) | Backup, restore and file verification work against `lab_test`; the NAS importer reads its fixture trees and registers them in a database of its own | — |
| MATLAB interface (`@CarasLabDB`) + GUI (`@CarasLabDBApp`) | Connect, insert every event type, retrieve, supersede, retract, variables, read-only SQL guard | Yes |
| Web dashboard (`web/lab-dashboard.html`) | Renders from in-page synthetic data | No |

The read-only MCP server (`mcp-server/`) has its own verification steps — stand
up `lab_test` with §1 below, then follow `mcp-server/README.md` ("Verify") and
`design_docs/mcp-server.md` §7.

Commands are **PowerShell** unless the block is labelled `matlab` or `sql`.

> Some steps below — starting/restarting the PostgreSQL service, or setting a
> **machine-wide** `PATH` — need elevated rights. If a command fails with an
> "Access is denied" or permission error, re-open PowerShell with **Run as
> administrator** and retry.

---

## 0. Prerequisites for a local test rig

Everything runs on one Windows 11 box:

- **PostgreSQL 14+** installed and the service running (`Get-Service postgresql*`).
- `psql`, `createdb`, `dropdb`, `pg_dump` on `PATH` (see `deployment-windows.md` §1.1).
- **MATLAB R2024b+** with **Database Toolbox**.
- **Python** (optional) if you want to serve the dashboard over HTTP.
- The repo checked out at a stable path, e.g. `C:\src\CarasLabDB`.

Use a **test-only database name** (`lab_test` below) so you never risk running
these destructive steps against a real `lab` database. Point MATLAB and the GUI
at `lab_test` for the whole exercise.

### 0.1 If `createdb` / `psql` aren't recognized

The Windows PostgreSQL installer does **not** add its `bin` folder to `PATH`, so
a fresh install gives `createdb : The term 'createdb' is not recognized …` even
though the tools are present (under `C:\Program Files\PostgreSQL\<version>\bin`).

For a single throwaway test session, prepend the `bin` folder to `PATH` and grab
the superuser password once, so `createdb`/`psql` resolve and don't hang on a
hidden `Password:` prompt (adjust `16` to your installed major version):

```powershell
$env:Path += ";C:\Program Files\PostgreSQL\16\bin"
$env:PGPASSWORD = Read-Host "postgres password" -AsSecureString | ForEach-Object { [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($_)) }
createdb -U postgres lab_test
psql -U postgres -d lab_test -f design_docs/schema.sql
```

Both variables live only in the current PowerShell session — a new terminal
starts clean. `PGPASSWORD` also lets the later `dropdb`/`psql` steps run without
re-prompting.

> If you already know the `postgres` password, skip the `Read-Host` prompt and
> just set it directly: `$env:PGPASSWORD = "yourpassword"`.

To make `createdb`, `psql`, `pg_dump`, etc. permanently available (new terminals
included), add the `bin` folder to your user `PATH` once, then open a new shell:

```powershell
[Environment]::SetEnvironmentVariable("Path", $env:Path + ";C:\Program Files\PostgreSQL\16\bin", "User")
```

If you'd rather set it for **all users** (`"Machine"` instead of `"User"`) or the
PostgreSQL service isn't running and needs a `Start-Service`/`Restart-Service`,
you'll need an elevated PowerShell — see the admin-mode note at the top of this
document.

---

## 1. Test the database schema

### 1.1 Create a throwaway database and load the schema

From the repo root (`C:\src\CarasLabDB`):

```powershell
dropdb -U postgres --if-exists lab_test          # clean slate
createdb -U postgres lab_test
psql -U postgres -d lab_test -v ON_ERROR_STOP=1 -f design_docs/schema.sql
```

`-v ON_ERROR_STOP=1` makes `psql` exit non-zero on the **first** DDL error instead
of plowing through — so a clean run with no error output means the whole file
applied: the tables and indexes, the views, the trigger functions and the
triggers built from them, the lineage and integrity functions, and the seed
vocabulary `INSERT`s at the end. On PostgreSQL 14+ `gen_random_uuid()` is built
in; you should **not** need the `pgcrypto` extension.

Note that `schema.sql` creates **no roles** and issues no `GRANT`s (its only
privilege statement is a `REVOKE` on `lab.fn_rename_subject`). Roles are a
deployment decision, made separately in §1.4.

**Pass:** command exits 0 with no `ERROR:` lines.

### 1.2 Verify the objects exist

Rather than counting statements, check that the objects the rest of the system
depends on are actually there:

```powershell
psql -U postgres -d lab_test -c "\dt lab.*"      # tables
psql -U postgres -d lab_test -c "\dv lab.*"      # views (expect *_active)
psql -U postgres -d lab_test -c "\df lab.*"      # functions (all named fn_*)
```

If you'd rather have one plain list to diff against `design_docs/schema.sql`:

```powershell
psql -U postgres -d lab_test -c @'
SELECT c.relkind, c.relname
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'lab' AND c.relkind IN ('r','v')
UNION ALL
SELECT 'f', p.proname
FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname = 'lab'
ORDER BY 1, 2;
'@
```

**Pass:** the listing contains, at minimum —

- **Reference/lookup tables:** `person`, `storage_root`, `species`, `probe`,
  `pipeline`, `event_type`, `artifact_role`, `acquisition_system`.
- **Project tables:** `project`, `project_member`, `project_artifact`,
  `project_badge`.
- **Dimensions:** `subject`, `session`.
- **The log:** the `event` base table plus the eight `*_event` detail tables
  (`birth_event` … `analysis_event`).
- **Provenance:** `artifact`, `event_input`, `artifact_verification`.
- **Tags:** `tag_namespace`, `tag`, `tag_assignment` (see [tagging.md](tagging.md)).
- **Variables:** `variable`, `variable_value` (see [variables.md](variables.md)).
- **Retraction:** `retraction`.
- **Audit and versioning:** `maintenance_log` (subject renames), `row_history`
  (edits to the mutable tables) and `schema_version` (1 on a fresh install).
- **Views:** `event_active`, `artifact_active`, `event_version`,
  `artifact_version`, `artifact_verification_latest`, `provenance_edge`,
  `subject_current`, `tag_current`, `entity_tags`, `variable_current`,
  `entity_variables`.
- **Functions:** the trigger functions `fn_forbid_mutation`,
  `fn_require_session_for_recording`, `fn_fill_subject_from_session`,
  `fn_supersede_same_type`, `fn_normalize_checksum`, `fn_normalize_path`,
  `fn_artifact_unique_active`, `fn_artifact_matches_event`,
  `fn_forbid_provenance_cycle`, `fn_verification_not_future`,
  `fn_log_row_change`, `fn_stamp_login`,
  `fn_subject_id_guard`, `fn_normalize_tag`, `fn_tag_guard`,
  `fn_tag_namespace_guard`, `fn_tag_assignment_policy`,
  `fn_normalize_variable`, `fn_variable_guard`, `fn_variable_value_policy`,
  `fn_carry_variables_on_supersede`, `fn_retraction_policy`; plus
  `fn_rename_subject`, `fn_normalized_path` (the spelling of a path),
  `fn_artifact_lineage`, the correction-chain helpers `fn_event_current` /
  `fn_artifact_current` / `fn_event_versions` / `fn_artifact_versions`,
  `fn_check_integrity`, `fn_current_person`,
  `fn_retract`, the tag functions `fn_canonical_tag`, `fn_register_tag`,
  `fn_tag`, `fn_tag_match`, `fn_find_by_tags`, `fn_tag_filter_problems`, and
  the variable functions `fn_canonical_variable`, `fn_define_variable`,
  `fn_set_variable`, `fn_unset_variable`, `fn_variable_number`,
  `fn_variable_text`, `fn_carry_variables`.

The list grows as the schema does — treat `schema.sql` as the authority and this
as the "nothing obviously missing" check.

Then confirm the triggers actually got attached (the immutability guarantee is
worthless if they didn't):

```powershell
psql -U postgres -d lab_test -c @'
SELECT c.relname, t.tgname
FROM pg_trigger t
JOIN pg_class c     ON c.oid = t.tgrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'lab' AND NOT t.tgisinternal
ORDER BY 1, 2;
'@
```

**Pass:** every append-only table — `event`, the eight `*_event` detail tables,
`artifact`, `event_input`, and the logs `artifact_verification`,
`maintenance_log`, `row_history`, `schema_version`, `tag_assignment`,
`variable_value`, `retraction` — carries *two* immutability triggers:
`trg_immutable_<table>` (row-level, `UPDATE`/`DELETE`) and
`trg_immutable_truncate_<table>` (statement-level, `TRUNCATE`, which row-level
triggers cannot see). The validation and normalization triggers
`trg_require_session_for_recording`, `trg_event_fill_subject`,
`trg_artifact_fill_subject`, `trg_event_supersede_same_type`,
`trg_artifact_normalize`, `trg_verification_normalize`,
`trg_session_normalize_path`, `trg_artifact_normalize_path`,
`trg_project_artifact_normalize_path`, `trg_artifact_unique_active`,
`trg_artifact_matches_event`, `trg_event_input_acyclic`, `trg_artifact_acyclic`,
`trg_verification_not_future`, `trg_subject_id_guard`,
`trg_tag_normalize`, `trg_tag_assignment_normalize`, `trg_tag_guard`,
`trg_tag_namespace_guard`, `trg_tag_assignment_policy`,
`trg_variable_normalize`, `trg_variable_guard`, `trg_variable_value_policy`,
`trg_event_carry_variables`, `trg_artifact_carry_variables`,
`trg_retraction_policy`, `trg_project_badge` and the six `trg_*_stamp_login` triggers (on `event`,
`artifact`, `artifact_verification`, `tag_assignment`, `retraction`,
`variable_value`) are there too, as is one `trg_history_<table>` on each
mutable table (`person`, `subject`, `session`, the project tables, the
reference tables, the tag vocabulary tables `tag_namespace` and `tag`, and
`variable`).

The two normalizers are worth knowing about because they *accept* input a
strict reading of the constraints would reject: a `relative_path` written
Windows-style as `G-0421\sess01` is stored as `G-0421/sess01`, and an
upper-case checksum is stored lower-cased. Both need a project/subject fixture
to demonstrate, so they are exercised in §2 through the MATLAB layer rather
than with a standalone `psql` command here.

The scripted version of these checks, and of most of §1.3, is
`tests/schema_test.sql`. It runs in one transaction that it rolls back, so it
leaves `lab_test` empty:

```powershell
psql -U postgres -d lab_test -X -v ON_ERROR_STOP=1 -f tests/schema_test.sql
```

**Pass:** it ends with `schema_test.sql: all assertions passed`.

Finally, the schema ships its own health report; on a freshly loaded, empty
database it should return no rows:

```powershell
psql -U postgres -d lab_test -c "SELECT * FROM lab.fn_check_integrity();"
```

### 1.3 Seed a person and verify the append-only invariant (the most important schema test)

First seed one `person` row. The MATLAB and GUI tests in §2–§3 connect *as* this
person (`PersonEmail = "test@local"`), so it has to exist; `ON CONFLICT` keeps the
step safe to re-run:

```powershell
psql -U postgres -d lab_test -c @'
INSERT INTO lab.person (full_name, email, role)
VALUES ('Test User', 'test@local', 'PI')
ON CONFLICT (lower(email)) WHERE email IS NOT NULL DO NOTHING;
'@
```

Email uniqueness is enforced by `uq_person_email_lower`, a *partial* unique index
on `lower(email)` — so the conflict target has to name the expression **and**
repeat the index predicate. A plain `ON CONFLICT (email)` matches no index and
fails with *"there is no unique or exclusion constraint matching the ON CONFLICT
specification"*.

A **successful** test should look like this:

```powershell
INSERT 0 1
```

Now test the design's core guarantee directly. Insert one `event` row — the base
table of the append-only log — then try to mutate it; the triggers must reject
both `UPDATE` and `DELETE`.

Run the three statements as **three separate `psql -c` calls**. Everything inside
a single `-c` string runs as one implicit transaction, so if they were sent
together the `UPDATE`'s exception would roll the `INSERT` back and the `DELETE`
would never execute — you'd see one error and prove only half the claim:

```powershell
psql -U postgres -d lab_test -c "INSERT INTO lab.event (event_type, occurred_at, notes) VALUES ('analysis', now(), 'immutability probe');"
# Each of the next two MUST fail with the mutation-forbidden error:
psql -U postgres -d lab_test -c "UPDATE lab.event SET notes = 'changed' WHERE notes = 'immutability probe';"
psql -U postgres -d lab_test -c "DELETE FROM lab.event WHERE notes = 'immutability probe';"
```

**Pass:** the `INSERT` succeeds and stays committed; the `UPDATE` and the
`DELETE` each raise an exception from `fn_forbid_mutation()`. If either mutation
*succeeds*, the immutability triggers are broken — stop and fix the schema
before going further.

A **successful** test should look like this (the `CONTEXT:` line number depends
on where the `RAISE` sits in the current function body):

```powershell
INSERT 0 1
ERROR:  UPDATE on lab.event is not allowed: this table is append-only. Insert a superseding row instead.
CONTEXT:  PL/pgSQL function lab.fn_forbid_mutation() line 68 at RAISE
ERROR:  DELETE on lab.event is not allowed: this table is append-only. Insert a superseding row instead.
CONTEXT:  PL/pgSQL function lab.fn_forbid_mutation() line 68 at RAISE
```

Confirm the row survived both attempts — this is the half of the claim the
error messages alone don't prove:

```powershell
psql -U postgres -d lab_test -c "SELECT count(*) FROM lab.event WHERE notes = 'immutability probe';"
```

**Pass:** `1`.

> This probe row is a bare base `event` with no `analysis_event` detail row, so
> `lab.fn_check_integrity()` will now report it as an `event_missing_detail`
> error. That's the check working as designed, not a failure; it clears when you
> drop `lab_test` in §6.

> Why `event` and not `person`: only the append-only log is trigger-protected —
> `event`, every `*_event` detail table, `artifact`, `event_input` and the log
> tables. Reference
> tables like `person` are intentionally mutable, so probing one would report a
> false failure even on a correct schema.

### 1.4 Logins and least privilege

Mirror the production role model ([deployment-windows.md](deployment-windows.md)
§0.1, §1.4): `lab_rw` and `lab_ro` are group roles, never logins, and each
person connects with a login of their own. On a test rig the schema may be
owned by `postgres`; production uses a non-superuser owner. Apply the grants,
create a personal test login and map it to the person seeded in §1.3:

```powershell
psql -U postgres -d lab_test -v ON_ERROR_STOP=1 -f design_docs/grants.sql
psql -U postgres -d lab_test -c "CREATE ROLE test_rw LOGIN PASSWORD 'test-pw' IN ROLE lab_rw;"
psql -U postgres -d lab_test -c "UPDATE lab.person SET db_login = 'test_rw' WHERE email = 'test@local';"
```

Roles are cluster-wide, so on a second run `CREATE ROLE` reports that
`test_rw` already exists; that is fine. Then, as `test_rw`:

```powershell
$env:PGPASSWORD = "test-pw"
psql -h localhost -U test_rw -d lab_test -c "SELECT p.email FROM lab.person p WHERE p.person_id = lab.fn_current_person();"
psql -h localhost -U test_rw -d lab_test -c "UPDATE lab.event SET notes = 'x' WHERE false;"
```

**Pass:** the first prints `test@local` (the login is mapped to the person,
which is what fills `recorded_by` when a client names nobody); the second
fails with `permission denied for table event`. Use `test_rw` for the MATLAB
tests below rather than `postgres`.

The scripted version is `tests/roles_test.sql`: it creates throw-away
logins in `lab_rw` and `lab_ro`, acts as them, and checks everything a
member and a reader may and may not do (attribution, variables, retraction,
the subject-rename guard, `lab.person.db_login`, ...). It expects a database
with no rows, so run it as a superuser against its own scratch database; it
rolls itself back:

```powershell
createdb -U postgres lab_roles
psql -U postgres -d lab_roles -X -q -v ON_ERROR_STOP=1 -f design_docs/schema.sql
psql -U postgres -d lab_roles -X -q -v ON_ERROR_STOP=1 -f design_docs/grants.sql
psql -U postgres -d lab_roles -X -v ON_ERROR_STOP=1 -f tests/roles_test.sql
dropdb -U postgres lab_roles
```

**Pass:** it ends with `roles_test.sql: all assertions passed`.

### 1.5 Test the tools: backup, restore, file verification, NAS import, dashboard export

`tools/backup_lab.py` and `tools/restore_lab.py` need only Python 3 and the
PostgreSQL client programs, and run as a superuser (`postgres` here, with
`PGPASSWORD` set as in §0.1, or a `pgpass.conf` entry):

```powershell
New-Item -ItemType Directory -Force C:\temp\labbackups | Out-Null     # it must exist
python tools\backup_lab.py -U postgres --host localhost -d lab_test C:\temp\labbackups
python tools\backup_lab.py -U postgres --host localhost --check 1 -d lab_test C:\temp\labbackups
python tools\restore_lab.py -U postgres --host localhost C:\temp\labbackups\lab_test_<stamp>.dump lab_test_restored
dropdb -U postgres lab_test_restored
```

**Pass:** the backup prints `backup_lab: OK: ...`; the check prints `... is
recent and readable`; the restore ends with `restore_lab: OK` after a report
whose row counts match the manifest. Add `--pg-bin "C:\Program
Files\PostgreSQL\16\bin"` if the programs are not on the PATH.

`tests/check_backup_restore.py` does the same end to end, and also checks
that `--check` fails on a dump cut short, that rows written during a
backup (just before and just after `pg_dump`) leave the restore matching
its manifest, and the status files `--status-dir` writes (also for a failed
run, a usage error and an unexpected exception). It commits those rows (two `lab.project` rows named
`backup-check-*-<random>`), so run it on a scratch database with the grants,
as a superuser; it needs `pip install "psycopg[binary]"` and the PostgreSQL
programs on the PATH (or `--pg-exec CMD`, passed to both tools):

```powershell
$env:PGUSER = "postgres"; $env:PGDATABASE = "lab_test"; python tests\check_backup_restore.py
```

**Pass:** `check_backup_restore: OK`.

`tests/check_pitr.py` is the point-in-time recovery drill (`tools/pitr_lab.py`,
[deployment-windows.md](deployment-windows.md) §4.5 and §5.1). It needs the
PostgreSQL **server** programs (`initdb`, `pg_ctl`, `postgres`, and `psql`,
`pg_basebackup`, `pg_verifybackup`, `pg_waldump` of the same version) and an
account PostgreSQL accepts, not root. It initialises its own clusters in a
temporary folder on free ports of 127.0.0.1, and touches no other server and
no `PG*` variable:

```bash
python3 tests/check_pitr.py --pg-bin /usr/lib/postgresql/16/bin   # as root: sudo -u postgres ...
```

**Pass:** `check_pitr: OK (...)`. It archives through the helper (the same
bytes again is success; other bytes, the header of another segment or of
another server are refused and nothing is replaced), takes a base backup,
restores to a recorded time (paused there with exactly the rows committed up
to it), takes the database out of that cluster with `backup_lab.py` and
`restore_lab.py`, restores to the end of the archive, prunes with a second
base backup, and checks that `check` fails on broken archiving, a damaged and
an old base backup, and that a base backup prunes nothing while archiving
fails. It is written to run on Windows as well (`--pg-bin "C:\Program
Files\PostgreSQL\16\bin"`), but has been run on Linux only.

The file verifier and the live dashboard's export have end-to-end checks.
`tests/check_verify_artifacts.py` writes rows, so give it its own database;
it needs `pip install "psycopg[binary]"`:

```powershell
createdb -U postgres lab_verify
psql -U postgres -d lab_verify -X -q -f design_docs/schema.sql
$env:PGUSER = "postgres"; $env:PGDATABASE = "lab_verify"; python tests\check_verify_artifacts.py
$env:PGDATABASE = "lab_test"; python tests\check_lab_data.py
dropdb -U postgres lab_verify
```

**Pass:** `check_verify_artifacts: OK` and `check_lab_data: OK (...)`. The
verifier's check also reads the status file each run writes with
`--status-dir`.
`check_lab_data.py` rolls its fixture back, so `lab_test` is left as it was.

The forms server ([forms.md](forms.md)) has its own end-to-end check. It
creates two throw-away logins, so run it as a superuser, on a database of
its own with the schema and the grants:

```powershell
createdb -U postgres lab_forms
psql -U postgres -d lab_forms -X -q -f design_docs/schema.sql -f design_docs/grants.sql
$env:PGUSER = "postgres"; $env:PGDATABASE = "lab_forms"; python tests\check_forms_server.py
dropdb -U postgres lab_forms
```

**Pass:** `check_forms_server: OK (...)`. It signs in through the API,
publishes templates, records, corrects and withdraws entries, and compares
each subject's CSV with the database byte for byte, including a file locked
as Excel locks it and a file edited by hand.

The NAS importer ([nas-import.md](nas-import.md)) has two checks. The first
needs no database and only the standard library. It builds fixture trees in
a temporary folder and tests the walker, the file-name grammar, the MAT 5.0
reader (against files written by scipy, kept under `tests/testdata/nas_import`),
the Intan `.rhd` header reader (against headers built in the test), the
subject and overrides rules, the pairing rule and its boundaries, ids and
digests, the header cache, and the anomalies of the first profile of the
lab's RIG3 backup:

```powershell
python tests\check_nas_import_parsing.py
```

**Pass:** `check_nas_import_parsing: OK`.

The second drives `tools\import_nas_files.py` (`run`, `check`, `scan` and
`apply`) as a user would, against PostgreSQL. It commits rows, creates throw-away roles and
backdates its own `lab.scan_run` rows, so run it as a superuser on a database
of its own with the schema **and** the grants (it needs
`pip install "psycopg[binary]"`):

```powershell
createdb -U postgres lab_nas
psql -U postgres -d lab_nas -X -q -v ON_ERROR_STOP=1 -f design_docs/schema.sql -f design_docs/grants.sql
$env:PGUSER = "postgres"; $env:PGDATABASE = "lab_nas"; python tests\check_import_nas_files.py
dropdb -U postgres lab_nas
```

**Pass:** each check prints `ok` with its time, then `N checks, M assertions`
and `check_import_nas_files: OK`. Words after the script name run only the
checks whose name contains one of them
(`python tests\check_import_nas_files.py first_sighting`). It covers `run`
and `check`: the first sighting registers nothing, the second after the
minimum age does, and the third reads nothing; a change restarts the wait,
and so does a file found changed while it is read (at the next listing, not
at the read) and one listing without a session's recording folder; an
incomplete listing, of the directory or of its partner, fails the run and
writes no memory; an unmounted directory is `unreachable`; a touched file
becomes `known`; every hold an unattended run must not resolve; pairing in
either search order, a partner that is `off`, two directories naming one
partner, and a recording registered from a copy; a folder that is partly
another client's copy (`copy_partial`); a retracted recording and the session
paired with it; a group too large for one transaction; a file registered with
md5 or blake3; daylight-saving times; `report` mode against `register` mode;
two processes on one directory; the scanner login against a plain member;
`check` exiting 1 when overdue, overlapping or a root is not given; every file
accounted for; overrides; `--dry-run`; a lost connection, a window that
closes and a file that changes while it is read; an unwritable cache (a
warning) and an unwritable report folder (exit 1, nothing undone); and that
every statement `run` and `scan` send is a `SELECT`, or, for `run`, an
`INSERT` into nine tables. It covers `scan` and `apply`: `scan` writes
nothing and gives the same plan twice; `apply` registers exactly that plan; an
added file is one artifact, a changed file one artifact and one `replaced`
disposition; a late recording and a subject override after registration are
each one correction (tags and variables carried), and a withdrawn override
gives the path back; `apply` lists again and refuses a group that grew or
whose pairing changed, compares the storage root's name, reads every file
again with `--reread`, refuses each change of the database since the scan,
applies only the groups `--only` names, skips a directory another process is
searching, and writes a report. What it does **not** cover: a real NAS or a
Windows share, any file written by the lab's software (its MAT fixtures are
written by scipy, its `.rhd` headers are built by the tests), and the Task
Scheduler definitions. It never drives a clock option of the tool: a sighting
is made old by inserting a backdated run.

The migration check and the schema drift check need only Python 3 and the
PostgreSQL programs, and run as a superuser: they create and drop databases
of their own (`--pg-exec CMD` as for the backup check).
`tests/check_migrations.py` without options checks that the migrations
reproduce a fresh install ([migrations/README.md](migrations/README.md));
before launch, with no migration, it only checks that `schema.sql` and the
client constants say version 1, and needs no server. `--self-test` proves the
comparison on fixtures (and on the real schema launched as it is), in
temporary folders with git:

```powershell
$env:PGUSER = "postgres"; python tests\check_migrations.py; python tests\check_migrations.py --self-test
python tests\check_schema_drift.py
```

**Pass:** `check_migrations: OK (...)`, `check_migrations --self-test: OK
(N cases)` and `check_schema_drift (end to end): OK`. The last sets up a
database as the deployment guide sets up `lab` and runs
`tools\check_schema_drift.py` against it unchanged, with grants made by name,
and after a column, a function body and a grant are changed; it creates
throw-away roles and drops everything again. Its run as the owner role (given
`LOGIN` and `CREATEDB` with a random password) connects over TCP to `PGHOST`
(default `localhost`), so `pg_hba.conf` must accept a password there; it is
left out with `--pg-exec`.

### 1.6 Test the Python and R clients

The Python client (`python/`) and the R client (`r/caraslabdb/`) have the
MATLAB class's methods ([python-r-clients.md](python-r-clients.md)). Three
checks, the first without a database:

```sh
python tests/check_clients.py          # check_clients: OK (98 methods, in MATLAB, Python and R)
```

It reads the three sources as text and fails when a public method of the
MATLAB class is missing from the Python or the R client, or takes other
arguments there. A method added to `@CarasLabDB` therefore has to be added
to both clients (or listed in that script with the reason it is not).

The clients' own tests write to the database they are given, so each gets a
scratch database with the schema and the grants, and a superuser login (one
test creates a throw-away login in `lab_rw` and drops it):

```sh
createdb lab_pyclient
psql -X -q -v ON_ERROR_STOP=1 -d lab_pyclient -f design_docs/schema.sql -f design_docs/grants.sql
pip install -e "python[test]"
CARASLABDB_TEST_DB=lab_pyclient python -m pytest python/tests

createdb lab_rclient
psql -X -q -v ON_ERROR_STOP=1 -d lab_rclient -f design_docs/schema.sql -f design_docs/grants.sql
R CMD INSTALL r/caraslabdb             # needs DBI, RPostgres, R6, jsonlite, digest
CARASLABDB_TEST_DB=lab_rclient Rscript tests/run_r_client_tests.R
```

Without `CARASLABDB_TEST_DB` only the tests that need no database run
(values, tags, names, JSON, checksums). With it, both suites call every
method: each event type, artifacts and files registered from a path,
lineage, verifications, dispositions and moves, corrections (values carried
exactly, inputs, files and tags taken over), `record_event` sent twice,
tags and their filters, variables, retraction, the husbandry batch, the
scan-directory methods as the owner and as a member of `lab_rw`, the
read-only query, and the walkthroughs `examples/caraslabdb_demo.py` and
`examples/caraslabdb_demo.R`. They compare what was stored as text
(`weight_g::text`, timestamps to the microsecond, JSON), not what the client
reads back.

CI runs the Python suite on every PostgreSQL version and the R suite with
RPostgres on PostgreSQL 16, both on Linux. Neither has been run on Windows
or macOS: check `add_artifact_from_file` there by hand, as
[python-r-clients.md](python-r-clients.md) §9 describes. The R tests can also
run through a connection opened by the RPostgreSQL package
(`CARASLABDB_TEST_DRIVER=RPostgreSQL`), for a computer without RPostgres;
CI does not use that.

---

## 2. Test the MATLAB interface (`@CarasLabDB`)

### 2.1 Confirm the toolchain

```matlab
ver                                  % MATLAB >= 24.2 (R2024b)
license('test','Database_Toolbox')   % 1 = licensed
exist('postgresql')                  % 2 = native interface present
```

If `exist('postgresql')` is `0`, install Database Toolbox before continuing —
the class raises `CarasLabDB:noDatabaseToolbox` at construction without it.

### 2.2 Put the class folders on the path

Add the **repo root** (the parent of `@CarasLabDB`), never the `@`-folder itself:

```matlab
addpath('C:\src\CarasLabDB');
% savepath;   % only if you want it to persist; for a test rig you can skip
```

### 2.3 Connection smoke test

```matlab
db = CarasLabDB( ...
    Username     = "test_rw", ...
    Password     = "test-pw", ...
    Server       = "localhost", ...
    Port         = 5432, ...
    DatabaseName = "lab_test", ...
    PersonEmail  = "test@local");     % optional: test_rw is mapped to this person (§1.4)
assert(db.isOpen())
```

**Pass:** constructs without error and `isOpen()` is true. Common failures and
what they mean:

- `CarasLabDB:connectionFailed` — wrong server/port/credentials, DB not running,
  or (on a server) a missing `pg_hba.conf` rule.
- `CarasLabDB:personNotFound` — no `person` row matches `PersonEmail`; seed one
  (§1.3 did this) or use `addPerson` / `setPerson`.

### 2.4 End-to-end walkthrough

Run `examples/carasLabDB_demo.m`, editing the connection block at the top to
point at `localhost` / `lab_test` / `test_rw`. It exercises the full path the
real system depends on:

1. Reference/lookup rows (`addStorageRoot`, `addProbe`).
2. Project + members + project artifacts.
3. Subject and session.
4. A **recording** event and its raw `artifact`.
5. An **analysis** event that consumes the raw artifact (`addEventInput`) and
   produces a spikes artifact — this builds the provenance DAG.
6. Retrieval via the `get*` methods (defaulting to the `*_active` views).
7. `artifactLineage(spikesId, Direction="up")` — walks the lineage function.
8. **Tagging**: `setTag` / `addTag` / `getEntityTags` / `findByTags` and the
   `Tags=` filter on `getArtifacts` / `getSubjects`.
9. A **supersede** correction on a husbandry (weight) event, proving append-only
   corrections work end-to-end; the event's `qc:pass` tag is carried to the
   correction.

**Pass:** the script runs to completion, the `disp()` outputs show the rows you
inserted, `lineage` shows the raw file as an ancestor of the spikes file, and the
supersede prints `weight event … superseded by …`.

### 2.5 Exercise the remaining event types

The demo covers recording, analysis, and husbandry. To test the full surface,
insert one of **each** event type so every detail table and its
`(event_id, event_type)` composite-FK path is covered:

```matlab
db.addBirthEvent(...);      db.addSurgeryEvent(...);
db.addBehaviorEvent(...);   db.addEndpointEvent(...);
db.addHistologyEvent(...);  % plus recording/analysis/husbandry from the demo
```

Fill required Name=Value args per each method's `arguments` block. **Pass:** each
insert returns an event id and appears in `db.getEvents(SubjectId=...)`.

### 2.6 Verify the read-only SQL guard

The ad-hoc query path must refuse writes. Confirm a `SELECT` works and a write is
rejected:

```matlab
n = db.runQuery("SELECT count(*) AS n FROM lab.event_active;");   % works
% This must error (syntactic guard and/or READ ONLY transaction):
try
    db.runReadOnlyQuery("INSERT INTO lab.person(full_name,email) VALUES('x','y@z');");
    error("guard failed — write was allowed");
catch ME
    fprintf("read-only guard rejected write as expected: %s\n", ME.message);
end
```

**Pass:** the `SELECT` returns a count; the `INSERT` is rejected.

### 2.7 Automated tests (`tests/matlab`)

The class and the GUI have a `matlab.unittest` suite. `TagTests` covers tag
syntax, the vocabulary, assigning tags, the tag filters (checked against
`lab.fn_find_by_tags`), carry-forward on correction, subject rename, argument
validation, transactions, and `examples/carasLabDB_demo.m`. `VariableTests`
covers variables, retraction, the person-from-login mapping, the husbandry
batch and file registration. `ScanDirectoryTests` covers the methods for the
list of NAS directories searched for new files (`getScanDirectories`,
`addScanDirectory`, `updateScanDirectory`, `getScanRuns`, `getScanFiles`,
`canEditScanDirectories`) and the database's refusals reaching the caller.
`ProtocolTests` covers the breeding colony and protocol methods
(`getBreederPairs`, `getLitters`, `getProtocols`, `assignProtocol`,
`withdrawProtocolAssignment`, `getProtocolAssignments`, `getProtocolUsage`).
`TagGuiTests` drives `CarasLabDBApp`'s browse filters, tag editor, variables
editor and "Scan directories" dialog (read-only for a member; the owner adds
and edits a directory) with `matlab.uitest`.

CI runs the whole suite on Linux in MATLAB R2024b, R2025a and the latest
release (the `matlab` job of `.github/workflows/tests.yml`; its entry point is
`tests/run_matlab_tests.m`). It does not run on Windows there, so run it once
on a lab workstation as below.

It does not use `lab_test`. Its shared fixture, `LabScratchDb`, creates a
database `lab_mtest`, applies `schema.sql` and `grants.sql`, adds a
non-superuser login in `lab_rw` (so the grants are exercised), and drops all of
it again afterwards. That needs a login allowed to create databases and roles,
so the database tests are opt-in:

```matlab
setenv("CARASLABDB_MTEST_ADMIN", "postgres")                  % CREATEDB + CREATEROLE
setenv("CARASLABDB_MTEST_ADMIN_PASSWORD", "...")              % unless trust / pgpass
setenv("CARASLABDB_MTEST_PGBIN", "C:\Program Files\PostgreSQL\16\bin")  % if psql is not on the PATH
results = runtests("tests/matlab")
```

On Windows, `tests\Run-MatlabTests.ps1` runs the same tests in a MATLAB on a
desktop of its own that is never shown, so the windows `TagGuiTests` opens do
not come over yours (`-Visible` to watch), with a log, a timeout, and a stop
if a dialog waits for a person:

```powershell
tests\Run-MatlabTests.ps1 -Admin postgres                       # everything
tests\Run-MatlabTests.ps1 -Admin postgres TagGuiTests/project*  # some tests
tests\Run-MatlabTests.ps1                                       # no database
```

`CARASLABDB_MTEST_HOST` and `CARASLABDB_MTEST_PORT` default to `localhost` and
`5432`. Use a development server, never the lab's production one; the fixture
will not touch an existing `lab_mtest` it did not create. Without
`CARASLABDB_MTEST_ADMIN`, or without Database Toolbox, the database tests are
reported as Incomplete and only the database-free ones run
(`runtests("tests/matlab", Tag="NoDatabase")`, which works on any supported
release). `TagGuiTests` opens and closes the app's windows for about four
minutes; do not interact with them while it runs. It saves your
`CarasLabDBApp` preferences first and restores them afterwards. The fixture
runs `psql`; on Linux it does so without MATLAB's own library path, with no
pager and with no input, because MATLAB runs commands on a pseudo-terminal.

**Pass:** no failures. The suite cannot press real keys (`matlab.uitest` has
no key-press gesture), so it tests each shortcut through the window's
`KeyPressFcn`. Check by hand that Ctrl+T works from the keyboard and, in the
tag editor, Ctrl+Enter, Ctrl+S, Delete, Ctrl+R, Esc and Ctrl+?, that
Enter in the editor's Value box moves focus to Add or Set, and that
Ctrl+Shift+D opens "Scan directories" (and Ctrl+S, Ctrl+N, Ctrl+R and Esc
work in it).

**The toolboxes that use `+labclient`.** With a checkout of a toolbox that
records through the package at hand (epsych2, ephys_analysis), check its calls
against the package as it is here. This needs Python only, no MATLAB:

```bash
python tests/check_consumers.py --self-test
python tests/check_consumers.py ../epsych2 ../ephys_analysis
```

**Pass:** `0 problems` for each. A problem names the toolbox's file and line
and what does not fit (no such member, a private one, an option the method
does not declare). A toolbox with no reference at all is a warning: nothing of
it was checked.

### 2.8 Clean up

```matlab
delete(db);   % closes the connection this object opened
```

---

## 3. Test the GUI (`@CarasLabDBApp`)

With the class folders already on the path and `lab_test` populated by §2:

```matlab
app = CarasLabDBApp();          % Option A: opens a login dialog
% app = CarasLabDBApp(db);      % Option B: reuse an already-open connection
```

Log in against `localhost` / `lab_test` / `test_rw`, then verify each surface
(mirrors `examples/carasLabDBApp_demo.m`):

- [ ] Subjects / Sessions / Events / Artifacts tabs populate with the rows §2 inserted.
- [ ] Quick subject search (substring and regex) filters the table.
- [ ] Column filters in Exact / Contains / Regex / Range modes work.
- [ ] "Active only" toggles between `*_active` views and full history (superseded
      rows appear when unchecked).
- [ ] "Export → WS" copies the visible table into the base workspace.
- [ ] "Add Event" opens a type-aware form and inserts.
- [ ] Select a row → "Edit / Supersede" performs an append-only correction.
- [ ] The Tags field (e.g. `stage:preprocessed`) filters the table; Ctrl+T on a
      selected row opens the tag editor.
- [ ] Ctrl+L on a selected row opens the variables editor; a value set there
      appears in `lab.variable_current`.
- [ ] Ctrl+Delete retracts the selected event or artifact (with a reason); it
      leaves the table while "Active only" is on.
- [ ] Ctrl+H opens the daily husbandry grid and writes the day's weights in
      one go; Ctrl+I shows the integrity report.
- [ ] Ctrl+Shift+P opens the project editor: Save details adds the project
      (name, protocol IDs, start date, description, notes), then a person
      with a role and a link can be added to it; the Projects tab lists it,
      and Ctrl+D on its row opens the same editor.
- [ ] In the integrity report, a missing file's finding (move a registered
      file to another folder of its storage root and run
      `tools/verify_artifacts.py` first): Find files… (Ctrl+F) with the
      root's folder finds it at its new path; Record… asks, then writes a
      `moved` disposition, the file's row at its new path and an `ok` check;
      the finding is gone after the report refreshes. File… (Ctrl+Shift+F)
      on such a finding opens the disposition dialog for that artifact.
- [ ] **Missing-file recovery, as a lab member would do it** (the GUI tests
      in `TagGuiTests` drive every step below except the progress window's
      Stop and the hand-off from Locate file to the search, which are
      checked here). Register a file, then move it to another folder of its
      storage root (and rename it). On the Artifacts tab select it and press
      Locate file… (Ctrl+O): the window says "Recording not found at its
      expected location." and shows the file name, animal, session,
      experiment and original location; Show technical details adds the
      artifact id and checksum. Find this file (Ctrl+F) opens "Find missing
      files" with the storage location and the file's old folder filled in;
      Search finds nothing there when the file moved to a sibling folder
      ("No match ... Try a wider folder"); Look in folder above (Ctrl+Up),
      Search: "Verified match". Update location… shows the original and new
      location and says the file is not moved, renamed, modified or deleted;
      Update location, then the summary says "File location successfully
      updated." with the history row's time and login. Close: the
      file-location window now says the file is at its expected location
      and that its move was recorded. Check the file's bytes and
      modification time are unchanged.
- [ ] Recovery, what must not happen: unplug the network (or give a mount
      folder that does not exist): Locate file says the storage location
      cannot be reached, "has NOT been reported missing", and offers no
      search. Start a search on a large folder and press Stop in the
      progress window while listing (nothing is read; the results stay as
      they were) and while reading (the status line starts "Search
      incomplete: the search was stopped", and a missing file with nothing
      found says "Search incomplete", not "No match"). Make two identical
      copies: both rows say "Multiple matches", and the confirmation warns
      and asks "Use this copy". Edit or delete the found file between the
      search and Update location: nothing is written and the row says to
      search again.
- [ ] Find files with a file-name pattern (e.g. `\.dat$`): only matching
      names are read; an invalid pattern such as `(` is refused before
      anything is read. On a large folder the progress window counts folders
      and files while listing, then fills by bytes read with the file name,
      time taken and time left; Stop ends the search, and the status line
      says what was listed, read and found.
- [ ] "Scan directories…" (Ctrl+Shift+D) lists the directories of
      `lab.scan_directory` with their schedule. As `test_rw` the top line says
      the list is read-only and every control that writes is disabled. As the
      schema owner: New (Ctrl+N), choose a root and a layout, a path, an
      interval of 1 hour and hours `01:00` to `05:00`, Ctrl+S: the directory is
      listed in `report` mode and selected. A start such as `25:00` is refused
      under the form and nothing is written; a path nested in another
      directory's is refused with the database's message. After a run of
      `tools/import_nas_files.py` on it, the Runs tab lists the run, "Held
      files" lists what is held with its reason code, and its root, path,
      layout and time zone are disabled with a tooltip.
- [ ] Ctrl+? lists the shortcuts.
- [ ] "Custom SQL" tab runs a `SELECT`/`WITH` query and **rejects** a write.
- [ ] Closing the window persists preferences (reopen: fields remembered, password not).

```matlab
delete(app);
```

**Pass:** all boxes tick. The GUI is a thin front end over the class, so if §2
passed, failures here are UI-layer issues (form specs, filter WHERE building),
not data-layer.

---

## 4. Test the web dashboard

The dashboard has no backend and does not touch Postgres, so it can be tested
independently:

```powershell
python -m http.server 8777 --directory web    # matches the lab-web launch config
```

Open <http://localhost:8777/lab-dashboard.html> (or just double-click the file;
an internet connection is needed once to fetch Chart.js from its CDN).

**Pass:** the page renders all charts from `window.LAB_DATA`, the browser
console shows no errors, and controls/filters respond. Because data is generated
in-page by a fixed-seed mulberry32 PRNG, the charts are deterministic across
reloads.

### 4.1 The forms page

The forms page needs its server and a database (`lab_test` after §1.4, with a
member login mapped to a person):

```powershell
psql -U postgres -d lab_test -c "CREATE ROLE dev_member LOGIN PASSWORD 'devpass' IN ROLE lab_rw"
psql -U postgres -d lab_test -c "INSERT INTO lab.person (full_name, db_login) VALUES ('Dev Member', 'dev_member')"
# PGUSER is only the login the server rewrites waiting CSV files with;
# members sign in on the page with their own.
$env:PGUSER = "postgres"; $env:PGDATABASE = "lab_test"
python web\forms\server.py --csv-root C:\temp\forms-csv --insecure-cookie
# open http://127.0.0.1:8779/ and sign in as dev_member
```

**The browser check.** `tests/check_forms_page.py` uses the page as a person
does, in a headless browser (no window opens), and CI runs it (job
`forms-page`). It needs psycopg and Playwright, and a database of its own
with the schema and the grants; it starts a forms server of its own on a
free port, so the one above need not run. Run it as a superuser: it creates
two throw-away member logins and drops them at the end.

```powershell
pip install "psycopg[binary]" playwright
createdb -U postgres lab_formspage
psql -U postgres -d lab_formspage -X -q -f design_docs/schema.sql -f design_docs/grants.sql
$env:PGUSER = "postgres"; $env:PGDATABASE = "lab_formspage"
python tests\check_forms_page.py --channel msedge
dropdb -U postgres lab_formspage
```

`--channel msedge` (or `chrome`) uses the browser that is installed; without
it the check uses Playwright's own Chromium, which `playwright install
chromium` downloads once. The PostgreSQL server must ask the member logins
for their password (`scram-sha-256`, the installer's default, not `trust`):
with `trust` a wrong password signs in and the first check fails.

**Pass:** one `ok` line per check and, last, `check_forms_page: OK (...)`. On
Linux and macOS the check of a CSV file locked as Excel locks it is skipped.
`--only a,b` runs some of the checks, `--visible` shows the browser,
`--work-dir DIR` keeps the server's log and the CSV files, and `--forms-js
FILE` serves another `forms.js` (the one from before a change: a new check
must fail with it).

Each item below says whether the browser check covers it. Work through the
rest by hand; a covered item is still worth a look after a change to how the
page is laid out, which the check does not see. Open the page at `127.0.0.1`
or `localhost`: the copy that lets it open while the server is down (a
service worker) needs HTTPS or one of those, and the page says on its
*Unsent* tab when it cannot keep one.

- [ ] *(browser check)*
      Templates → New template: add a number field with units and a
      minimum, a choice and a required yes/no; add a subject variable to *Top
      of the form*. *Checks* says there are no problems; Ctrl+S publishes
      version 1.
- [ ] *(browser check)*
      Enter data: Ctrl+K, find a subject, add the template for it, fill it
      in, Ctrl+S. The entry is listed, and
      `C:\temp\forms-csv\<project>\<subject>.csv` has the row, with the
      number exactly as typed (`1350.50`).
- [ ] *(browser check)*
      Type `1e3` in the number field: it is refused with the reason.
- [ ] *(by hand)*
      Layout, in a full-width window: numbers, dates, times and yes/no sit
      four to a row in the template's order, one-line text takes two
      columns, several-line text and the note the whole row, and the labels
      and boxes of one row line up. Narrow the window to phone width: one
      field per row. Type `1e3` in a number field and then click a radio
      button in the row below: the button is chosen although the message
      makes the row taller. On a form longer than the window, Save stays at
      the bottom of the window.
- [ ] *(browser check, except the wait of two minutes and the CSV)*
      Stop the server, then save an entry. The page says the server cannot
      be reached and the *Unsent* tab counts 1. Start the server again, and
      within two minutes, or at once with *Send now*, the count drops to 0
      and the entry is in the CSV, once.
- [ ] *(browser check, except Ctrl+K while offline)*
      Offline (forms.md §7.1, §7.2): the *Unsent* tab says the page is kept
      in this browser. Open a subject and its form, stop the server and
      reload: the page opens, signed in, with the banner *Offline … as
      dev_member, until …, Using templates and subjects as of …*, and the
      form says it is the copy read at that time. Ctrl+K finds the subject
      among those opened here. Save an entry: it is kept. Start the server
      (its sessions are gone), wait at most a minute: the page asks you to
      sign in; sign in, and the entry is sent.
- [ ] *(browser check, by moving the page's clock to the stated end; the reload by hand)*
      The end of the sign-in: start the server with `--idle-minutes 1`,
      sign in, open a form, stop the server. An entry saved within the
      minute is kept; one saved after the time the banner gives is refused
      with *Your sign-in ended at …*, and the form keeps what was typed.
      Reload: the page opens on the sign-in, saying the sign-in ended.
- [ ] *(browser check)*
      Import (forms.md §7.3): with an entry waiting, *Download (JSON)*,
      *Discard* it, then Ctrl+O and choose the file: *Added 1*, and the
      entry is *imported*, held; *Send now* does not send it. Import the
      same file again: *Unchanged 1*. Change a value in the file in an
      editor and import it: *Refused 1*, *other content; it is not written
      over*. *Check and send imported* shows the subject form as the
      database has it, with the values; *Send 1* sends it.
- [ ] *(browser check)*
      Sign out, stop the server, reload: the page opens on the sign-in, not
      signed in, and the browser's IndexedDB (developer tools, Application)
      has nothing under `caraslab-forms-context`.
- [ ] *(browser check)*
      Correct an entry and change a note (Ctrl+E on the row): the CSV shows
      the current values, and *history* lists both notes.
- [ ] *(browser check on Windows, with the file locked as Excel locks it)*
      Open the CSV in Excel and save an entry: the page says the file is
      waiting; close Excel and within a minute the file is rewritten.
- [ ] *(browser check: the tag list, the picker, saving, taking a tag off the row; the rest by hand)*
      Tags: Templates → *Tags*: type `Hardware Issue`; it is refused with
      the reason and *Use hardware_issue* is offered; choose it and *Add
      tag*. Edit a template, add an existing tag and a new one under *Tags
      on every entry*, publish, and use *Use vN* on a subject's form. Enter
      data: the form's tags are in the *Tags* field, outlined; the box
      lists the existing tags, `hard` + Enter chooses `hardware_issue`, and
      text that matches no tag adds nothing and says where a tag is made.
      Save: the entry's row shows the tags and the CSV has them under
      `Tags`. *Tags* on the row takes one off and adds another without a
      correction; *Correct* brings the tags back into the form. In MATLAB,
      `db.getEvents(Tags="hardware_issue")` finds the entry.
- [ ] *(browser check, except a corrected value)*
      Plot: with three or more entries on a form, *Plot over sessions*
      draws the number field, one point per entry in order of session time,
      and the point's box shows the value exactly as typed. Save another
      entry: the plot gains a session. Correct a value: the point moves;
      withdraw an entry: it is gone and the later sessions move down one.
      Add the template to a second subject and enter two sessions; back on
      the first subject, *All subjects* draws the second as a grey line and
      *Mean of subjects* the mean, with n under the axis; check one mean by
      hand against *Values*. Choose a yes/no field: dots on Yes / No, and no
      comparison is offered. Alt+P goes to the plot from anywhere on the
      page, and ← → read it session by session. Fold the plot, reload: it
      stays folded.
- [ ] *(browser check: the refusals, a new value with a note, a change made elsewhere meanwhile; the rest by hand)*
      Baseline weight: on a subject with a weight and a baseline, and a
      form whose top shows *Latest weight*, type a value in a field, then
      *Change…* on the subject's card. The dialog shows the current
      baseline, the latest weight and every earlier value. `1e3` and `0` are
      refused with the reason; `68.40` with a note and Enter saves: the card
      and the % of baseline at the top of the form change at once, the
      typed value is still there, and *Change…* again lists `68.40` first,
      with the note. With the dialog open, set the baseline from MATLAB
      (`setVariable("subject", id, "baseline weight", 70)`), then save in
      the dialog: it refuses and shows `70`.
- [ ] *(browser check: the colours and percentages at each value, and `55` after a reload; the rest by hand)*
      Weight against the baseline: build a template with a number field in
      `g` and tick *Body weight* (ticking it on a second field unticks the
      first); add it to a subject whose baseline is `70`. In the weight
      box, type `59.5`: the card shows *85.0% of baseline* and no colour;
      `59.49`: orange, *84.99%*, *below 85% of baseline*; `56`: red, *80.0%*,
      *80% of baseline or lower*; `1e3` or an empty box: back to the latest
      on record. Set the session time before the latest weight on record:
      the card ignores the typed value. Save `55`: the card stays red after
      a reload, and *Latest weight* at the top of the form shows `55 g ·
      78.6% of baseline`. Record a later weight of `66` in MATLAB's
      husbandry grid and reopen the subject: the card is no longer coloured.
      On a database where `baseline weight` was defined without units
      (`setVariable("subject", id, "baseline weight", 70)` before anything
      else), the card still colours, and says *the baseline has no units:
      taken as g*.
- [ ] *(browser check, in SQL)*
      `checkIntegrity()` in MATLAB (or `SELECT * FROM lab.fn_check_integrity()`)
      reports no `observation_invalid`.

### 4.2 Project and subject pages

In `lab-dashboard.html` (synthetic data), and again in the live dashboard
after §4.1 has made entries (`python web/live/server.py`, `lab_test`):

- [ ] The Overview tab lists every project as a link. *Cortical AM coding*
      says "+3 through a form". Its page lists 16 subjects; the three of
      *Gerbil AC plasticity* say "via Hearing screen" and link their own
      project. Type part of an ID in the page's subject search: the table
      narrows; an ID opens the subject's page, a row the quick look.
- [ ] Back returns to the dashboard with the tab and filters it had. A
      Ctrl-click on a project or subject link opens it in a new tab.
- [ ] `g`, type `gerb04`, ↓, Enter: that subject's page. Its header lists
      both projects of a guest subject (e.g. GERB041) as links.
- [ ] Plot: *ABR threshold — on Hearing screen entries*. On the project's
      page, tick *Mean of subjects*: diamonds with n under the axis;
      open *Values* and check one mean by hand (it has two more decimals
      than the values). Choose a subject under *Highlight*. Hover: the box
      gives the value as stored, its time and label, the mean, and the
      nearest other subject. Switch to *Date*: the mean is switched off and
      says why. Reload: the same plot (its choices are in the URL).
- [ ] On a subject's page, a session without a value of *Probe depth* is a
      gap in the line; a text variable (*Headcap condition*) is dots, and
      the compare boxes are off. `p` goes to the plot; with it focused,
      ← → Home End read it.
- [ ] In the live dashboard, correct a form entry and withdraw another
      (§4.1): the plot shows the corrected value, the withdrawn entry is not
      counted and the later ones move down one, as in the forms plot; with
      *Active only* off, the subject's *Form entries* table lists both
      old rows, marked.
- [ ] The project's CSV export has the guest subjects (`in_project`), their
      entries on its forms and a *Forms* section.
- [ ] Dark theme (`t`) and a phone-width window: nothing runs off the side.

---

## 5. Full local acceptance checklist

Run top to bottom against `lab_test` before you deploy to a server:

- [ ] `schema.sql` loads clean with `ON_ERROR_STOP=1`.
- [ ] Schema objects present (`\dt`, `\dv`, `\df` in the `lab` schema).
- [ ] `UPDATE`/`DELETE` on an immutable row are rejected by `fn_forbid_mutation()`.
- [ ] `test_rw` (a login in `lab_rw`) can `SELECT`/`INSERT`, cannot `UPDATE` an
      event, and is resolved by `lab.fn_current_person()`; `tests/roles_test.sql`
      passes on a fresh scratch database (§1.4).
- [ ] Backup, `--check` and restore succeed, and `check_backup_restore.py` /
      `check_verify_artifacts.py` / `check_lab_data.py` print OK (§1.5).
- [ ] `check_clients.py` prints OK, and the Python and R clients' tests pass
      against their scratch databases (§1.6).
- [ ] MATLAB `ver` / `Database_Toolbox` / `exist('postgresql')` all check out.
- [ ] `CarasLabDB(...)` connects to `localhost`/`lab_test` and `isOpen()`.
- [ ] `carasLabDB_demo.m` runs end-to-end; lineage and supersede work.
- [ ] Every event type inserts and retrieves.
- [ ] Tags: `setTag` replaces a `stage`, `findByTags` / `Tags=` find it, and a
      superseded event's correction carries its tags.
- [ ] Variables: `setVariable` then `getVariables` shows the value, a second
      `setVariable` updates it (`History=true` shows both), and a superseded
      event's correction carries its variables; `retractEvent` hides an event
      from `getEvents`; `checkIntegrity()` returns a table.
- [ ] `runtests("tests/matlab")` passes with `CARASLABDB_MTEST_ADMIN` set (§2.7).
- [ ] Read-only SQL guard rejects a write from both the class and the GUI.
- [ ] `CarasLabDBApp` browses, filters, exports, adds, and supersedes.
- [ ] `lab-dashboard.html` renders with no console errors; the Tags filter
      (`#`) narrows the tables; the project and subject pages pass their
      checklist (§4.2).
- [ ] `check_forms_server.py` prints OK (§1.5), `check_forms_page.py`
      prints OK and the forms page passes the rest of its checklist (§4.1).
- [ ] `check_nas_import_parsing.py` and `check_import_nas_files.py` print OK
      (§1.5), and the "Scan directories" dialog passes its checklist item
      (§3).

---

## 6. Tear down the test rig

```powershell
dropdb -U postgres --if-exists lab_test
```

Because everything ran against `lab_test` on `localhost`, dropping that database
removes all test data. Nothing you did here touches a production `lab` database.

---

## 7. From local test to server deployment

Once the checklist in §5 is green, the same steps map onto the server with two
substitutions:

1. Create the **real** `lab` database instead of `lab_test`, owned by a
   non-superuser owner that applies `schema.sql` and `grants.sql`
   (`deployment-windows.md` §1.2–§1.3), and (for a shared
   server) enable network access — `listen_addresses`, `pg_hba.conf`, firewall —
   per `deployment-windows.md` §1.5.
2. Point MATLAB and the GUI at the server hostname/IP instead of `localhost`, and
   each person's own login (see `deployment-windows.md` §1.4).

Re-run the §2.3 connection smoke test and the §2.4 walkthrough (against a
**scratch** subject you can leave in place or supersede) from a researcher
workstation to confirm network + `pg_hba.conf` work end-to-end. Then seed the real
`person` and reference rows and hand it to users.

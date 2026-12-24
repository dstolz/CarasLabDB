# CarasLabDB MCP server (read-only)

A small Model Context Protocol (MCP) server that lets an LLM agent (e.g.
Claude Code/Desktop) query the CarasLabDB `lab` Postgres schema directly
during a conversation — "what recordings exist for subject SUBJ-ID-0421", "walk
the lineage of this artifact", "which artifact is this file", "how many
sessions does each animal have" — without opening MATLAB or the dashboard.

**This is a read-only tool.** There is no insert/update/supersede surface,
and writes are blocked in layers rather than by any single mechanism: no tool
writes or accepts SQL, the connection is opened read-only at the session
level, every query runs inside a rolled-back `SET TRANSACTION READ ONLY`
transaction, and
the server should connect as a login that inherits the `SELECT`-only group
role `lab_ro` (see [`design_docs/mcp-server.md`](../design_docs/mcp-server.md)
§2 and §5). On connecting it warns on stderr if its role can write.

It is an independent, read-only interface to the same `lab` schema, alongside
`web/` (the dashboards and the forms page) and the clients (CarasLabDB-client).
It shares no code with those — only the schema and the
env-var-driven connection convention already used by `web/live/server.py`.

## What's exposed

Read tools over the schema's tables, views and functions:

- **Reference/lookup**: `get_species`, `get_storage_roots`, `get_probes`,
  `get_viruses`, `get_rigs`, `get_pipelines`, `get_event_types`, `get_artifact_roles`,
  `get_acquisition_systems`.
- **Dimensions**: `get_persons` (includes `db_login`, the database login a
  person connects with), `get_projects`, `get_project_locks`, `get_project_members`,
  `get_project_artifacts`, `get_subjects`, `get_sessions`,
  `get_subject_current`.
- **Events**: `get_events` (filterable by type/subject/session/`supersedes`
  and an `occurred_from` / `occurred_before` range), `get_event_detail`
  (joins an event to its type-specific detail table), `get_retractions`
  (events and artifacts withdrawn as entered in error, with the reason).
- **Artifacts/provenance**: `get_artifacts` (also a `created_from` /
  `created_before` range, `checksum`, and file lookup by `storage_root_id`,
  `relative_path`, `relative_path_prefix` and `format`), `get_event_inputs`,
  `get_artifact_verifications` (the log, or `latest_per_file=True`),
  `get_artifact_lineage` (wraps `lab.fn_artifact_lineage`; follows
  corrections by default), `get_provenance_edges`.
- **Tags**: `get_tag_namespaces`, `get_tags`, `get_entity_tags`,
  `find_by_tags` (wraps `lab.fn_find_by_tags`). `get_events`,
  `get_artifacts`, `get_subjects`, `get_sessions` and `get_projects` also
  take `tags` / `any_tags` / `none_tags` lists (`namespace:value`; a bare tag
  means `tag:<x>`; `namespace:*` matches any tag in that namespace). A tag
  that cannot match (unknown, or not applicable to that kind) is an error.
  See [`design_docs/tagging.md`](../design_docs/tagging.md).
- **User-defined variables**: `get_variable_definitions`, `get_variables`
  (current values of an entity or of a variable across entities, or with
  `current_only=False` the full set/unset log), `find_by_variable` (entities
  by a current number — `equals`, `at_least`, `at_most` — or text value).
  Names are canonicalised by the database (`'Probe  Depth'` =
  `'probe depth'`); an unknown name is an error listing the defined ones.
  Numbers come back as exact decimal strings.
- **Counts**: `get_counts(question=...)` — exact counts for a fixed set of
  questions: `events_by_type`, `artifacts_by_role` (with total
  `size_bytes`), `subjects_by_project_species`, `sessions_per_subject`,
  `current_tags_by_tag`, `current_variables_by_variable`; optionally for one
  subject, project or entity kind.
- **NAS scan**: `get_scan_directories` (the directories the scheduled scan
  searches, with `mode`, `due_at`, `is_due`, `is_overdue`, `is_running`,
  `n_pending`, `n_held`), `get_scan_runs` (runs with their result; newest
  first) and `get_scan_files` (the scan memory: each file's latest state, or
  with `latest_per_file=False` the whole log).
- **Health**: `get_integrity_report` (wraps `lab.fn_check_integrity`, 16
  checks; empty means healthy).

Corrections and retractions: by default (`active_only=True`) every read uses
the `*_active` views, which leave out rows that a correction replaced and
rows that were retracted. With `active_only=False`, events and artifacts are
read from `lab.event_version` / `lab.artifact_version`, so each row carries
`is_current`, `superseded_by` and `is_retracted`. `get_event_detail` refuses
a superseded or retracted event by default, naming its successor or quoting
the retraction reason.

Every tool has named, typed parameters (no generic SQL/JSON blob) so the
tool's schema is a real source of field names for the calling LLM. No tool
accepts a table or column name, or SQL; every table, column and ordering the
server uses is a fixed allowlist in its source. An optional text filter sent
as the string `"null"` is matched as that text — only a JSON `null` or
leaving it out means "no filter".

Every list tool takes `limit` (default 200, max 1000) and returns
`{"row_count": n, "limit": n, "truncated": bool, ..., "rows": [...]}`, flags
first — there is no unlimited mode, and `truncated: true` tells the caller
the answer was cut off. The listings that grow without bound (`get_events`,
`get_artifacts`, `get_subjects`, `get_sessions`, `get_entity_tags`,
`get_variables`, `find_by_variable`, `get_artifact_verifications`,
`get_scan_runs`, `get_scan_files`) also
return `next_cursor`: pass it back as `cursor` with the same arguments for
the next page (keyset paging on the listing's stable order; `limit` still
caps each page).

The server is written for schema version 1 (`lab.schema_version`). Against a
database at another version it logs a warning and adds a `schema_warning`
string to every result, since its hard-coded column lists may then return
incomplete rows.

## Install

On Windows (PowerShell):

```powershell
cd mcp-server
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
```

On Linux/macOS: `python3 -m venv .venv && . .venv/bin/activate && pip install -e .`

This installs the `mcp` SDK (1.30 or later, below 2), `pydantic` and
`psycopg[binary]` (v3). To use `psycopg2` instead, install with the optional
extra: `pip install -e .[psycopg2]`.

## Configure

Connection settings come from the standard libpq environment variables —
same as `web/live/server.py`:

| Variable | Default |
|---|---|
| `PGHOST` | local socket / localhost |
| `PGPORT` | 5432 |
| `PGDATABASE` | `lab` |
| `PGUSER` | OS user — set it to the read-only login below |
| `PGPASSWORD` | (or `%APPDATA%\postgresql\pgpass.conf` on Windows, `~/.pgpass` elsewhere) |
| `PGTZ` | server default; set it (e.g. `America/New_York`) so a time-range bound without a UTC offset, such as `occurred_from="2026-09-01"`, means midnight in the lab's zone |

`PGDATABASE` is read at server start; if it is unset the server falls back to
`lab` (the production database) and logs a warning to stderr, so set it
explicitly.

Two options (`caraslabdb-mcp --help`): `--conninfo STRING`, a libpq connection
string (`service=lab_chat`, or `host=labserver dbname=lab user=lab_chat`) that
wins over the variables and may not hold a password; and
`--require-read-only-role`, which makes a login that can write an error on every
call instead of a warning. A program that starts the server on a workstation
uses both ([`design_docs/mcp-server.md`](../design_docs/mcp-server.md) §5, *A
desktop agent on a workstation*).

Every tool is annotated read-only (`readOnlyHint: true`). Values are exact:
`numeric` as a string with every digit, `json`/`jsonb` columns as their JSON
text.

### Read-only login

Give the server its own login that inherits `lab_ro`. `design_docs/grants.sql`
creates `lab_ro` as a group role (`NOLOGIN`) with `SELECT` on everything; apply
it, then create the login (PowerShell, from the repository root):

```powershell
psql -U postgres -d lab -v ON_ERROR_STOP=1 -f design_docs\grants.sql
psql -U postgres -d lab -c "CREATE ROLE lab_mcp LOGIN PASSWORD 'choose-one' IN ROLE lab_ro;"
```

Never make `lab_ro` itself a login: it is the shared group, and a login per
service is what the audit columns and `pg_stat_activity` show. Do not use
`lab_rw`, a login inheriting it, or a superuser — they can write (the server
logs a warning if they are used, and with `--require-read-only-role` refuses
them). For a scratch database, follow
[`design_docs/testing-locally.md`](../design_docs/testing-locally.md) §1 to
stand up `lab_test`, apply `grants.sql` there too, and pass
`PGDATABASE=lab_test` to the server in its MCP client config (below) — not as
a shell variable.

## Register with Claude Code (personal, not committed to the repo)

Register the server for your own Claude Code setup only — this does **not**
add a repo-tracked `.mcp.json`, so nothing changes for anyone else who
clones the repo:

```powershell
claude mcp add caraslabdb -e PGDATABASE=lab_test -e PGUSER=lab_mcp -- python -m caraslabdb_mcp.server
```

Pass the database with `-e`, which is stored in the server's config and
applied when Claude Code launches the subprocess. Setting `$env:PGDATABASE`
in the shell you run `claude mcp add` from does **not** carry into that
subprocess — a server registered that way connects to production `lab` while
you believe it is on `lab_test`. Use `-e PGDATABASE=lab` once you're happy
with it.

(Run this from inside the activated `.venv`, or use the venv's absolute
`python.exe` path, e.g. `C:\src\CarasLabDB\mcp-server\.venv\Scripts\python.exe`,
if Claude Code is launched from a shell where the venv isn't active.)

To remove it: `claude mcp remove caraslabdb`.

## Verify

1. Stand up `lab_test` per `design_docs/testing-locally.md` §1 and seed a
   bit of data (the manual steps there).
2. Smoke-test tools directly with the MCP Inspector before wiring up a full
   conversation:
   ```powershell
   npx @modelcontextprotocol/inspector python -m caraslabdb_mcp.server
   ```
3. Or register via `claude mcp add` (above) and ask Claude things like "what
   sessions exist for subject X" or "show me the lineage of artifact Y".
4. Confirm the identifier allowlists hold: `get_artifact_lineage` with a
   `direction` outside `up`/`down`, or `get_counts` with an unknown
   `question`, should raise a clear error before any SQL runs.
5. Confirm results are bounded: `get_events` with no filters against more
   than 200 events should come back with `truncated: true` and a
   `next_cursor`, not the whole table; `limit=-1` should raise a clear error.

## Tests

```powershell
pip install -e .[test]
python -m pytest tests                                         # unit tests only
$env:CARASLABDB_TEST_DB = "lab_test"; python -m pytest tests   # plus integration
```

(On Linux/macOS: `CARASLABDB_TEST_DB=lab_test python -m pytest tests`.)

The unit tests need no database. The integration tests run only when
`CARASLABDB_TEST_DB` names a scratch database with `design_docs/schema.sql`
applied. They connect with the usual `PG*` variables as a login that can
INSERT, because they seed their own rows (keyed by a random suffix, so they
can be re-run). The read-only-role test also needs `grants.sql` applied and a
login that may create roles; it skips itself otherwise. CI runs both
(`.github/workflows/tests.yml`).

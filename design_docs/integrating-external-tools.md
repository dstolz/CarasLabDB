# Integrating External Tools with CarasLabDB

This guide is for anyone — a person or a coding agent — who connects a
repository other than this one to the lab database: an acquisition toolbox
(EPsych, ephys_analysis), an analysis pipeline, a student's scripts, a lab
app. It says how such a repository depends on CarasLabDB (§1, §2), which
interface it uses (§3), and how it reads (§5) and writes (§6). §7 is a block
of instructions to copy into a consuming repository's `CLAUDE.md` /
`AGENTS.md`.

The rules in [overview.md](overview.md) and
[database-design.md](database-design.md) apply to every client; this guide
does not repeat them, it says what they mean for a repository outside this
one.

---

## 1. Two rules

**1. CarasLabDB is never a submodule.** Not a git submodule, not a subtree,
not a vendored copy of `+labclient/`, `@CarasLabDB/`, `python/` or `r/`, and
not files copied into another repository "for convenience". A computer has
**one** CarasLabDB checkout (or one installed Python / R package), shared by
every tool on it. The reasons are not stylistic:

- **One setup per computer.** `+labclient` keeps one settings struct
  (MATLAB preference group `CarasLabDBClient`), one password in the MATLAB
  vault and one outbox folder (`%LOCALAPPDATA%\caraslabdb\client`). Two
  toolboxes on one computer share that outbox (the shared-outbox rule in
  [CLAUDE.md](../CLAUDE.md) and the README's "The shared client"). Two copies
  of the package on one MATLAB path shadow each other: which one runs depends
  on path order, and a record written by one version is sent by the other.
- **One version of the rules.** The package and the clients hold a record to
  the database's rules before it is sent (`labclient.Bundles.problems`, the
  clients' `column_value`, `Roots.pathProblem`). A pinned copy keeps the
  rules of the day it was copied; the database does not.
- **Compatibility is checked against the default branch.** CI's `consumers`
  job reads each consuming toolbox's code against this repository's
  `+labclient` (`tests/check_consumers.py`). A toolbox calling its own copy
  is invisible to that check.

**2. CarasLabDB is not customized for any one repository.** No fork for a
toolbox, no branch per toolbox, no toolbox-specific table, column, function,
privilege, method or option. `+labclient` may not name a toolbox, its
classes or its files, in code or in comments; a toolbox reaches it only
through the generic hooks (`labclient.Sync.registerTool`). When a tool needs
something CarasLabDB does not have, the change is made here, in a general
form any tool could use, through a pull request to this repository (§4).

What a consuming repository *may* hold: its own code that calls the
interface, its own tool hooks, its own tests (against `labclient.FakeBackend`
or a scratch database), and a statement of the interface version it needs.

## 2. How a repository depends on CarasLabDB

### MATLAB (`+labclient`, `@CarasLabDB`)

The person who sets up a computer clones this repository once, at a fixed
place, and puts it on the MATLAB path themselves (Set Path, or `addpath` in
their own `startup.m`):

```matlab
addpath("C:\src\CarasLabDB");   % the repository root: @CarasLabDB, @CarasLabDBApp, +labclient
savepath                        % or the addpath line in startup.m
```

A toolbox does **not** ship the package, `addpath` a copy of its own, or
`git clone` CarasLabDB into its own folder. It checks, once, where it decides
whether the database can be used, and works without it when it is absent or
too old:

```matlab
ok = exist("labclient.Api", "class") == 8;          % a package from before versions has none
why = "The CarasLabDB checkout is not on the MATLAB path.";
if ok; [ok, why] = labclient.Api.atLeast(9); end    % the version this toolbox was written for
if ~ok
    warning("mytoolbox:noLabDB", "Lab database disabled: %s", why);
    % carry on without recording; never error because of the database
end
```

`labclient.Api.Version` goes up by one whenever something a toolbox can call,
or what a call means, changes; the class's help lists what each version
added. Raise the number a toolbox asks for when it starts using something a
later version added. Updating is `git pull` in the one checkout.

### Python

Declare the client as a dependency; do not copy its source:

```toml
# pyproject.toml of the consuming project
dependencies = [
  "caraslabdb @ git+https://github.com/dstolz/CarasLabDB.git#subdirectory=python",
]
```

```sh
pip install "caraslabdb @ git+https://github.com/dstolz/CarasLabDB.git#subdirectory=python"
```

A pin to a commit (`...CarasLabDB.git@<commit>#subdirectory=python`) is
acceptable where a project needs a reproducible environment. It is still a
dependency, not a copy, and it fails loudly when it falls behind: the client
reads the database's schema version at connection and refuses a version it
was not written for (`allow_schema_mismatch` exists for reading an old
database, not for writing through an old client).

### R

```r
remotes::install_github("dstolz/CarasLabDB", subdir = "r/caraslabdb")
```

In a package's `DESCRIPTION`: `Imports: caraslabdb` and
`Remotes: dstolz/CarasLabDB/r/caraslabdb`. The same schema-version check
applies.

### LLM agents that only read

Register the read-only MCP server ([mcp-server.md](mcp-server.md) §6) in the
agent's own configuration, connected as a login that inherits `lab_ro`. A
consuming repository does not commit a `.mcp.json` that names a database
login or password.

## 3. Which interface to use

| The tool | Uses | Why |
|---|---|---|
| A MATLAB toolbox that records during acquisition or analysis, when the server may be off or out of reach (EPsych, ephys_analysis) | `+labclient` (`Bundles`, `Outbox`, `Sync`, `DB`) | Nothing waits for the database and nothing fails because of it: every record goes to the outbox first and is sent once, keyed by id and digest. |
| A MATLAB script or app run while the database is reachable | `@CarasLabDB` | Typed reads and writes, corrections, tags, variables. |
| A Python or R pipeline or analysis | `caraslabdb` (Python / R) | The MATLAB class's methods in `snake_case`, the same SQL ([python-r-clients.md](python-r-clients.md)). |
| An LLM agent answering questions about the data | The MCP server | Read-only by construction: no write tool, a `lab_ro` login, every query in a rolled-back read-only transaction. |
| Data entry by hand at the bench | The forms page ([forms.md](forms.md)) or the MATLAB app | Not from a tool's own code. |
| Registering files already on the NAS | `tools/import_nas_files.py` | Run by the administrator; a tool does not write its own scanner. |

A tool never opens its own connection to send `INSERT` / `UPDATE` /
`DELETE` statements to `lab` tables. The write paths in §6 are the only
supported way in; the database refuses much of the rest, and what it does not
refuse can still be wrong in ways its integrity checks report later.

**Logins.** Every person connects with their own login (a member of
`lab_rw`; `lab_ro` to read only). There is no shared write login and a tool
must not create, document or ask for one. A password lives in the MATLAB
vault (`labclient.Secrets`), the PostgreSQL password file (`pgpass.conf` /
`~/.pgpass`) or the environment of the person's own session, never in a
repository, a committed config file or a log.

## 4. When CarasLabDB lacks something a tool needs

1. Check whether it is there under another name: the MATLAB class's methods
   (`methods CarasLabDB`, `help CarasLabDB/<method>`), `labclient.Api`'s
   help, [python-r-clients.md](python-r-clients.md), and, for data,
   variables ([variables.md](variables.md)) and tags
   ([tagging.md](tagging.md)), which hold most per-project values without a
   schema change.
2. If it is missing, open an issue or a pull request **on this repository**
   describing the need in general terms. The change follows
   [CLAUDE.md](../CLAUDE.md): the schema change in `schema.sql` with its
   tests, the method in all three clients (`tests/check_clients.py`), a
   `+labclient` change with `labclient.Api.Version` raised by one and a line
   added to its list.
3. Until it is merged, the tool works without it. It does not patch its copy
   of CarasLabDB, because it has none.

**A new consuming MATLAB toolbox.** Add its repository to the `consumers`
job in `.github/workflows/tests.yml` (one pull request here), so every change
to `+labclient` is checked against its calls. The job clones without a
token, so the toolbox's repository must be public. Run the check yourself
before that:

```sh
python tests/check_consumers.py /path/to/the/toolbox
```

## 5. Reading the database

Through a client, the MCP server, or (for SQL a client does not cover) a
read-only query. Rules that keep a reading correct:

- **Active rows by default.** `get*` methods read the `*_active` views:
  rows neither superseded nor retracted. Ask for history explicitly
  (`ActiveOnly=false` / `active_only=False`); the history views carry
  `superseded_by`, `is_current` and `is_retracted`. Never treat a superseded
  or retracted row as current.
- **Current state is a view, not a column.** Current tags are
  `lab.tag_current`, current variable values `lab.variable_current`, form
  entries `lab.observation_active`, a file's state
  `lab.artifact_disposition_latest` / `lab.artifact_present`, a subject's
  protocol `lab.protocol_assignment_current`. "Latest" in every log is the
  latest **id**, never the latest timestamp.
- **Two times per event.** `occurred_at` is when it happened, `recorded_at`
  when the row was written. Filter and sort experiments by `occurred_at`.
  Both are `timestamptz`: compare instants, not local wall-clock text.
- **Numbers and values keep their digits.** Variable values and form
  values are stored as the text typed; read them as text (or Python
  `Decimal`), not through a float, when the exact value matters. Do not
  round, reformat or convert units when reporting; say what the units are
  and leave a value without units as it is.
- **Filters.** Tags through the clients' `Tags=` / `AnyTags=` / `NotTags=`
  (or `lab.fn_tag_match`), after `lab.fn_tag_filter_problems` says the
  filter is valid, so a mistyped tag is an error and not an empty result.
  Paths through `RelativePath=` / `PathPrefix=` (compared as
  `lab.fn_normalized_path` writes them; prefixes with `starts_with`, never
  `LIKE`). Provenance through `artifactLineage` /
  `lab.fn_artifact_lineage`, which resolves corrections by default.
- **Bounded reads.** Ask for what you need (subject, session, type, time
  range) rather than whole tables; the MCP server's tools are limited to
  1000 rows and say when a result is truncated — report that, do not present
  a truncated result as complete.
- **Raw SQL** only through `runReadOnlyQuery` / `run_read_only_query` or a
  `lab_ro` login, one statement, reading the views above. Table and column
  names come from the schema ([database-design.md](database-design.md),
  `schema.sql`), never from text a user or another program supplied.

## 6. Writing to the database

- **Only through the write paths.** Client methods (`add*`, `recordEvent`,
  `supersede*`, `retract*`, `setTag` / `addTag`, `setVariable`,
  `assignProtocol`, ...) or the database functions they call (`lab.fn_tag`,
  `lab.fn_set_variable`, `lab.fn_retract`, `lab.fn_record_observation`,
  `lab.fn_assign_protocol`, ...). From a toolbox that may be offline, through
  `labclient.Bundles` and the outbox.
- **Nothing is edited in place.** Events, artifacts and the logs cannot be
  updated or deleted (triggers refuse it). A wrong value is corrected with a
  superseding row (`supersedeEvent` / `supersedeArtifact`), which carries
  inputs, files and tags; a row entered in error is retracted with a reason
  (`retractEvent` / `retractArtifact`). A file that was moved, replaced or
  deleted gets a disposition (`addArtifactDisposition`,
  `recordArtifactMove`), not a correction. Do not try to work around a
  refusal; report the database's message.
- **Never send the stamped columns.** `recorded_login`, `created_login`,
  `verified_login`, `applied_login`, `set_login` and the others are set by the
  database from the session's login. The person columns (`recorded_by`, ...)
  come from the client's current person.
- **Send-twice safety.** A tool that may send a record more than once mints
  the ids itself (UUIDs: `EventId=`, `ArtifactId=`, `SessionId=`) and uses
  `recordEvent` / `record_event` with a digest of the record: the same id and
  digest is `existing`, another digest `idConflict`. Mint an id once per
  record and keep it with the record; never derive a new one on retry.
- **Exact values.** Every time with its zone (the Python client and
  `recordEvent` refuse an unzoned time; other MATLAB methods read it as the
  workstation's local time). Numbers as the client sends them (shortest
  round-trip decimal); a value that is already text from a file or the
  database is passed as that text. JSON text through `jsonText` /
  `JsonText` / `json_text`, not re-encoded.
- **Files.** A path is relative to its storage root, printable ASCII
  without `< > : " | ? *` (`labclient.Roots.pathProblem` says why one is
  not). The checksum is the file's SHA-256 as 64 lower-case hex characters,
  computed from the file (`fileChecksum` / `file_checksum`,
  `addArtifactFromFile`), never made up.
- **Subjects and people are not guessed.** Do not create a subject, project
  or person to make a record go through; a record for a subject the database
  does not have is held for a person to resolve (`+labclient` does this).
- **One transaction per logical record.** The clients do this for every
  write of more than one statement. Do not catch a database error inside a
  transaction and continue.
- **Tags and variables** are written through their write paths with names
  in the canonical form; an entry made on a form takes existing tags only.

## 7. Instructions for coding agents

Copy this block into the `CLAUDE.md` or `AGENTS.md` of a repository that
uses CarasLabDB, adjusted for the interface it uses (§3).

```markdown
## Lab database (CarasLabDB)

This repository uses the lab database through CarasLabDB
(https://github.com/dstolz/CarasLabDB). Its guide for tools like this one is
design_docs/integrating-external-tools.md there; read it before changing
anything that reads or writes the database.

- CarasLabDB is a dependency, never part of this repository: do not add it as
  a git submodule or subtree, copy its files (+labclient, @CarasLabDB,
  python/, r/) here, or add it to this repository's path from a copy of its
  own. MATLAB finds it on the path the person set; Python and R install it
  as a package.
- Do not change CarasLabDB to suit this repository, and do not edit the
  CarasLabDB checkout on this computer. If something is missing, say so and
  propose a general change to CarasLabDB as a separate pull request there.
- Use the interface in CarasLabDB's guide §3: +labclient (outbox) for
  recording from MATLAB toolboxes, @CarasLabDB or the Python/R `caraslabdb`
  client otherwise, the read-only MCP server for questions about the data.
  Never write SQL that INSERTs, UPDATEs or DELETEs lab tables.
- Reading: active rows by default; history only when asked; latest by id,
  not by time; values as stored text, never rounded, reformatted or
  converted; report a truncated result as truncated.
- Writing: corrections supersede, mistakes are retracted with a reason,
  nothing is edited in place; ids minted once per record and reused on
  retry; times with their zone; checksums computed from the file; never
  create a subject, project or person to make a write go through; never send
  the *_login columns.
- Logins: each person's own login. Never create or ask for a shared login,
  and never write a password into code, config, tests or logs.
- Tests run against labclient.FakeBackend or a scratch database, never the
  lab's production database. Do not write to the production database unless
  the person has asked for that specific write.
- For MATLAB: require the interface version this code needs with
  labclient.Api.atLeast(n), and keep working (without recording) when the
  package is absent or older. Check calls into the package with
  `python tests/check_consumers.py <this checkout>` from the CarasLabDB
  checkout.
```

An agent working **in this repository** follows [CLAUDE.md](../CLAUDE.md)
instead; the rule against customizing CarasLabDB for one tool applies there
too.

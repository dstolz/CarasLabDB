# Performance and growth estimates

How large the database grows with daily use, and what grows faster than
the data: the weekly file checks, the live dashboard's page load and one
integrity check. Measured on 2026-12-20 against the schema as of that date
(schema version 1), and the weekly checks again after repeats of a result
were made counts (§3.1). Every figure below is marked as **measured** (on a
scratch database, method in §7), **computed** from measured figures and the
stated assumptions, or **assumed**. Re-measure after a schema change that
touches the tables or views named here.

The data files themselves are on the NAS and are not in the database; the
database holds a few rows of metadata per file. Nothing here is about the
NAS's own capacity, except the time it takes to read it back (§3.3).

## 1. Summary

| | Light (10 files/day) | Moderate (30 files/day) | Heavy (100 files/day) |
|---|---|---|---|
| Database on disk after 5 years | 0.10–0.12 GB | 0.28–0.33 GB | 0.81–0.98 GB |
| Database on disk after 10 years | 0.19–0.23 GB | 0.55–0.67 GB | 1.6–2.0 GB |
| The same, had every weekly check stayed a row (10 y; §3.1) | 1.9–2.3 GB | 5.8–7.0 GB | 19–23 GB |
| One weekly check run, 500 MB files over 1 GbE (5 y) | 22 h | 67 h | 223 h (longer than a week) |
| Dashboard payload after 5 years (JSON / gzip) | 82 / 12 MB | 229 / 33 MB | 645 / 92 MB |
| Dashboard payload passes 512 MB (§4.3) | after ~31 years | after ~11 years | after ~4 years |
| Integrity check `artifact_verification_failed` (§5) | quadratic once the planner switches plans: 1.9 s at 40,000 files, 533 s at 160,000 | | |

The database itself stays small and grows linearly with use. Three things
grow faster than the files do, or did:

1. **The weekly file checks** used to add one row per present file per run,
   so their rows grew with files × weeks (quadratically in time) and were
   about 90 % of the database at 10 years. A check that finds a file's latest
   result again is now counted as a repeat of it
   (`lab.fn_record_verification`, `lab.artifact_verification_repeat`), and
   the checks' share of the database is one row per file and result change
   (§3.1). Each run still re-reads every present file from the NAS, which at
   the heavy level outgrows a week (§3.3).
2. **The live dashboard** sends the whole history to the browser on every
   load; its payload grows linearly and meets hard limits of the browser and
   of PostgreSQL (§4).
3. **One integrity check, `artifact_verification_failed`**, changes plan
   between 40,000 and 160,000 files to one that is quadratic in the number of
   files; the dashboard's integrity summary then times out and is retried
   every 30 s (§5).

## 2. Usage levels and assumptions

**Assumed** (change them and recompute; §7):

| | Light | Moderate | Heavy |
|---|---|---|---|
| New data files per day | 10 | 30 | 100 |
| Husbandry weights per day | 20 | 40 | 80 |
| Form entries per day (5 fields + a note each) | 10 | 30 | 80 |

- Every day of the week counts; for a 5-day week multiply every growth figure
  by 5/7.
- A recording or analysis event produces about 4 files; a session about 8.
- Each file gets 2 tags and half a variable value; each event 1 tag.
- 5 % of events are later corrected (the correction re-points the event's
  ~4 files and carries their tags); 3 % of files are later replaced, moved or
  deleted (a disposition).
- The NAS importer writes 2 memory rows (`scan_file`) per file.
- `tools/verify_artifacts.py` runs weekly (the dashboard calls it overdue after
  192 h, `tools/task_status.py`) and checks every present file each run,
  through `lab.fn_record_verification`; a file's result changes rarely
  (the figures below count no change after its first check).

**Measured** bytes per row, indexes and TOAST included, after `VACUUM FULL`
(the lower bound; rows as written in use measured up to about 20 % more, and
the ranges in the tables are that lower bound and 1.2 × it):

| Row | Bytes | | Row | Bytes |
|---|---|---|---|---|
| `artifact` | 689 | | `tag_assignment` | 286 |
| `event` | 313 | | `variable_value` | 255 |
| `recording_event` | 261 | | `scan_file` | 347 |
| `analysis_event` | 418 | | `artifact_verification` | 205 (221 as written) |
| `husbandry_event` | 109 | | `event_input` | 155 |
| `observation_event` | 213 | | `session` | 349 |
| `artifact_disposition` | 238 | | `retraction` | 279 |
| `artifact_verification_repeat` | 92 (183 as written: updated in place each run) | | | |

**Computed** from those: one registered data file costs about 2.7 KB
(its row, its share of events, sessions and edges, tags, variables, scan
memory, corrections and its first check); one form entry about 2.1 KB (its
event and detail row plus 6 variable values); one husbandry weight about
0.4 KB.

### 2.1 Database size

**Computed** (lower bound – upper bound):

| | per day | 1 year | 3 years | 5 years | 10 years |
|---|---|---|---|---|---|
| Light | 55 KB | 0.02 GB | 0.06–0.07 GB | 0.10–0.12 GB | 0.19–0.23 GB |
| Moderate | 155 KB | 0.06–0.07 GB | 0.17–0.20 GB | 0.28–0.33 GB | 0.55–0.67 GB |
| Heavy | 456 KB | 0.16–0.20 GB | 0.49–0.59 GB | 0.81–0.98 GB | 1.6–2.0 GB |

"Per day" includes each new file's first check; the repeats of later checks
add one row per present file, about 92–183 bytes each (6, 19 and 62 MB at 10
years). A `pg_dump -Fc` backup **measured** 14.5 % of the tables' on-disk
size (it stores no indexes and compresses), so about 0.01, 0.04 and 0.12 GB
at 5 years. Not included: WAL archives and base backups for point-in-time
recovery (they depend on retention), the forms CSV files, and `row_history`
(one row per edit of a mutable record; small at normal edit rates).

## 3. The weekly file checks

### 3.1 Rows and disk

`verify_artifacts.py` records each check through `lab.fn_record_verification`.
A check whose result (status and observed checksum) differs from the file's
latest one is a row of `lab.artifact_verification`, dated when the result
was first seen; a check that finds the latest result again is counted
against that row in `lab.artifact_verification_repeat` (how many checks, the
latest time, by whom), which the view `lab.artifact_verification_latest`
reports as `verified_at`, `result_since` and `n_checks`. So the checks take
one log row per file and change of result plus one repeat row per file, and
grow with the files, not with the weeks. What is not kept is the time of
each check between the first and the last sighting of a result.

Before this (a row per check, which a raw `INSERT` into the log still is),
week *w* added about 7 × (files per day) × *w* rows. For comparison,
**computed** under that rule:

| | 1 year | 3 years | 5 years | 10 years |
|---|---|---|---|---|
| Light | 0.1 M rows, 0.03 GB | 0.8 M, 0.2 GB | 2.3 M, 0.5 GB | 9.2 M, 1.9 GB |
| Moderate | 0.3 M, 0.1 GB | 2.5 M, 0.5 GB | 6.9 M, 1.4 GB | 27.6 M, 5.7 GB |
| Heavy | 0.9 M, 0.2 GB | 8.3 M, 1.7 GB | 23.0 M, 4.7 GB | 92.0 M, 18.9 GB |

and now, **computed**, after 10 years: about 35,000, 106,000 and 353,000 log
rows (one per file) with as many repeat rows, 13, 39 and 131 MB in all.

The NAS importer records its first check of a file it registers with a plain
`INSERT`, as before: an unattended run only adds rows (`nas-import.md`), and a
first check is never a repeat.

### 3.2 Effect on the queries that read them

**Measured** at 40,000 files under the old rule, adding check rows (80,000 →
400,000 → 1.2 M → 5.0 M):

| Check rows | Table | Dashboard export | Integrity summary | Verifier's file query |
|---|---|---|---|---|
| 80,000 | 16 MB | 3.1 s | 4.6 s | 0.7 s |
| 400,000 | 85 MB | 3.4 s | 5.0 s | 0.9 s |
| 1.2 M | 246 MB | 3.6 s | 6.0 s | 1.3 s |
| 5.0 M | 1,053 MB | 4.9 s | 8.2 s | 2.0 s |

That is about 0.34 s (export), 0.58 s (integrity) and 0.20 s (verifier) per
million rows, which under the old rule would have added about +31 s, +53 s
and +18 s at 10 years heavy (an extrapolation beyond 5 M rows).

**Measured** under the new rule at 40,000 files with 80,000 log rows and a
repeat for every file: export 3.6 s, integrity summary 5.5 s, verifier's
query 0.85 s. The view's join of the repeats costs 15–20 % at the same size,
and these times no longer grow week by week. Recording a check through the
function **measured** 45–65 µs (40,000 checks in 1.7–2.6 s), next to the
seconds it takes to read a file.

### 3.3 Reading the NAS back

Each run reads every present file to its end to hash it. The run time is the
bytes present divided by the read rate. **Computed** hours for one run; the
mean file size and the read rate are **assumed** (110 MB/s is about what
1 Gb Ethernet delivers, 500 MB/s a 10 Gb link to a fast NAS); 168 h is a
week:

| | Present files | 100 MB @ 110 | 100 MB @ 500 | 500 MB @ 110 | 500 MB @ 500 | 2 GB @ 110 | 2 GB @ 500 |
|---|---|---|---|---|---|---|---|
| Light, 5 y | 17,700 | 4 | 1 | 22 | 5 | 89 | 20 |
| Light, 10 y | 35,300 | 9 | 2 | 45 | 10 | 178 | 39 |
| Moderate, 5 y | 53,000 | 13 | 3 | 67 | 15 | 267 | 59 |
| Moderate, 10 y | 105,900 | 27 | 6 | 134 | 29 | 535 | 118 |
| Heavy, 5 y | 176,500 | 45 | 10 | 223 | 49 | 892 | 196 |
| Heavy, 10 y | 353,100 | 89 | 20 | 446 | 98 | 1,783 | 392 |

Where a run takes longer than a week, the next run starts before it ends
(the verifier takes the files checked longest ago first, and `--limit N` and
`--older-than-days N` bound a run), and the NAS is read continuously. The
real mean file size of the lab's data is the input that decides this; it is
not known here.

### 3.4 What is left (not decided)

The NAS is still read end to end at every run. Checking a rotating share of
the files each run (`--limit`, `--older-than-days`) so that a full pass takes,
say, a quarter would bound the reading; the repeats keep each file's latest
check time either way.

## 4. The live dashboard

### 4.1 Measured

`web/live/server.py` runs `lab_data.sql`, which exports every row of history
as one JSON object, and the page parses all of it (`r.json()`).
**Measured** on two databases of the same make-up (method in §7), with the
page in headless Chromium on the same machine as the server (no network
time):

| | Files | Events | JSON | gzip (sent) | Export | Page's JS memory | Load, payload cached |
|---|---|---|---|---|---|---|---|
| A | 40,000 | 31,000 | 53.4 MB | 7.6 MB | 3.1 s | 83 MB | 0.6 s |
| B | 160,000 | 120,000 | 213 MB | 30.3 MB | 7.5 s | 273 MB | 2.5 s |

A first load waits for the export (and, the very first time after the server
starts, for the integrity summary, §5): 6.8 s at A, 125 s at B, where the
integrity summary hit the server's 120 s statement timeout and the page came
without it. The server runs the export again only when the database has
changed (or once it is an hour old), so the first load after a change pays the
export time (these figures were measured before that, with a 5 s cache). Over the network add the gzip size at the link's rate (30 MB is
about 2.5 s at 100 Mb/s).

### 4.2 Projected

**Computed** from the per-row JSON sizes (703 bytes per file row, 495 per
event, 246 per tag change, 270 per variable value, 308 per session) and the
two measured points (export ≈ 0.0275 s/MB + 1.6 s; memory ≈ 1.19 × JSON + 20 MB):

| | 1 year | 3 years | 5 years | 10 years |
|---|---|---|---|---|
| Light | 16 MB JSON, 2.1 s, 39 MB | 49 MB, 3.0 s, 78 MB | 82 MB, 3.9 s, 117 MB | 164 MB, 6.2 s, 215 MB |
| Moderate | 46 MB, 2.9 s, 74 MB | 138 MB, 5.4 s, 183 MB | 229 MB, 7.9 s, 292 MB | 459 MB, 14.3 s, 565 MB |
| Heavy | 129 MB, 5.2 s, 173 MB | 387 MB, 12.3 s, 480 MB | 645 MB, 19.4 s, 787 MB | 1,291 MB, 37 s, 1,554 MB |

(JSON, export time, the page's memory; gzip is about 14 % of the JSON.)

### 4.3 Hard limits (not reached in these measurements)

- **The browser.** The page reads the answer with `r.json()`; V8 (Chrome,
  Edge) cannot hold a string longer than about 512 M characters, so a payload
  above about 512 MB is expected to fail to load. At the rates above that is
  after about 4 years at the heavy level and about 11 at the moderate one.
  Memory of 0.5–1.5 GB in one tab is a problem on ordinary office computers
  before that.
- **PostgreSQL.** `lab_data.sql` builds the whole payload as one `json` value,
  and no single value can exceed 1 GB, so the export itself fails beyond
  that (heavy, about 8 years).

What would change it (not decided): export and load a window (the active
rows, or the last N months) with the rest on demand, or page the large
collections (`artifacts`, `events`, `tagAssignments`, `variableValues`); the
per-collection exports in `lab_data.sql` would then each stay small.

## 5. The integrity check `artifact_verification_failed`

**Measured**, each of the 20 branches of `lab.fn_check_integrity()` timed on
its own: every branch took 2.1 s or less at 40,000 files (with 5.0 M check
rows), and so did every branch but one at 160,000 (with 320,000). That one, `artifact_verification_failed` (present
files whose latest check failed), took 1.9 s at 40,000 files and did not
finish in 120 s at 160,000; run without a limit it took **533 s** (8.9
minutes).

The cause is the plan. `lab.artifact_present` filters out files whose latest
disposition is `replaced`, `moved` or `deleted`, through a lateral subquery
the planner cannot estimate; it estimates **1** present file. At 40,000 files
it still looks each file's check up through `artifact_pkey`, a linear plan;
at 160,000 it chooses a nested loop that scans all of `lab.artifact` once per
present file, which is quadratic. Where between the two sizes the plan
changes depends on the table statistics and was not measured.

Consequences, as the code stands:

- `lab_integrity.sql`, and so the dashboard's integrity summary and Needs
  attention, fails at the statement timeout (120 s): the page says the
  integrity report could not be computed.
- `server.py` retries a failed summary after 30 s
  (`INTEGRITY_ERROR_RETRY_SECONDS`), so from then on it starts a 2-minute
  query that is cancelled, again and again, while anyone has the dashboard
  open.
- `checkIntegrity()` in the clients waits as long as the query takes; the
  MCP server's integrity tool runs under its own 30 s statement timeout and
  fails.

What would change it (not decided; a schema change, with a test in
`tests/schema_test.sql` at a size above the switch): write the check to start
from the failed checks (`status <> 'ok'`, few rows) and test presence for
those only, or give the planner a way to estimate presence (for example a
`NOT EXISTS` against `lab.artifact_disposition_latest` restricted to the
gone dispositions).

**Computed**, if the plan stays the same and the time grows with the square
of the present files (an extrapolation from one point): about 25 minutes at
270,000 files and 43 minutes at 353,000 (heavy use, 10 years).

## 6. What stays small

The other queries measured grew at most linearly: the export (§4), the
verifier's file query (0.7 s at 40,000 files, 2.5 s at 160,000, both
measured under the old rule) and the
other 19 integrity checks (each 2.1 s or less at 160,000 files). Connections, memory and CPU in
`deployment-requirements.md` stand. Yearly growth (**computed**) is about
0.02 GB (light), 0.05 GB (moderate) and 0.16 GB (heavy) and stays so; ten
years of heavy use (1.6–2.0 GB) take a few per cent of the 50 GB disk that
document suggests, before WAL and any backups kept on the same disk.

Not measured: how the write paths (`lab.fn_tag`, `lab.fn_set_variable`,
`lab.fn_record_observation`, `lab.fn_record_event`) scale. One observation:
40,000 `lab.fn_tag` calls in a single statement on a freshly loaded database
had not finished after 3 minutes and were cancelled, while 36,000 in database
B (§7) finished within a 2.6-minute load that also wrote 44,000 variable
values and 4,000 form entries. The difference was not investigated; programs
write a few tags at a time, not tens of thousands in one statement.

## 7. Method

- PostgreSQL 16.15 on a 4-core Intel Xeon 2.3 GHz virtual machine with
  15 GB of memory, default settings (`shared_buffers` 128 MB, `work_mem`
  4 MB) except `max_locks_per_transaction` 2048, which the bulk loads needed
  (every file takes an advisory lock) and which does not change storage or
  plans. Production hardware will differ; the ratios matter more than the
  seconds.
- Two scratch databases from `design_docs/schema.sql` and `grants.sql`,
  loaded through the real triggers and write functions:
  - A: 200 subjects, 5,000 sessions, 5,000 recording and 5,000 analysis
    events (4 files each: 40,000 files), 20,000 husbandry weights,
    10,000 input edges, 80,000 checks, 9,000 tag assignments
    (`lab.fn_tag`), 11,000 variable values (`lab.fn_set_variable`),
    1,000 form entries (`lab.fn_record_observation`, 5 fields and a note),
    1,000 dispositions, 500 retractions, 20,000 NAS memory rows. Check rows
    were then added for §3.2 (to 5.0 M).
  - B: the same make-up at 4 × (160,000 files, 120,000 events, 320,000
    checks, 36,000 tag assignments, 44,000 variable values, 4,000 form
    entries).
  - A again, under the new rule (`lab.fn_record_verification`): two passes
    of a check of every file through the function, for the repeats' size and
    cost and the times in §3.2.
- Bytes per row: `pg_total_relation_size` / row count after `VACUUM FULL
  ANALYZE`, and before it for the as-written figure.
- Timings: wall-clock of `psql -f` of `web/live/lab_data.sql` and
  `lab_integrity.sql` and of the verifier's `SELECT_SQL`, the second of two
  runs; integrity branches split from the function body and timed one by one
  with a 120 s limit; the page loaded by Playwright, timed to the first
  rendered tab count, memory from Chromium's `JSHeapUsedSize`.
- The projections multiply the measured sizes by the assumed daily counts
  (§2); the verifier's NAS time is bytes / read rate. Neither the browser's
  nor PostgreSQL's hard limit was reached; they are the products' documented
  limits.

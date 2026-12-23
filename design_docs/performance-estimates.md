# Performance and growth estimates

How large the database grows with daily use, and what grows faster than
the data: the weekly file checks and the live dashboard's page load. Measured
on 2026-12-20 against the schema as of that date (schema version 1), the
weekly checks again after repeats of a result were made counts (§3.1), and
the integrity check, the reads and the write functions on 2026-12-22 after
the views, tag filters and indexes they use were changed (§5, §6). Every
figure below is marked as **measured** (on a scratch database, method in §7),
**computed** from measured figures and the stated assumptions, or **assumed**. Re-measure after a schema change that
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
| Integrity check, all of it (§5) | linear: 1.4 s at 39,000 files, 6.3 s at 157,000 | | |

The database itself stays small and grows linearly with use. Two things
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

Three indexes of `artifact` came after these measurements (`ix_artifact_path`,
`ix_artifact_path_lower`, `ix_artifact_created`): **measured** on database D
(§7), an `artifact` row takes 824 bytes with them and 644 without, 180 more.
That is about 0.2 KB a file, or 0.04 GB after 5 years at the heavy level, and
is not in the tables here.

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
repeat for every file: export 3.6 s, integrity summary 5.5 s (before the
changes of §5), verifier's query 0.85 s. The view's join of the repeats costs
15–20 % at the same size,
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
without it (it takes seconds since the changes of §5). The server runs the
export again only when the database has changed (or once it is an hour old),
so the first load after a change pays the export time (these figures were
measured before that, with a 5 s cache). Over the network add the gzip size at the link's rate (30 MB is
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

## 5. The integrity check

`lab.fn_check_integrity()` runs 20 checks as one statement. **Measured** on
databases C and D (§7), as the function is called, the median of three runs,
and the slowest branches timed on their own:

| | C: 39,265 files | D: 156,977 files |
|---|---|---|
| Whole function | 1.4 s | 6.3 s |
| `artifact_verification_failed` | 0.7 s | 1.9 s |
| `artifact_never_verified` | 0.7 s | 2.2 s |
| `disposed_file_found` | 0.5 s | 1.6 s |
| `tag_cardinality_violation` | 0.1 s | 0.9 s |
| `artifact_producer_retracted` | 0.2 s | 0.9 s |
| `tag_not_carried_forward` | 0.1 s | 0.6 s |
| Each of the others | under 0.1 s | under 0.3 s |

(A branch on its own may get another plan than in the whole statement, so the
branches do not add up to it.) No branch grows faster than about the number of
rows it reads. **Computed** at that rate, the function stays under the MCP
server's 30 s statement timeout to about 700,000 files.

Until 2026-12-22 one branch was quadratic and the function took 34-37 s on
C; on D that branch, `artifact_verification_failed`, did not finish in 60 s.
An earlier version of this document gave 1.9 s for it at 40,000 files
(database A) and 533 s at 160,000 (B): on C it took 31 s, so the plan had
already changed by then at that size, and which plan was chosen depended on
the data. Two causes, both removed:

- `lab.artifact_present` asked for each file's latest disposition through a
  lateral subquery the planner cannot estimate; it expected **1** present file
  and joined by a nested loop over the whole table. The view now starts from
  the dispositions (few) and is an anti-join the planner can estimate.
  `tests/schema_test.sql` holds it to `lab.artifact_disposition_latest`.
- PostgreSQL compiled the statement (JIT) at every call, about 5 s for its
  900 expressions, more than running it takes. The function sets `jit = off`.

## 6. What stays small

The other queries measured grew at most linearly: the export (§4), the
verifier's file query (0.7 s at 40,000 files, 2.5 s at 160,000, both
measured under the old rule) and the
integrity checks (§5). Connections, memory and CPU in
`deployment-requirements.md` stand. Yearly growth (**computed**) is about
0.02 GB (light), 0.05 GB (moderate) and 0.16 GB (heavy) and stays so; ten
years of heavy use (1.6–2.0 GB) take a few per cent of the 50 GB disk that
document suggests, before WAL and any backups kept on the same disk.

**Measured** on databases C and D (§7), at the database, without the network:

| | C: 39,265 files | D: 156,977 files |
|---|---|---|
| `lab.fn_tag`: a tag added / a single-valued one replaced | 0.6 / 0.9 ms | 0.5 / 0.8 ms |
| `lab.fn_set_variable` | 0.5 ms | 0.4 ms |
| `lab.fn_record_event`, 2 inputs and 4 files / 100 files | 3 / 35 ms | 3 / 35 ms |
| A correction of a 20-file recording with 2 tags a file (`supersede_event`, Python client) | 0.05-0.08 s | 0.05-0.08 s |
| The tags or variables of one entity | 0.2 ms | 0.2 ms |
| `lab.fn_find_by_tags`: a tag on a few files / on two thirds of them | 1 / 120 ms | 1 / 630 ms |
| Files at a path, or the newest 200 | under 1 ms | under 1 ms |

The first three do not grow with the database. Before 2026-12-22 the
correction took 7 s on C and 15-18 s on D, during which every other event with
inputs and every other correction waited; one entity's tags took 0.1 and 0.4 s
and a tag filter 3 and 17 s. The planner took a file's correction chain for
1000 rows, and one entity's tags were found by working out every entity's.
40,000 `lab.fn_tag` calls in a single statement took 6-7 s on either, and also
with the old definitions; on 2026-12-20 the same had not finished after 3
minutes on a database just loaded (without statistics, which may be why; it
was not reproduced). `lab.fn_record_observation` was not measured here.

`ix_artifact_path` serves the prefix search (`PathPrefix=`) from PostgreSQL 15
on; on 14 that search reads the whole artifact table unless it gives the index
its range too (`database-design.md`, "A prefix search and its index")
(**measured** on 16
without the index: 40 ms at 157,000 files).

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
  - C and D (2026-12-22, §5 and §6; PostgreSQL 16.16, a 4-core virtual machine
    shared with other work): 1,250 and 5,000 sessions; 39,265 and 156,977
    artifact rows, 6,050 and 24,200 events, 79,000 and 315,000 tag
    assignments, 27,000 and 109,000 variable values, 37,500 and 150,000
    checks. The bulk was inserted with triggers off (rows they would have
    accepted), then corrections, retractions, about 3,300 and 13,000
    dispositions (deleted, restored, replaced and moved, several to a file),
    removed tags, unset variables and renamed subjects were written through
    the triggers and functions; `VACUUM ANALYZE` after. "Before" is a copy of
    the same database with the old definitions, and old and new returned the
    same rows for every view and function changed.
  - A again, under the new rule (`lab.fn_record_verification`): two passes
    of a check of every file through the function, for the repeats' size and
    cost and the times in §3.2.
- Bytes per row: `pg_total_relation_size` / row count after `VACUUM FULL
  ANALYZE`, and before it for the as-written figure.
- Timings: wall-clock of `psql -f` of `web/live/lab_data.sql` and
  `lab_integrity.sql` and of the verifier's `SELECT_SQL`, the second of two
  runs; integrity branches split from the function body and timed one by one
  with a 120 s limit (60 s on C and D); the page loaded by Playwright, timed to the first
  rendered tab count, memory from Chromium's `JSHeapUsedSize`.
- The projections multiply the measured sizes by the assumed daily counts
  (§2); the verifier's NAS time is bytes / read rate. Neither the browser's
  nor PostgreSQL's hard limit was reached; they are the products' documented
  limits.

# Migrate the "CarasLab Master Log" Google Sheet into the `lab` database

> **Status, 2026-12-23: built, as `tools/sync_master_log.py`.** Its guide is
> [design_docs/master-log-sync.md](../design_docs/master-log-sync.md); where this
> plan and the guide differ, the guide is right. What changed from the plan:
>
> - The tool is a **sync for a transition period**, not a one-time importer.
>   Other lab members go on editing the sheet, and during that time the sheet
>   takes precedence. At the end: one last sync, a cell-by-cell reconciliation
>   (`verify`), and the sheet is view-only for good.
> - It reads the **live sheet** through the Google Sheets API, as a service
>   account with read-only access, not CSV exports. Every read is kept as a
>   snapshot, and a run can be made from one.
> - The sheet's `SUBJ-ID` and `LITTER-ID` formulas are **frozen** to typed values
>   first. They count rows, so a deleted row would give every animal below it
>   another id. Ids go in as written, not padded.
> - **Nothing is trimmed.** The titles that end in a space are corrected in the
>   sheet. A cell that matches no protocol code is refused and reported, never
>   treated as blank.
> - It **changes only values its own login wrote**. What somebody changed in the
>   database is reported. A value removed from the sheet is reported too; it is
>   never unset.
> - One transaction **per record**, not one for everything, so what the database
>   refuses waits and the rest goes in.
> - Left out, since each would say more than the sheet does: `tissue_collected`
>   from the slide box, project members from the lab member, an electrode's maker
>   and model, viruses and rigs as tags, the sheet as a project document. They are
>   open decisions (§9 of the guide). Viruses and rigs are since imported as two
>   lists of names (`lab.virus`, `lab.rig`).
>
> The rest is the plan as it was written; the profile is of 2026-11-15.

## Context
The lab's subject records live in the Google Sheet "CarasLab Master Log". The sheet ID is `<sheet id>` (kept outside this repository). The data should move into the `lab` schema. The sheet and the database will run in parallel for a while, and then the sheet will be frozen. The importer therefore has to be safe to run again: it writes only what is new or changed and reports every conflict.

Data fidelity is the priority:
- Every value is kept as typed.
- Nothing is invented.
- Anything the importer derives or normalises is listed in a report.

### What the profile found (read-only, 2026-11-15)
- **Master Animal Log**
  - 1376 animals. IDs run SUBJ-ID-1..1376 with no gaps or duplicates.
  - 199 litters, and all of them exist in the Breeding Log. Pair, litter number and DOB agree with the Breeding Log in 0 of 0 mismatches.
  - DOB is `YYYY-Mon-DD`. Date of Death is in that format except one value, `8/11/25` on SUBJ-ID-421.
  - 8 animals have a Date of Death but no Manner of Death.
  - SUBJ-ID-810 has the literal text `Protocol Number` in its protocol cell.
  - 206 animals have no Experiment. Experiment and Data Log # are always blank together.
  - `PNN In vivo` and `PNN IHC` are not in the Experiments tab. Their Data Log # is `#N/A`.
  - Some values have stray spaces: Experiment titles, one Lab Member name (`<lab member> `, a trailing space), and a Slide Box case variant `DId not save tissue`.
  - `Current Age` is a formula: 1376 of 1376 rows equal (DOD or 2026-11-15) − DOB.
- **Breeding Log**
  - 210 litters, LITTER-ID-1..210.
  - 11 litters have no animals in the Master log.
  - 17 litters have more animals than their `Number of Pups`.
  - `Date of Wean` is DOB + about a month (computed). Three of its values are in the future.
- **Breeder Pairs**: pairs A..FF, with dams BF-n and sires BM-n. None of them is a SUBJ-ID.
- **Derived tabs**: ALIVE, UNASSIGNED and Current Animal Counts are filtered or derived views of the Master log.

### Decisions you made
| Topic | Decision |
|---|---|
| Projects | Each Experiment becomes a project. Animals with no Experiment go into an `Unassigned` project (no schema change to `subject.project_id`). |
| Breeders | Imported as subjects. |
| Litters and pairs | Go into **new tables**. |
| Date of Wean | Stored verbatim as a *scheduled* wean date. No wean events are created. |
| Notes | Stored **verbatim only**. No events are parsed out of them. |
| Scope | Everything in the sheet is migrated, with variables on subjects where there is no column for a value. |
| Protocols | Which protocol an animal is on is an append-only assignment log (`lab.protocol_assignment`), with the approved number of animals per protocol and species (`lab.protocol_species_limit`). It is not a subject variable. |

## Part 1: Schema additions
Pre-launch, so these go into `design_docs/schema.sql` at version 1. They are
there now; `design_docs/database-design.md` §3.11 is the reference.

**`lab.breeder_pair`**
- Columns:
  - `pair_code text PK` (`A`..`FF`; CHECK non-blank and trimmed)
  - `dam_subject_id` and `sire_subject_id`, as FKs to `lab.subject` with `ON UPDATE CASCADE`; either may be unrecorded (NULL)
  - `arrived_on date`, `retired_on date`
  - `notes text`, `created_at`, `created_by`
- CHECK constraints: dam ≠ sire, and `retired_on >= arrived_on`.
- The table is mutable and is added to the `fn_log_row_change` list in `row_history`.

**`lab.litter`**
- Columns:
  - `litter_id text PK` (CHECK non-blank and trimmed, as for `subject_id`)
  - `pair_code` FK, `ON UPDATE CASCADE`
  - `litter_number int` (above 0), with `UNIQUE (pair_code, litter_number)`
  - `born_on date`
  - `n_pups int` (nullable, ≥ 0)
  - `scheduled_wean_on date`
  - `claimed_by uuid → person`
  - `notes text`, `created_at`, `created_by`
- The table is mutable and is in `row_history`.

**`lab.birth_event.litter_id`**
- Gets an FK to `lab.litter(litter_id)` with no cascade.
- `fn_forbid_mutation`'s subject-rename hatch is unaffected: the subject-id columns are the only cascading ones (`tests/schema_test.sql` renames a breeder with births).

**`lab.protocol`** (IACUC protocols)
- Columns: `code text PK` (CHECK non-blank and trimmed), `title`, `description`, `approved_on date`, `expires_on date`, `created_at`, `created_by`.
- Mutable: `lab_rw` may insert and update it, and it is in `row_history`. Once an assignment names a code, the code cannot change.
- A protocol is in force through `expires_on`. `lab.fn_protocol_expired(expires_on, at)` is the one definition of "expired": the calendar date in America/New_York at that instant is later than `expires_on`. It never depends on the session's `TimeZone`.

**`lab.protocol_species_limit`**
- `(protocol_code, species_code)` PK, `approved_n integer >= 0`, `note`, `created_at`, `created_by`.
- Typed in by hand from the approval letters; the sheet has no approved numbers. Mutable, in `row_history`.

**`lab.protocol_assignment`** (which protocol a subject is on, from when)
- An append-only log: `assignment_id`, `subject_id` (FK, `ON UPDATE CASCADE`), `protocol_code` (FK), `assigned_on date`, `note`, `attributes jsonb`, `assigned_at`, `assigned_by`, `assigned_login`.
- `assigned_on` is the date the record gives, and NULL when it gives none: "not recorded", never a date made up.
- The id, `assigned_at` and `assigned_login` are the database's. `assigned_by` defaults to the person mapped to the login.
- A subject's protocol now is its latest assignment, by id, that has not been withdrawn (`lab.protocol_assignment_current`).
- The policy trigger refuses an unknown subject or protocol, the protocol the subject is on now, and a date earlier than the current assignment's.
- An assignment entered in error is withdrawn by a row of `lab.protocol_assignment_withdrawal` (once, with a reason), never changed.
- Write path: `lab.fn_assign_protocol` and `lab.fn_withdraw_protocol_assignment`. Reads: `lab.protocol_assignment_current`, `lab.protocol_assignment_history`, `lab.protocol_usage` (per protocol and species: `approved_n`, distinct subjects ever assigned and not withdrawn, those on it now and alive).

**`fn_check_integrity` checks 17 to 19**
- `birth_parents_disagree_with_litter` (warning): a birth event's dam or sire differs from its litter's pair. A parent one side does not record is not a disagreement.
- `protocol_limit_exceeded`: an error when more distinct subjects of a species have been assigned to a protocol than it is approved for; a warning when subjects are assigned to a protocol with no approved number recorded for their species (or no species recorded).
- `subject_protocol_expired` (error): a subject that is not endpointed whose protocol now has expired.
- Until the approved numbers are typed in, every protocol with animals gets a `protocol_limit_exceeded` warning per species. That is expected.

**Supporting changes**
- `grants.sql`: `lab_rw` gets UPDATE on `breeder_pair`, `litter`, `protocol` and `protocol_species_limit` (INSERT it has on every table); on the two logs it has INSERT only.
- `tests/schema_test.sql`, `tests/roles_test.sql` and `tests/check_schema_concurrency.py`: the constraints, the history triggers, the FK, the policy, the views, the checks and the lock.
- Read and write surfaces:
  - MCP: `get_breeder_pairs`, `get_litters`, `get_protocols`, `get_protocol_assignments`, `get_protocol_usage`.
  - `@CarasLabDB`: `getBreederPairs`, `getLitters`, `getProtocols`, `assignProtocol`, `withdrawProtocolAssignment`, `getProtocolAssignments`, `getProtocolUsage`; the Python and R clients the same in snake_case.
  - `web/live/lab_data.sql` and the `check_lab_data.py` shape check: arrays are added only if the dashboard is to show them. Leave this out in the first pass.
- Docs: `database-design.md` §3.11 and §4.2, `overview.md`.

## Part 2: Mapping, sheet → database

| Sheet | Target | Notes |
|---|---|---|
| Personnel (34) | `lab.person` (`full_name` trimmed, `role` = Position) | `email` and `db_login` are left NULL; the admin adds them at onboarding. Names are matched case-sensitively after trimming. |
| Experiments (55) + `PNN In vivo`, `PNN IHC` | `lab.project` (`name` = trimmed title) | Data Log # goes into the project variable `data log number` (text: `N/A` and `#N/A` are kept verbatim). Projects for the 6 unused titles are created too. |
| — | `lab.project` `Unassigned` and `Breeding colony` | `Unassigned` holds animals with no Experiment. `Breeding colony` holds BF-n/BM-n. |
| Lab Member | subject variable `lab member` (verbatim) + `lab.project_member` (project, person, role `member`) per distinct pair | |
| Protocols (3) | `lab.protocol` | Title and description verbatim. Dates are parsed from `June 26, 2019`. The approved numbers are not in the sheet: they go into `lab.protocol_species_limit` by hand, from the approval letters. |
| Protocol Number | one `lab.protocol_assignment` row per animal with a non-blank cell, through `lab.fn_assign_protocol` | The sheet gives no assignment date, so `assigned_on` is NULL (not recorded). The source goes in `attributes`: `{"import":{"sheet":"CarasLab Master Log","tab":"Master Animal Log","row":…,"column":"Protocol Number","source_value":"<verbatim cell>"}}`. The cell is matched to a `lab.protocol` code exactly (after trimming, which is reported, as for names); a cell that matches no code is reported and gets no row, never a guessed code. SUBJ-ID-810's `Protocol Number` is treated as blank and reported. Breeders get an assignment only where the sheet gives them a protocol. |
| Breeder Pairs | breeder subjects BF-n (F) and BM-n (M), species `meriones_unguiculatus`, in `Breeding colony`; then `lab.breeder_pair` | DOB and source are left NULL. The pair notes are kept verbatim; "CR" is not expanded. |
| Breeding Log (210) | `lab.litter` | `Claimed by` → person. `Date of Wean` → `scheduled_wean_on`. Pup count and notes are verbatim. `Current Age` is not imported. |
| Master: SUBJ-ID, Sex, DOB, Notes | `lab.subject` | `species_code` is `meriones_unguiculatus`, `source` is `bred_in_house`, and `notes` is verbatim (whitespace untouched). |
| Master: litter / pair / litter # / DOB | one `birth` event per animal | `dam_subject_id` and `sire_subject_id` come from the pair, and `litter_id` is set. `litter_id` must be a `lab.litter` row, so the litters are written before the births. |
| Master: Date of Death + Manner of Death | one `endpoint` event when the DOD is non-blank | `method` is the Manner verbatim, or NULL for the 8 rows without one. `tissue_collected` comes from the Slide Box: `Did/DId not save tissue` → false, `Box #`/`Fridge…` → true, blank → NULL. The rule is reported. |
| Marking | subject variable `marking` | |
| Slide Box | subject variable `slide box` (verbatim, case preserved) | |
| Housed with which non-littermates? | subject variable `housed with which non-littermates` (verbatim) | It is not parsed: ranges like `208-211` are ambiguous. |
| Electrodes (5) | `lab.probe` (manufacturer = first word(s), `model`, `n_channels`) | The full verbatim string goes in `description`. |
| Viruses, Rigs | tag namespaces `virus` and `rig` (closed vocabulary) | Each tag's `description` holds the verbatim sheet string. |
| Markings, Manner of Death, Animal Sex, Slide Boxes | not imported | These are dropdown-validation lists. Their values arrive through the columns above. |
| ALIVE, UNASSIGNED, Current Animal Counts | not imported | Used as cross-checks after the import (see Verification). |
| Data Log #, Current Age | not imported per animal | Both are formula-derived from the Experiment and the dates. |

**Events from date-only values**
- `occurred_at` = 12:00 America/New_York on that date. Noon keeps the calendar date stable in any viewer's time zone.
- `attributes`: `{"occurred_precision":"day","import":{"sheet":"CarasLab Master Log","tab":…,"row":…,"source_value":"<verbatim date>"}}`.
- `recorded_by` = the person running the import.

**Provenance**
- The sheet is registered as a `lab.project_artifact` (kind `google_sheet`, with its URI) on the `Unassigned` and `Breeding colony` projects.

## Part 3: The importer, `tools/import_master_log.py` (built differently: see the status above)
Python standard library + psycopg, like `tools/verify_artifacts.py`. The connection comes from the `PG*` environment, as a member login in `lab_rw`. Reference rows (person, probe, protocol) need only INSERT.

**Input**
- A directory of per-tab CSV exports (File → Download → CSV). This keeps the tool free of the Google API.
- Every cell is read as text. Nothing passes through a float or an auto-parsed date.

**Stages**
1. **Parse and validate.** Strict date formats per column. Any value that cannot be parsed is an error, never a guess.
2. **Plan.** Compute the desired rows, using deterministic ids:
   - Events: `uuid5(NS, "birth:"+subject_id)` and `uuid5(NS, "endpoint:"+subject_id)`.
   - A digest of the source values goes in `attributes.client_digest`, as `recordEvent` does.
3. **Diff against the database.**
   - New → insert.
   - A mutable row that differs → UPDATE, recorded in `row_history`.
   - A variable that differs → `lab.fn_set_variable`. One that is unchanged is skipped, so the value log does not grow on every run. A cleared value → `fn_unset_variable`.
   - A protocol cell equal to the animal's current assignment (`lab.protocol_assignment_current`) → nothing. One that differs → a new assignment (`lab.fn_assign_protocol`, date not recorded), reported. A cleared cell → reported, nothing written. The importer never withdraws an assignment: whether one was entered in error is a person's decision (`lab.fn_withdraw_protocol_assignment`).
   - An event whose source values changed → a correction row (`supersedes`). The superseded endpoint is never touched.
   - A sheet row now missing a DOD that the DB has (e.g. SUBJ-ID-611-type cases) is reported, not retracted automatically. Retraction is a human decision with `fn_retract`.
4. **Report.** A CSV and a text summary of every insert, update, correction and normalisation:
   - trimmed names and titles;
   - the `8/11/25` date;
   - the SUBJ-ID-810 protocol cell, and any protocol cell that is not a `lab.protocol` code;
   - the protocols with no approved number recorded (the `protocol_limit_exceeded` warnings);
   - pup-count shortfalls;
   - future scheduled-wean dates;
   - the unknown experiments;
   - the `tissue_collected` derivations.
5. **Apply.** `--dry-run` is the default and only produces the report. `--apply` writes everything in **one transaction** and rolls back on any error.

**Safety**
- Refuses to run if the schema version or the new tables are missing.
- Never deletes anything.
- Never writes the `*_login` columns.

**Tests**
- `tests/check_import_master_log.py`, with fixture CSVs covering each anomaly above. It runs against a scratch database in CI the way `check_verify_artifacts.py` does.
- It asserts that a first run imports, a second run writes nothing, and an edited row produces exactly one correction or update.

## Part 4: Cutover procedure (now §8 of the guide)
1. Merge the schema and the importer. Deploy them to a staging copy (a restore via `tools/restore_lab.py` into a new database) first.
2. Export the CSVs → dry run → review the report with the lab → `--apply` on production.
3. During the parallel run, re-export and run regularly (e.g. weekly). Only differences are applied.
4. Freeze: protect the sheet as view-only, do a final run, and archive the CSV exports plus the report on the NAS. Optionally register them as a `project_artifact` with a checksum.

## Verification
- `tests/schema_test.sql` and `tests/roles_test.sql` pass on PG 14–17. The MCP pytest suite and the MATLAB tests (new getters) pass.
- After the import, SQL cross-checks against the sheet:
  - 1376 + 64 subjects;
  - 210 litters and 32 pairs;
  - 1376 birth events;
  - endpoint count = 1227 non-blank DODs;
  - animals without an endpoint = ALIVE tab IDs;
  - `Unassigned` members = UNASSIGNED tab IDs (minus the dead);
  - the per-variable value counts match the sheet's per-column non-blank counts;
  - the current assignments per protocol (`lab.protocol_assignment_current`) = the sheet's non-blank `Protocol Number` cells per protocol, minus the ones reported.
- `lab.fn_check_integrity()` returns no new problems, apart from the expected `protocol_limit_exceeded` warnings until the approved numbers are typed in, and `subject_protocol_expired` errors for live animals whose protocol in the sheet has expired, which the lab must resolve.
- A second `--apply` on the same CSVs reports 0 changes.
- Spot-check 20 random animals field by field, sheet vs `lab.subject` + `variable_current` + events.

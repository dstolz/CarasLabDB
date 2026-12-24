# Database Design — Lab Metadata System

This document specifies the PostgreSQL schema that implements the append-only
event log, artifact index, and provenance DAG described in
[overview.md](overview.md). It is the authoritative reference for the schema:
an ER overview, a table-by-table rationale, and the recursive lineage query. The
complete runnable DDL lives alongside it in [schema.sql](schema.sql).

- **Target:** PostgreSQL 17+ (schema named `lab`).
- **Portability:** the schema degrades cleanly to SQLite for single-writer use;
  the deltas are listed in [Portability](#portability-notes).

---

## 1. Overview & ER diagram

The schema has ten layers:

1. **Reference tables** — mostly-static vocabulary and registries (`person`,
   `probe`, `virus`, `rig`, `pipeline`, `storage_root`, `species`, and the categorical lookups
   `event_type` / `artifact_role` / `acquisition_system`).
2. **Projects** — `project`, its membership (`project_member`), its
   attachments (`project_artifact`) and its badge (`project_badge`). Unlike
   everything below, these rows are deliberately **mutable**: people join and
   leave, documents get revised.
3. **Dimensions** — the durable identities the events hang off: `subject` (the
   animal) and `session` (a recording period, 1:1 with a NAS folder).
4. **Events** — a base `event` table plus one typed detail table per event type
   (class-table inheritance). Events are immutable and append-only.
5. **Artifacts & provenance** — `artifact` rows point at the event that produced
   them; `event_input` records which artifacts an event consumed. Together these
   two edge types form the provenance DAG.
6. **Tags** — a vocabulary of `namespace:value` labels (`tag_namespace`, `tag`)
   and an append-only log (`tag_assignment`) of which labels were put on which
   event, artifact, subject, session or project. Current tags are derived from
   the log by a view (§3.7).
7. **Variables** — user-defined named values (`probe depth` = 1250 µm on a
   session): definitions (`variable`) and an append-only log of values set
   and unset (`variable_value`), with current values derived by a view
   (§3.8). Same shape as tags.
8. **Forms** — named, reusable data-entry templates (`form`, with immutable
   versions in `form_version`), put to use for a subject in a project
   (`subject_form`); each entry made on one is an `observation` event whose
   values are variables on the event (§3.9).
9. **Directory searches** — the list of NAS directories a scheduled tool
   searches for files it has not seen (`scan_directory`, with its layouts
   `scan_layout`), the log of its runs (`scan_run`, `scan_run_result`) and
   its memory of every file it has looked at (`scan_file`). Written by the
   importer, `tools/import_nas_files.py` (§3.10).
10. **Breeding colony and IACUC protocols** — breeder pairs (`breeder_pair`)
    and their litters (`litter`), the protocols (`protocol`) and the number
    of animals each is approved for (`protocol_species_limit`), all mutable;
    and the append-only log of which protocol each subject is on
    (`protocol_assignment`), with its withdrawals
    (`protocol_assignment_withdrawal`) (§3.11).

Alongside the event log, `retraction` records events and artifacts withdrawn
as entered in error (§4.3).

```mermaid
erDiagram
    project      ||--o{ project_member   : has
    project      ||--o{ project_artifact : collects
    project      ||--o| project_badge    : shown_by
    project      ||--o{ project_lock     : locked_by
    project      ||--o{ subject          : groups
    person       ||--o{ project_member   : joins
    person       ||--o{ event            : records
    person       ||--o{ surgery_event    : performs
    species      ||--o{ subject          : classifies
    storage_root ||--o{ session          : roots
    storage_root ||--o{ artifact         : roots
    probe        ||--o{ surgery_event    : implanted_in
    probe        ||--o{ recording_event  : used_by
    pipeline     ||--o{ analysis_event   : run_as

    subject      ||--o{ session          : has
    subject      ||--o{ event            : subject_of
    session      ||--o{ event            : groups

    event_type   ||--o{ event            : typed_as
    event        ||--|| birth_event      : detail
    event        ||--|| surgery_event    : detail
    event        ||--|| recording_event  : detail
    event        ||--|| behavior_event   : detail
    event        ||--|| husbandry_event  : detail
    event        ||--|| endpoint_event   : detail
    event        ||--|| histology_event  : detail
    event        ||--|| analysis_event   : detail
    event        ||--|| observation_event : detail
    event        |o--o{ event            : supersedes

    event        ||--o{ artifact         : produces
    event        ||--o{ event_input      : consumes
    artifact     ||--o{ event_input      : consumed_by
    artifact     |o--o{ artifact         : supersedes
    artifact     ||--o{ artifact_verification : verified_by
    artifact_role||--o{ artifact         : role

    tag_namespace||--o{ tag              : contains
    tag          ||--o{ tag_assignment   : applied_as
    person       |o--o{ tag_assignment   : applied_by
    event        |o--o{ tag_assignment   : tagged
    artifact     |o--o{ tag_assignment   : tagged
    subject      |o--o{ tag_assignment   : tagged
    session      |o--o{ tag_assignment   : tagged
    project      |o--o{ tag_assignment   : tagged

    variable     ||--o{ variable_value   : valued_as
    event        |o--o{ variable_value   : carries
    artifact     |o--o{ variable_value   : carries
    subject      |o--o{ variable_value   : carries
    session      |o--o{ variable_value   : carries
    project      |o--o{ variable_value   : carries
    event        |o--o| retraction       : withdrawn_by
    artifact     |o--o| retraction       : withdrawn_by

    form         ||--o{ form_version     : published_as
    form_version ||--o{ subject_form     : pinned_by
    subject      ||--o{ subject_form     : uses
    project      ||--o{ subject_form     : in
    subject_form ||--o{ observation_event : entries
    form_version ||--o{ observation_event : made_on

    storage_root ||--o{ scan_directory   : searched_under
    scan_layout  ||--o{ scan_directory   : read_by
    scan_directory |o--o| scan_directory : pairs_with
    scan_directory ||--o{ scan_run       : searched_in
    scan_run     ||--o| scan_run_result  : ends_with
    scan_run     ||--o{ scan_file        : wrote
    artifact     |o--o{ scan_file        : registered_as

    subject      |o--o{ breeder_pair     : dam_or_sire
    breeder_pair ||--o{ litter           : has
    litter       |o--o{ birth_event      : born_in
    protocol     ||--o{ protocol_species_limit : approves
    species      ||--o{ protocol_species_limit : counted_as
    protocol     ||--o{ protocol_assignment : covers
    subject      ||--o{ protocol_assignment : assigned
    protocol_assignment ||--o| protocol_assignment_withdrawal : withdrawn_by
```

---

## 2. Conventions

- **Identifiers.** `event` and `artifact` use `uuid` primary keys defaulting to
  `gen_random_uuid()`. UUIDs could be minted by a client before the row is
  written, and two workstations would never collide; the MATLAB `CarasLabDB`
  class does not do this today and takes each new id from the insert's
  `RETURNING` clause. `subject` uses its human-meaningful lab ID as a
  natural text primary key; lookup tables use short `code` primary keys.
- **Two clocks.** Every event carries `occurred_at` (when the fact happened in
  the lab) *and* `recorded_at` (when the row was inserted). They differ whenever
  metadata is entered after the fact, which is the norm.
- **Categoricals are lookup tables, not native enums.** `event_type`,
  `artifact_role`, and `acquisition_system` are small tables referenced by FK.
  This keeps the vocabulary extensible without `ALTER TYPE`, and it is the
  portable choice for SQLite. Tiny fixed sets that will never grow (`sex`,
  `checksum_algo`, `modality`, `status`) use `CHECK` constraints instead.
- **Extensibility.** The base `event` and `artifact` tables each carry an
  `attributes jsonb` column for ad-hoc fields that do not warrant a schema
  change. Structured, frequently-queried data gets real columns
  (`analysis_event.parameters`, `recording_event.hardware_config`,
  `probe.geometry` are the JSONB exceptions where the shape is genuinely open).
  Named values that lab members want to set, read and compare, with units
  and history, are variables (§3.8) rather than `attributes` keys.
- **Timestamps** are `timestamptz`; store UTC. **Text** uses `text`, not
  `varchar(n)`.
- **Everything is schema-qualified** (`lab.<table>`) so the DDL is
  copy-paste-safe regardless of the caller's `search_path`.

---

## 3. Table reference

### 3.1 Reference tables

| Table | Purpose |
|---|---|
| `person` | Lab members. Referenced by `event.recorded_by`, `surgery_event.surgeon_id`, and every `*_by` column. `db_login` names the database login the person connects with (unique where set); `lab.fn_current_person()` maps the connected login back to the person (§4). Only the administrator sets it: `grants.sql` withholds the column, and `UPDATE` on the table, from `lab_rw`. |
| `storage_root` | Named NAS roots. Paths elsewhere are stored **relative** to a root so they resolve across machines/OSes; the per-OS mount point lives in client config, not the DB. `name` follows the name rules of §3.2 and is unique whatever the case of `A`-`Z`, since it is typed on command lines (`--root NAME=PATH`). |
| `species` | Species vocabulary for `subject`. |
| `probe` | Electrode/probe device registry, including channel geometry as JSONB. Referenced by surgeries (implant) and recordings (acquisition device). |
| `virus`, `rig` | The viruses and the experimental rigs the lab uses, one name each, **as written** (a tag would take no space, capital, `#` or bracket). `name` follows the name rules of §3.2 and is unique whatever the case of `A`-`Z`; `notes`, `is_active` (a name is retired, never deleted), `created_at`, `created_by` and `created_login`. Like `probe`: a member adds a row, only the owner edits one, and every edit is in `row_history`. **Nothing refers to them**: `session.rig` and the other `rig` columns are free text with no foreign key (a rig named on an old session need not be listed), and no detail table has a virus column. The master log sync fills both (master-log-sync.md §7); the dashboards and the clients do not show them yet. A name reaches no CSV cell, so `fn_formula_problem` does not apply. |
| `pipeline` | Analysis pipeline registry (name + repo). Each *run* pins its own `code_version`/`parameters` on the `analysis_event`, so this table stays stable while runs vary. |
| `event_type` | The nine event-type codes; the discriminator that selects a detail table. |
| `artifact_role` | Role a file plays (`raw`, `spikes`, `lfp`, `video`, `figure`, …). |
| `acquisition_system` | Acquisition software (`intan_rhx`, `open_ephys`, `tdt_synapse`). |
| `scan_layout` | The importer's layouts that may be chosen (`epsych`, `intan`; the owner adds `openephys` once a real folder was checked, nas-import.md §12.3): how a listed directory's tree is read (§3.10). Each is a module of `tools/import_nas_files.py`, so, like `event_type`, a row arrives with its code and `grants.sql` withholds `INSERT` from `lab_rw`. Mutable, recorded in `row_history`. |

### 3.2 Projects

| Table | Purpose |
|---|---|
| `project` | The unit of work a subject belongs to. `subject.project_id` is `NOT NULL`, so every animal has exactly one. Besides `name` (unique), `description`, `started_on` and `is_active` it holds `protocol_ids` -- the approvals the work is done under (animal-use protocol, biosafety registration), as written on them, free text, several separated by commas -- and `notes`. |
| `project_member` | Many-to-many `project`↔`person`, with a `role` (`PI`, `lead`, `experimenter`, `analyst`, …): who works on the project. |
| `project_artifact` | Project-level attachments — NAS files *and* external references (Google Docs/Sheets, arbitrary URLs). Distinct from the provenance `artifact` table: these are reference material, not checksummed data files produced by an event. A `CHECK` enforces that `kind = 'file'` rows are located by (`storage_root_id`, `relative_path`) and every other kind by `uri`, never both. |

| `project_badge` | Each project's badge: a small round picture, stored as SVG text, that tells projects apart at a glance. The database draws it when the project is created (`trg_project_badge`), so every client downloads the same picture (`getProjectBadge` / `get_project_badge`) and none draws its own. Only the owner changes one (`lab.fn_assign_project_badge`). See below. |
| `project_lock` | Append-only: each time a project was locked or unlocked. See *Locks* below. |

The first four tables are the schema's mutable layer. They are intentionally
**not** covered by the append-only triggers in §4: membership and documents are
current-state facts, not a log of events. Every change to them is still
recorded, with its previous value, in `row_history` (§3.6).

**Names.** A `project`, `storage_root` or `person` name is not empty, holds no
control character and neither starts nor ends with white space of any kind, a
no-break or zero-width space included (`project_name_ck`,
`storage_root_name_ck`, `person_name_ck`): `P1` and `P1` with a tab behind it would be two
projects that look the same. Such a name is refused, never rewritten.

Members of `lab_rw` edit `project`, `project_member` and `project_artifact` in
place (not `project_badge`, see below), and may also remove a membership
row or a project document (`grants.sql` grants `DELETE` on `project_member`
and `project_artifact` only; the removed row stays in `row_history` with the
login that removed it). A project itself is never deleted: one that is
finished is set `is_active = false`. The clients (CarasLabDB-client) have
methods for this, and the app's project editor is built on them.

**Locks.** A project that must not change any more, such as one that is
published, can be locked. `project_lock` is an append-only log of `lock` and
`unlock` rows (optional `note`, `set_by`, the login in `set_login`; ids and times
the database's), and a project is locked while its latest row is a `lock`:
`lab.project_locked` lists those and no other. `lab.fn_lock_project(project_id,
note)` and `lab.fn_unlock_project(project_id, note)` write it; any member of
`lab_rw` may do either. To leave it to the owner, `REVOKE INSERT ON
lab.project_lock FROM lab_rw`, and `GRANT` it to the logins that may.

While a project is locked every write that would change something in it is
refused, whoever makes it, the owner included, and with whatever client: SQLSTATE
`CLB13`, message beginning `the project is locked, nothing in it can be changed:
`, with who locked it and why. `lab.fn_project_lock_guard` is the one definition,
on a trigger of each table (`trg_*_project_lock`), and `lab.fn_entity_projects`
says which projects a row belongs to: a subject's own, and for a form entry its
subject form's as well.

| Held | Not held |
|---|---|
| the project's row, members, documents and badge | a check of a file (`artifact_verification`): what is locked must still be found damaged |
| its subjects, sessions and subject forms: new, changed or removed; a subject moved into or out of it | the memory of the NAS search (`scan_file`); the search registers nothing for it (`nas-import.md`, `project_locked`) |
| its events with their detail rows, input edges and files: new, corrected or retracted; a file's disposition or copy | a file of it used as the input of another project's event |
| tags and variables on any of these, set or cleared | what belongs to no project: people, breeder pairs, litters, protocols, templates, the vocabularies |
| protocol assignments of its subjects, and their withdrawal | an `UPDATE` that changes nothing, and a record sent again that is there already |

A lock waits for the writes in progress in the project, and a write that starts
after it sees it (one advisory lock per project, shared by the writers).

**Badges.** A badge is one of 276 480 designs (`design_no`, 0–276 479), each
a 100 × 100 circle of radius 46 with a dark outline (`#232B35`), drawn by
`lab.fn_project_badge_svg` in three outlined layers clipped to the circle, in
a five-colour palette: muted teal `#5E9B95`, terracotta coral `#E37A5B`, warm
ochre `#E6A756`, deep slate navy `#2E3D4F`, warm cream `#EFE8D8`. It is the
text of the generator the lab chose, with the project id as its seed text.

| Part | Choices | Values |
|---|---|---|
| Colours | 5 × 4 × 3 × 2 | the background, the backdrop, the emblem and the centre: four different colours of the five |
| Backdrop | 4 | half-disc, quadrant wedge, offset circle, thick band |
| Its turn | 8 | 0, 45, … 315° |
| Emblem | 6 | triangle, square on its corner, hexagon, disc, split disc (half in the background colour), lens |
| Its turn | 4 | 0, 30, 60, 90° |
| Centre | 3 | a dot, a ring around a dark dot, nothing |

`design_no` holds the nine choices as one number in that mixed radix (the
colours as the position, in the palette, of those not taken yet).
`lab.fn_project_badge_attempt(project_id, n)` is the design attempt `n` draws:
the first nine bytes of SHA-256 of the project id as text (then `#n` after
the first attempt), each modulo its number of choices. A new project takes the
design of its first attempt that no other project has, so no two projects
share a design (`UNIQUE` on `design_no`). One advisory lock covers every
assignment, so two projects created at once do not take the same design. A
badge is still not an identifier: the name is.
`lab.fn_assign_project_badge(project_id)` gives a project another design (the
first attempt that is neither another project's nor its own now), and
`lab.fn_assign_project_badge(project_id, design_no)` the one named, unless
another project has it; EXECUTE on it is the owner's alone (`grants.sql`),
and `lab_rw` may not write `project_badge`. `generator_version` names the
drawing rules `svg` was made with. The rules of version 1 never change
(`tests/schema_test.sql` holds a digest of all its designs): a change is a
new version, and the badges already drawn
stay as they are. The picture has one id (its clip path's) and no script, style or text. A page shows
it as an image (`<img src="data:image/svg+xml,…">`), never as markup inserted
into the page.

### 3.3 Dimensions

**`subject`** — the animal, keyed by lab ID. Its identity is independent of any
birth: an acquired animal has a `subject` row with `date_of_birth` possibly null
and no `birth_event`. Descriptive fields (`species_code`, `sex`, `strain`,
`genotype`, `source`) live here because they are stable identity attributes;
anything that *happens* to the subject over time is an event. `subject_id` is
printable ASCII without a space at either end, and unique whatever the case of
`A`-`Z` and the leading zeros of its numbers (`uq_subject_id_key`, on
`lab.fn_subject_id_key`): `subj-id-0123`, `SUBJ-ID-123`, or `SUBJ-ID-0123` with a
line end behind it, is refused beside `SUBJ-ID-0123`, because two such animals
could not be merged afterwards. An id is stored as it was written, never padded
or stripped, and found by exactly that text; `lab.fn_rename_subject` may give a
subject another spelling of its own id.

**`session`** — a recording period mapping 1:1 to a NAS folder `subject/session`.
`UNIQUE(subject_id, label)` and `UNIQUE(storage_root_id, relative_path)` enforce
that mapping. Recording and behavior events belong to a session; births,
surgeries, and husbandry do not.

**Dates and times.** Every date or time a client gives, in any table, is finite
and lies from 1990-01-01 up to, not including, 2200-01-01 (times in UTC), held
by one `<table>_time_range_ck` per table on `lab.fn_time_in_range` /
`lab.fn_date_in_range`: PostgreSQL alone would take `infinity` and the year
26, and one value a client's date type cannot hold makes every read that
returns it fail. `lab.fn_record_event` and `lab.fn_record_observation` report
such a time as a value problem (`CLB02`), the latter also as the value of a
date or a date and time field of a form (`lab.fn_form_value_problem`). The columns only the database sets
have no such check.

### 3.4 Events (class-table inheritance)

**`event`** is the base row shared by all event types. It holds the common
columns — type, subject, session, the two clocks, recorder, correction link,
notes, and the `attributes` JSONB — and nothing type-specific.

Type correctness is enforced **declaratively**, not by trigger: `event` carries
`UNIQUE(event_id, event_type)`, and every detail table pins its own type with a
`CHECK` plus a composite foreign key `(event_id, event_type) →
event(event_id, event_type)`. A `recording_event` row therefore *cannot* attach
to an event whose type is `birth`.

Detail tables and their type-specific columns:

| Detail table | Key columns |
|---|---|
| `birth_event` | `dam_subject_id`, `sire_subject_id`, `litter_id` (a row of `litter`, §3.11), `birth_weight_g` (newborn = base `subject_id`) |
| `surgery_event` | `procedure`, `surgeon_id`, `anesthesia`, `target_region`, `hemisphere`, stereotax `ap/ml/dv_mm`, `probe_id`, `outcome` |
| `recording_event` | `acquisition_system_code`, `probe_id`, `modality`, `sample_rate_hz`, `n_channels`, `duration_s`, `stimulus_protocol`, `hardware_config` |
| `behavior_event` | `task`, `paradigm`, `stage`, `trials_completed`, `performance`, `reward` |
| `husbandry_event` | `measure`, `weight_g`, `water_ml`, `health_status` |
| `endpoint_event` | `method`, `perfusion_fixative`, `tissue_collected`, `disposition` |
| `histology_event` | `technique`, `target_region`, `stain`, `microscope` |
| `analysis_event` | `pipeline_id`, `pipeline_name`, `code_version`, `parameters`, `environment`, `started_at`, `finished_at`, `status` |
| `observation_event` | `subject_form_id`, `form_name`, `form_version`, `session_label` — an entry made on a form; its values are variables on the event (§3.9) |

Every event except an `analysis` run names a subject
(`event_subject_required_ck`). An analysis may span several animals; any other
event without a subject is an entry error that every per-subject view would
silently drop.

Rules that need a trigger rather than a constraint:

- **Recordings require a session.** `trg_require_session_for_recording` rejects a
  `recording_event` whose base `event.session_id` is null. (Behavior events may
  belong to a session but are not *required* to — not every training run
  produces a NAS folder.)
- **Corrections preserve the event type.** `trg_event_supersede_same_type`
  rejects an event that supersedes one of a different type. Without it a
  `recording` could be replaced by a `birth`, silently retyping history and
  stranding the original detail row.
- **`subject_id` is derived from the session when omitted.**
  `trg_event_fill_subject` fills it in, which is what makes the composite FK
  below bite (see "Subject/session agreement").
- **Immutability.** `event`, every `*_event` detail table, `artifact`,
  `event_input` and the audit logs reject `UPDATE`/`DELETE`/`TRUNCATE` (see §4).

**Subject/session agreement.** `event` and `artifact` each carry a composite
foreign key `(session_id, subject_id) → session(session_id, subject_id)`. An
event therefore cannot be filed under animal A while pointing at a session
belonging to animal B — a row that looks perfectly fine in isolation but
quietly corrupts every per-subject rollup. This is the same declarative trick
as `(event_id, event_type)`, and it needs the `UNIQUE (session_id, subject_id)`
on `session` as its target.

**One piece of work is one event.** Two programs can come to record the same
work: one that did it, and one that finds its files afterwards. Each mints an
event id of its own, so the id cannot say that the two records are one. A
record sent through `lab.fn_record_event` may therefore name its work,
`work_key`: text that whatever did the work gives it, the same from every
sender (1 to 200 printable ASCII characters without a space, compared byte for
byte). The first record is stored with the key in `attributes.work_key`, and
`uq_event_work_key_original` allows one event that is no correction per event
type and key. A later record with that key under another id writes nothing:
its answer is `same_work`, with the event's version in force and, per file and
input it names, what the database has of it, so its sender can add what is
missing to that event. The two records are not compared beyond the key, and
the first stands. Two cases are refused instead (`CLB14`, message beginning
`the work is recorded already as event <uuid>, and this record cannot join
it: `), for a person to decide: the event was retracted, or the later record
names another session or subject than the event's. A record that names no
work is stored as it always was.

**Video.** Behavioral video is not a separate event type; it is an `artifact`
with `role = 'video'`. A recording that is primarily video sets
`recording_event.modality = 'video'` (or `'multimodal'` when video accompanies
ephys), and the `.mp4`/`.avi` files register as artifacts of that event.

### 3.5 Artifacts & provenance

**`artifact`** — one row per file on the NAS, referenced by
`(storage_root_id, relative_path)` plus a `checksum`. It always points at the
`produced_by_event_id` that created it. The same bytes at the same path can be
registered only once: `uq_artifact_file_original` makes
`(storage_root_id, relative_path, checksum)` unique among original
registrations, and `trg_artifact_unique_active` rejects a second *active* row
for one file. A re-derived file at the same path (new bytes) registers as a
new artifact, optionally linked to the old one via `supersedes`. A correction
may repeat the file identity of the row it supersedes, which is what lets an
artifact be re-pointed at a corrected event (§4.2) or have its role, format,
session or attributes fixed. A table-wide `UNIQUE` on those three columns
would forbid both.

The one table-wide `UNIQUE` the table does have is on `(artifact_id,
storage_root_id, relative_path)`. It is the target of the composite foreign
key of `scan_file` (§3.10): a row of the importer's memory can then name an
artifact only at the artifact's own root and path. `artifact_id` alone is
already unique, so the constraint restricts nothing, and none of its three
columns is a subject id, so a subject rename does not touch it.

**`event_input`** — the second edge type: the artifacts an event consumed. It is
general (any event may consume artifacts) but in practice is populated by
analysis events. `artifact.produced_by_event_id` + `event_input` are the two
edges of the provenance DAG. `trg_event_input_acyclic` keeps it a DAG: an
event cannot consume an artifact that already derives from that event (found
by walking `fn_artifact_lineage(…, 'up')`, to the same depth cap of 64). The
walk is made twice, over the rows as recorded and with every node resolved to
its current version (§5), because a correction can close a loop in the second
graph that the recorded rows do not contain. The same trigger function, as
`trg_artifact_acyclic`, checks every artifact correction: the new row is its
chain's current version, so it makes the chain a file of the current version
of *its* `produced_by_event_id`, and re-pointing a file at an event that
consumes it, or consumes a file derived from it, would close a loop with no
`event_input` row at all. Such a correction is refused when that event
consumes any version of the file or of anything below it (walked with
`fn_artifact_lineage(…, 'down')`). Edge inserts and artifact corrections are
serialised by one transaction-level advisory lock, so two concurrent
transactions cannot each add one half of a loop. An event that a correction
has replaced takes no new edge (§4): it would never be read. Since an edge
can be added to anyone's event at any later time, each carries
`recorded_login` and `recorded_at`, both set by the database whatever the
client sends.

**An artifact is filed with the event that produced it.**
`trg_artifact_matches_event` rejects an artifact whose `subject_id` or
`session_id` differs from its producing event's. Either side may leave one
unset (a cross-animal analysis has no subject), but where both name a subject
or a session they must agree; otherwise a file is listed under animal A while
its recording is about animal B. Rows that predate the trigger are reported
as `artifact_event_mismatch` (§4.2).

**`artifact_verification`** — an *append-only log* of integrity checks. Because
`artifact` rows are immutable, periodic checksum re-verification is recorded here
(`ok` / `missing` / `mismatch`) instead of mutating the artifact. A `mismatch`
must carry the `observed_checksum`, since that is the only thing that makes the
row actionable. The status must agree with it: `trg_verification_observed`
refuses an `ok` whose `observed_checksum` is not the artifact row's
`checksum`, and a `mismatch` whose `observed_checksum` is (compared in lower
case, as both are stored; the observed checksum is in the row's
`checksum_algo`). An `ok` may leave it NULL.

**Verification belongs to the file, not to the artifact row.** A correction
inserts a new artifact row for the same `(storage_root_id, relative_path,
checksum)`, and a row keyed only by `artifact_id` would then start with a
clean slate: a known `mismatch` would silently become "never verified". The
view `artifact_verification_latest` therefore gives, for every artifact row,
the latest check of its *file* across all rows that describe it
(`verified_artifact_id` is the row the check was recorded against), and
`fn_check_integrity()` reads that view. A correction that changes the path or
the checksum describes a different file and correctly starts unverified.
[`tools/verify_artifacts.py`](../tools/verify_artifacts.py) is the scheduled
job that reads the files on the NAS and writes this log.

**A check that finds the same result again is a repeat, not a row.** A file
checked every week is found as it was almost every week, and a row per check
would grow with files × checks. `lab.fn_record_verification(artifact,
status, observed_checksum, verified_at, by)` is the write path of a check:
when the result (status and observed checksum) is the file's latest result
and the check is not dated before that result was last seen, it counts the
check in **`artifact_verification_repeat`** against the log row of that
result (how many repeats, the latest time, by whom, the login); otherwise
it appends a row to the log. So the log holds every change of a file's
result, dated when it was first seen, and the repeats the time it was last
seen: the interval in which a file went bad (between its last `ok` and its
first `mismatch` or `missing`) is kept, and what is not kept is the time of
each check in between. `artifact_verification_repeat` is mutable but only
forward (`trg_verification_repeat_guard`: one more repeat per change, never
an earlier latest time, never another log row, no DELETE or TRUNCATE, the
login stamped, and only of the file's latest result: a repeat written by hand
against an older result would make it the latest again, an `ok` brought back
over a later `mismatch` with no row added to the log), and it is not in
`row_history`, where each change would be
the row per check it avoids. `artifact_verification_latest` reports the
latest check of the current result: `verified_at` / `verified_by` of the
latest repeat (or of the log row), `result_since` when the result was first
seen, and `n_checks`. `artifact_verification_history` is the log as it is
read: each row with `n_checks` and the time, person and login of the latest
check that found it, so a history never shows a repeated result as checked
once. A plain `INSERT` into the log is still a check and is
appended as before; the NAS importer records its first check of a file it
registers that way, since an unattended run only adds rows.

**The latest check is the one made last.** The view orders by `verified_at`,
the time the check was made, then by `verification_id` — not by insertion
alone, because a check is sometimes recorded after one made since (a
client's outbox sent the next day, a reviewed NAS plan applied later, a move
found on a workstation). `verified_at` is the client's to give, so
`trg_verification_not_future` refuses one more than five minutes ahead of the
database's clock (`clock_timestamp()`; five minutes is the clock skew
Kerberos allows a domain-joined Windows workstation). Without it, one check
dated next month would stay the latest until then, and the verifier's
`mismatch` rows in the meantime would change nothing.

**Checksums are format-checked.** `checksum` must be hex of exactly the width
the declared `checksum_algo` produces (`md5` = 32, `sha256`/`blake3` = 64), and
a trigger lower-cases it on insert. Both halves matter: this table exists to
make file integrity *checkable*, so a truncated or placeholder checksum would
make a nightly verifier report `mismatch` forever with no way to distinguish a
corrupted file from a bad registration; and without case normalisation the same
bytes registered as `AB..` and `ab..` are two different rows under the `UNIQUE`
above, defeating the de-duplication it exists for.

**Paths must be genuinely relative.** `session.relative_path`,
`artifact.relative_path` and `project_artifact.relative_path` each reject
absolute paths, drive letters and `..` segments — the things that cannot be
repaired by rewriting. Paths are stored relative to a storage root precisely so
they resolve on every machine that mounts the NAS; an absolute path baked in
from one workstation does not.

Separators are **normalised, not rejected**: a trigger rewrites `\` to `/` on
insert. This lab runs on Windows, where `fullfile()` and every native tool
produce `SUBJ-ID-0042\sess01`; storing that alongside a Linux client's
`SUBJ-ID-0042/sess01` would put one folder in the table twice and break both the
session-to-folder mapping and artifact de-duplication. Same reasoning as
lower-casing checksums — canonicalise on the way in so one real-world thing is
always one row. The same goes for the other ways to spell one folder:
`SUBJ-ID-0042/sess01/`, `SUBJ-ID-0042//sess01`, `SUBJ-ID-0042/./sess01` and a path with a
tab or a line break at an end are all stored as `SUBJ-ID-0042/sess01`.
`lab.fn_normalized_path` is the one definition of that spelling (backslashes
to `/`, the white space at either end removed, runs of `/` made one, `.`
segments and a trailing `/` removed); the `trg_*_normalize_path` triggers
apply it, the path CHECKs refuse what it cannot repair (an absolute path, a
drive letter, a `..` segment, nothing left, white space at the end of the
last name), and a client that looks a row up by a path it was given compares
with `lab.fn_normalized_path(<given>)`, never with the text as given (the
clients' record, move and by-path reads; a path prefix is a prefix, matched
as given).

**A prefix search and its index.** `ix_artifact_path`,
`ix_artifact_path_lower` and `ix_scan_file_path_prefix` are
`text_pattern_ops` indexes. `starts_with(relative_path, <prefix>)` is the
answer of a prefix search, but the planner turns it into an index range only
for a prefix it knows when planning. Beside it
a search therefore gives the range itself:
`relative_path ~>=~ <prefix> AND relative_path ~<~ (<prefix> || chr(127))`.
It drops no row, a stored path being printable ASCII (below), and it is for
the stored column only (not `lower()` of it). A search for what lies under a
directory, `d/`, may take `d0` as the upper bound, which holds for `lower()`
too. The MCP server matches with an escaped `LIKE`, which has its own range on
every version.

**Names are printable ASCII, and Windows can open them.** Every path CHECK
(`session`, `artifact`, `project_artifact`, `scan_directory`, `scan_file`)
refuses a character outside printable ASCII (space to `~`) and the characters
Windows does not allow in a name (`< > : " | ? *`). Outside ASCII one name has
several spellings: `é` is one code point or `e` followed by a combining accent
(macOS writes the second, Windows the first), and case folding differs between
platforms and between PostgreSQL's collations, so one file could be two rows.
Such a path is refused, never rewritten: the file is renamed on the NAS. So is
a file or folder name that ends in a period or a space: Windows drops both from
the end of a name, so `REV-1.` and `REV-1` are one folder to a Windows
workstation and would be two rows here. The
clients hold a record that names one, and the
NAS importer holds the group and reports the file without a memory row
(`path_not_storable`; no row can name it).

### 3.6 Audit and versioning

**`row_history`** — the previous and new value of every `UPDATE`, and the
removed row of every `DELETE`, on the mutable tables (the reference tables,
the project tables, `subject`, `session`, the tag vocabulary
`tag_namespace` / `tag`, the variable definitions `variable`, the form
tables `form` and `subject_form`, the importer's `scan_layout` and
`scan_directory`, and the colony and protocol tables `breeder_pair`,
`litter`, `protocol`, `protocol_species_limit` and `colony_entry`). Those
tables are edited in place
by design; this table is what keeps such an edit from erasing the old value
and who changed it. It is written by the `SECURITY DEFINER` trigger function
`fn_log_row_change`, so clients need no privilege on it and cannot write it
directly. Nor can they write it through that function: PostgreSQL checks
EXECUTE on a trigger function only when a trigger is created, so EXECUTE on
it is revoked from PUBLIC (only the owner, who creates the triggers, holds
it), and it refuses a table outside schema `lab`. Otherwise a member could
attach it to a table of their own and append history of changes that never
happened. `changed_by` is `session_user`, the login that connected, which
`SET ROLE` cannot change. Updates that change nothing are not recorded.

**`maintenance_log`** — one row per identity-maintenance operation (§4.1).

**`schema_version`** — one row per applied schema version; the current
version is `max(version)`. `schema.sql` installs the current version
directly. The database has not been launched, so the current schema is
version 1 and changes are made in `schema.sql`. From launch on, an existing
database is upgraded by the scripts in [`migrations/`](migrations/), each of
which records its own row, and a fresh install and an upgraded database end
with identical schemas. The upgrade scripts of the pre-launch numbering are
archived, untested, in [`migrations/pre-launch/`](migrations/pre-launch/).
The clients read
the version at connect time: a client that writes refuses to connect to a
version it was not written for (unless told otherwise), and the read-only MCP
server attaches a warning to every result.

All three are append-only (§4).

### 3.7 Tags

Tags are hashtag-style labels — `stage:raw`, `cohort:a`, `qc:fail`, a bare
`auditory_cortex` — on events, artifacts, subjects, sessions and projects, for
the ad-hoc categories that neither `artifact.role` nor free-text `notes` can be
queried by. The user-facing rules (syntax, policy flags, filter grammar,
per-client usage) are in [tagging.md](tagging.md); this section records why the
tables look the way they do.

| Table | Purpose |
|---|---|
| `tag_namespace` | One row per namespace and the policy its tags obey: `mutability` (`mutable`/`immutable`), `cardinality` (`single`/`multi`), `open_vocabulary`, and `applies_to` (a non-empty `text[]` of the five entity kinds). Mutable reference data, edited in place and recorded in `row_history`. |
| `tag` | The registered tags. `tag` is the primary key and always equals `namespace || ':' || value` (`tag_parts_ck`); `value` is regex-checked (`tag_value_ck`), the namespace name by `tag_namespace_name_ck`. A tag is never renamed; it is retired via `retired_at`. Mutable, in `row_history`. |
| `tag_assignment` | The **append-only log** of tags put on (`op = 'add'`) and taken off (`op = 'remove'`) entities. Exactly one of `event_id`, `artifact_id`, `subject_id`, `session_id`, `project_id` is set, matching `entity_kind` (`tag_assignment_entity_ck`, the pattern of `project_artifact_location_ck`); each is a real foreign key. |

**Why a log, and current state as a view.** Tagging is the same shape of
problem as events: something is true from some time until someone says
otherwise, and "who changed `stage` from `raw` to `sorted`, and when" is worth
keeping. So `tag_assignment` follows the schema's own rule — never add a
mutable column where append would do. It is protected by `fn_forbid_mutation()`
(§4), and there is no "current tags" column on any entity. The view
`tag_current` takes the latest row per (entity, tag) by `assignment_id` —
insertion order, the id drawn by the policy trigger once it holds its lock
(below), never the client's — and keeps it if it is an `add`; `entity_tags` aggregates
that into sorted arrays per entity. It is deliberately not ordered by
`applied_at`: that is the start time of the writing transaction and can be
supplied by the client, so a `remove` the policy trigger accepted could carry
an earlier `applied_at` than the `add` it removes and would then do nothing.
`display_tag` strips the `tag:` prefix so every client renders bare tags the
same way.

**Why there is no stored `entity_id` column.** An entity-id text column
(`COALESCE(event_id::text, …)`) would be convenient, but renaming a subject
cascades into `tag_assignment.subject_id` (`ON UPDATE CASCADE`), and the
subject-rename hatch in `fn_forbid_mutation()` (§4.1) admits that cascade only if
every column other than the subject-id columns is unchanged. A stored or
generated copy of the id would change with it, and `fn_rename_subject` would
fail for every tagged subject. The id is therefore computed in the views and
functions, and `ix_tag_assignment_entity` is an expression index on that same
`(entity_kind, COALESCE(…))` so the lookups stay indexed; there is one plain
index per id column and `ix_tag_assignment_tag (tag, entity_kind)` as well.
Tags follow a renamed subject for free.

**Policy is enforced in the database, once.** `trg_tag_assignment_policy`
(`BEFORE INSERT`) rejects a tag that is unregistered or retired, a kind outside
`applies_to`, a duplicate `add`, a `remove` of something not current or in an
immutable namespace, a second value in a `single` namespace, and any change on
an event or artifact that a correction has replaced (§4).
`trg_tag_normalize` / `trg_tag_assignment_normalize` canonicalise the tag on
the way in (`lab.fn_canonical_tag`: lower case, trimmed, `tag:` prefix when
there is no colon — nothing else is rewritten, the `CHECK`s reject the rest),
the same policy as checksums and paths. `trg_tag_guard` stops a tag being
renamed; `trg_tag_namespace_guard` freezes a namespace's `mutability` and
`cardinality` (and lets `applies_to` only grow) once any of its tags has been
assigned, and freezes the reserved `tag` namespace from the start. That freeze,
not an admin gate, is what prevents policy drift: any `lab_rw` member may create
a namespace, since the flags are editable by members anyway and a gate would be
theatre. The checks are trigger-based, so — like `trg_artifact_unique_active`
— they are made safe under concurrent writers by a transaction-level advisory
lock, here on (entity, namespace): without it two sessions could each pass the
single-cardinality check and both commit, which in an immutable namespace
could never be repaired. `fn_check_integrity()` reports any such state as
`tag_cardinality_violation` ([tagging.md](tagging.md) §9). The trigger draws
`assignment_id` from the sequence after it holds that lock, whatever the
client sent: the column default is evaluated before any trigger, so a
writer that waited would keep an id smaller than the rows the lock holder
appended meanwhile, and an id sent with `OVERRIDING SYSTEM VALUE` (which a
plain `INSERT` privilege allows) could stay the latest for ever. The freeze
of a namespace's policy takes a lock per namespace that every assignment
takes shared, so a policy change and a first assignment happen one after
the other.

**Write and read functions.** `lab.fn_tag` is the one write path every client
uses: it canonicalises, auto-registers a new value in an open namespace, and
replaces the current value in a mutable single-valued namespace as a `remove`
plus an `add` in one call. `lab.fn_register_tag` registers without applying.
`lab.fn_tag_match` is the single definition of filter semantics (all / any /
none, `ns:*` wildcard, bare tokens, empty list = no constraint) for one
entity; `lab.fn_find_by_tags` gives the entities it accepts, worked out for all
of them at once, and is what a query over many rows uses
(`tests/schema_test.sql` holds the two to the same answer).
`fn_tag_match` treats a token nothing carries as simply unmatched, which is
right for matching but makes a typo silent (`NotTags="qc:fial"` excludes
nothing), so `lab.fn_tag_filter_problems(kind, tokens)` reports an unknown
namespace, an unregistered tag, or a namespace that does not apply to the
entity kind, and the clients call it once per query and refuse the filter.
Function ACLs are deliberately not set in `schema.sql`, so `lab_rw` and `lab_ro`
both keep the default `EXECUTE`, and `lab_ro` is stopped at the `INSERT`.

**Corrections.** Tags belong to a row, so a superseding event or artifact
starts without its predecessor's tags and would vanish from every tag filter.
`lab.fn_supersede_event` and `lab.fn_supersede_artifact` (§4.2) copy the
current tags forward as new `add` rows in the same transaction (retired tags
are skipped and reported, and the clients warn); a correction written in raw
SQL must do the same ([tagging.md](tagging.md) §8), and
`fn_check_integrity()` reports a miss as `tag_not_carried_forward` (§4.2).

**Seed vocabulary.** `tag` (bare tags; reserved), `stage` (closed; `raw`,
`preprocessed`, `sorted`, `curated`, `analyzed`), `qc` (closed; `pending`,
`pass`, `fail`), `cohort` and `condition` (immutable, open) and `topic` (multi,
open). `stage` is where an artifact is in the pipeline and changes;
`artifact.role` is what the file is and is fixed at registration.

### 3.8 Variables

Variables are named values — `probe depth` = 1250 µm on a recording session,
`housing` = `pair` on an animal — on the same five entity kinds as tags, for
the measurements and settings no fixed column anticipates. The user-facing
rules are in [variables.md](variables.md).

| Table | Purpose |
|---|---|
| `variable` | One row per variable: `name` (primary key; lower-case words separated by single spaces, `variable_name_ck`), `label`, `description`, `units`, `value_type` (`number`/`text`), `applies_to` (a non-empty `text[]` of the five kinds), `retired_at`. Mutable, recorded in `row_history`; `lab_rw` may insert and update it. |
| `variable_value` | The **append-only log** of values set (`op = 'set'`) and cleared (`op = 'unset'`). Exactly one entity id column matches `entity_kind`, as in `tag_assignment`; a `set` row carries exactly one of `value_num` (`numeric`) / `value_text` (`variable_value_single_ck`), never NaN or infinity, never blank text. `set_at`, `set_by`, `set_login`, `note`. |

**Same shape as tags, for the same reasons.** A value is true from when it is
set until someone sets another, and "what was the depth before it was
corrected, and who changed it" is worth keeping, so values are a log
protected by `fn_forbid_mutation()` and there is no value column on any
entity. `variable_current` takes the latest row per (entity, variable) by
`value_id` (insertion order, not `set_at`, for the reason given for
`tag_current`; drawn by the policy trigger under its lock, as there) and
keeps it if it is a `set`; `entity_variables` aggregates
an entity's current values into one `jsonb` object. There is no stored
`entity_id`, for the subject-rename reason of §3.7, and the indexes mirror
`tag_assignment`'s.

**Policy in the database.** `trg_variable_value_policy` (`BEFORE INSERT`)
rejects a value for an undefined variable, for a kind outside `applies_to`,
of the wrong type, or an `unset` with nothing to unset; it serialises
writers per (entity, variable) with a transaction-level advisory lock.
`trg_variable_normalize` canonicalises a new definition (name, a label
defaulting to the name, blank units as NULL). A name is ASCII:
`lab.fn_canonical_variable` folds only `A`-`Z` and ASCII white space, since
`lower()` and `\s` follow the collation (`lower('İ')` is `i` under one and
two characters under another), and `variable_name_ck` refuses every other
character. `trg_variable_guard` forbids
renaming a variable and, once it has any value or a form version binds a
field to it (§3.9), freezes `value_type` and `units` and lets `applies_to`
only grow: the units are part of what every stored value means, and a
published field states them. Such an edit takes a lock per variable that
the value policy, `lab.fn_set_variable` (before it compares the units it was
given) and `trg_form_version_policy` take shared, so the freeze holds
against a first value or a version written at the same moment.

**Write and read functions.** `lab.fn_set_variable(kind, id, name, p_number
| p_text, p_units, p_label, p_description, p_note, p_by)` is the one write
path: it canonicalises the name, defines the variable on first use (type
from the value given), refuses units that differ from the definition and a
retired variable, and appends a `set`. Two first writers of one new variable
are compared too: the one whose definition meets the other's row (its
`INSERT ... ON CONFLICT` waits for that row to commit) compares the value
type and units it asked for with the definition it found, and is refused when
they differ, in `lab.fn_define_variable` and `lab.fn_set_variable` alike.
`lab.fn_unset_variable` appends an
`unset`; `lab.fn_define_variable` defines without setting; and
`lab.fn_variable_number` / `lab.fn_variable_text` return one current value
for use inside an ordinary query. All of them run with the caller's
privileges, so `lab_ro` is stopped at the `INSERT`.

**Corrections carry variables, in the database.** Unlike tags, which the
clients carry, `trg_event_carry_variables` /
`trg_artifact_carry_variables` (`AFTER INSERT`, through
`lab.fn_carry_variables`) copy the predecessor's current values onto a
superseding row, keeping each value's `set_at` and `set_by`, so every client
and a correction typed into psql behave the same.

**Attribution.** `set_login` is stamped by `trg_variable_value_stamp_login`
like the other `*_login` columns (§4). `set_by` is filled with
`fn_current_person()` by the write functions, not by the trigger, so a
carried-forward value keeps the `set_by` it had.

### 3.9 Forms

A form is a data-entry page for one session of one subject, built in the
browser (`web/forms/`). The user guide, the definition format and the server
are in [forms.md](forms.md); this is the data model.

| Table | Purpose |
|---|---|
| `form` | A **template**: `name` (primary key, the variable-name rule, never changes: `trg_form_guard`), `label`, `description`, `retired_at`. Mutable, recorded in `row_history`; `lab_rw` may update `label`, `description` and `retired_at` only. |
| `form_version` | The template's content, **append-only**: `(form_name, version)`, `definition` (`jsonb`), `note`, `created_by`, `created_login` (stamped). `trg_form_version_policy` numbers versions 1, 2, … under a per-template advisory lock and refuses a definition `lab.fn_form_definition_problems` faults, so a raw `INSERT` is held to the same rules as `lab.fn_publish_form`. |
| `subject_form` | A template **put to use for one subject in one project** (by default the subject's own; a subject used in another project has its forms there). `UNIQUE (subject_id, project_id, form_name)`. `form_version` is the version new entries use, moved to another one, newer or older, explicitly. `trg_subject_form_version_policy` refuses a version that does not exist or that stores a field under a retired variable. Mutable (`form_version`, `notes`, `retired_at`) and recorded in `row_history`; `trg_subject_form_guard` keeps the subject, project and template fixed (a subject rename's cascade excepted). |
| `observation_event` | Detail row of an **entry**: which subject form, template and version it was made on, and the session's free-text `session_label`. The `(subject_form_id, form_name)` FK ties the entry's template to the subject form's; `trg_observation_event_policy` ties its subject (on `event`) to the subject form's. |

**An entry is an event.** When the session happened is `event.occurred_at`,
who entered it `recorded_by` / `recorded_login`; a correction supersedes it
and `lab.fn_retract` withdraws it, exactly like any other event. A session
here is a label and a time, not necessarily a `lab.session` folder;
`event.session_id` links one when there is one.

**Its values are variables on the event.** Each field of a template is bound
to a `lab.variable` (numbers for the number and integer widgets, text for the
others), so values are typed, unit-checked, append-only and login-stamped,
and a correction carries them forward by `trg_event_carry_variables`. The
note every entry has is the reserved text variable `entry note`; it can be
changed later (`lab.fn_set_entry_note`) without a correction, and every
earlier text stays in the log. Its definition is frozen from the start, for
everyone, the owner included: `trg_variable_guard` refuses a change of its
`value_type`, `units`, `applies_to` or `retired_at` (a retired or retyped
note would refuse every entry's note); its label and description stay
editable.

**Its tags are ordinary tags on the event** (§3.7). A template version can
list tags (`definition.tags`) that every entry made on it is given, and the
client can send tags chosen for the one entry (`p_tags`). Both are written
through `lab.fn_tag`, into the append-only `tag_assignment` log; there is no
tag column on the entry. Two rules are narrower than `lab.fn_tag`'s, and
`lab.fn_entry_tag_problems` is their one definition: a chosen tag must
already exist (an entry registers nothing, also not in an open namespace;
new tags are made where forms are designed, by `lab.fn_publish_form` or
`lab.fn_register_tag`), and a second tag in a single-valued namespace is
refused rather than replacing the first, so that a chosen tag cannot
displace the form's own. `lab.fn_set_entry_tags` changes an entry's chosen
tags afterwards without a correction; it never removes a tag of the entry's
form. A tag of the form retired since is left off new entries, as a retired
tag cannot be assigned. `lab.fn_tag_problem` is the check that the tags in
a definition could be put on an event at all.

**Values are kept as typed.** `lab.fn_record_observation` takes each value as
the text the user typed (a JSON string; a JSON number is refused) and
accepts a number only in the form `numeric` gives back unchanged, so `1.50`
is stored and shown as `1.50` and `1e3`, `.5` or `007` are refused with the
reason rather than rewritten (`lab.fn_form_number_ok`, which is false, not
an error, for a number with more digits than `numeric` holds;
`lab.fn_observation_problems`). Text a spreadsheet opening the CSV would run
as a formula is refused in a value, a choice option, the note and the
session label (`lab.fn_formula_problem`: a start of `=`, `@`, tab, carriage
return, or `+` / `-` before anything but a plain number). The CSV files also
carry the subject's id and its project's name as stored, so the same rule
holds a new or changed `subject.subject_id` (a rename by
`lab.fn_rename_subject` too) and `project.name`: `trg_subject_formula_guard`
and `trg_project_formula_guard` (`lab.fn_name_formula_guard`) refuse one the
function faults, with its reason, never rewriting it; `-12` is a plain number
and is accepted, `+3` is not (the function accepts no leading `+`). A field's variable
must still hold what the field says (`trg_variable_guard` keeps it so once
the version is published); an entry on one that does not is refused
(`CLB02`), and `observation_invalid` reports one stored before.

**Written once, sent many times.** The browser mints the entry's event id and
keeps the entry until the server confirms it. `lab.fn_record_observation`
stores a digest of the entry in `event.attributes.client_digest`: the same
id with the same digest is `existing` and writes nothing (checked before
anything else, so an entry already stored is never refused on replay);
another digest is SQLSTATE `CLB01`. Value problems are `CLB02` with the
problems as JSON in `DETAIL`; correcting an entry that has already been
corrected is `CLB03`, and a publication over a newer version `CLB12`. A correction holds the lock on the entry it corrects
that `lab.fn_set_entry_note` and `lab.fn_set_entry_tags` take before they
decide whether the entry is current, so a note or tags never land on an
entry whose correction has already carried the old ones, and a second
correction made at the same time is `CLB03`. An entry that was withdrawn
takes no correction, note or tags (`CLB10`): a correction would be active, and
an entry taken out as made in error would be back. For a correction the trigger
every event's correction passes holds the rule too
(`trg_event_supersede_same_type`), so `lab.fn_supersede_event` and a plain
`INSERT` are refused alike. A correction takes the
lock a retraction takes (§4.3) before it looks, so of the two at once the
second is refused. A value the correction leaves
unchanged is carried, so a variable retired since does not refuse it.

**A form changes while it is in use.** Versions are append-only, publishing moves no
subject form, and a correction stays on its entry's version. Around that:

- `lab.fn_form_changes(form, from_version, definition)` is the one comparison of two
  versions (a draft's too), one row per difference with a sentence to show. It marks
  (`asks`) what a client has confirmed before publishing: a choice's value given
  another label, and the body-weight mark removed.
- `lab.fn_publish_form(p_expect_version =>)` names the version a definition was made
  from. When another was published since, `CLB12` and nothing written: publishers are
  never merged, and none undoes another unseen.
- A new entry is on its subject form's version, read under the row's lock. It is put
  on another only when the caller says so (`p_form_version`), and only on one the
  subject form has used, which `row_history` proves. The digest covers it.
- A correction can fill in fields that later versions added
  (`p_added_values`, `lab.fn_form_later_fields`, `lab.fn_added_value_problems`): each
  is held to its field in the newest version with it, and stored as any other value on
  the event. `observation_event.form_version` stays, so such a value is recognised as
  one the version lacks; `observation_invalid` does not judge it.
- **A variable a form in use stores a field under is not retired**
  (`trg_variable_guard`): every entry with the field would be refused. In use is a
  subject form that is not retired, on a version with the field. The guard takes the
  variable's lock exclusive, the subject form's policy takes it shared, so a
  retirement and a move never pass each other. `form_variable_retired` (§4.2) reports a
  form in that state.

**Write and read functions.** `lab.fn_publish_form` (defines the fields'
variables, registers the template's tags, appends a version unless the
definition is unchanged), `lab.fn_add_subject_form`,
`lab.fn_record_observation` (an entry or its correction, in one
transaction: a new entry gets its form's tags and the chosen ones; the
correction keeps the subject form and version, sets changed values, unsets
cleared ones, carries tags and, given tags of its own, is set to them),
`lab.fn_set_entry_note`, `lab.fn_set_entry_tags`; `lab.observation_active`
(active entries with their values as stored text, their current `tags`,
and `entry_id`, the id of the first version, which corrections keep) and `lab.fn_subject_project_columns` (the column order of
a subject's CSV for a project). All run with the caller's privileges.

### 3.10 Searching listed directories

The importer, `tools/import_nas_files.py`, registers the files that are
already on the NAS: a session, the event that produced them and one artifact
per file. Its scheduled `run` searches the directories listed in
`scan_directory`, reads only files it has not seen, and registers what is new
and unambiguous; what it holds for a person is resolved by `scan` (which
writes a plan and nothing to the database) and `apply` (which writes exactly
the plan). The user guide, the tool and the layouts are in
[nas-import.md](nas-import.md); this is the data model.

| Table | Purpose |
|---|---|
| `scan_layout` | `code`, `label`. Seeded `epsych` and `intan`. See §3.1. |
| `scan_directory` | One directory to search, under a storage root. **Mutable**, recorded in `row_history`. `relative_path`, `layout`, `rig`, `pair_with` (another directory of the same root: a composite foreign key keeps the pair on one root), `time_zone` (a name from `pg_timezone_names`), `scan_interval_min` (1 to 527040), `window_start` / `window_end` (both or neither, whole minutes, wrapping midnight when the start is later), `min_age_min` (default 1440), `mode` (`off`, `report`, `register`; default `report`), `mode_changed_at`, `notes`, `created_at`, `created_by`, `created_login`. |
| `scan_run` | **Append-only.** One row when a run of one directory starts (`scan` makes none): `command` (`run` or `apply`), `mode` (`report` or `register`), `due_at` (the scheduled time the run answers, as `fn_scan_status` gave it; NULL for a run made by hand, which never moves the schedule), `started_at` (the database's clock, set by `trg_scan_run_policy` whatever the client sends; only a role with the owner's privileges gives its own), `tool_version`, `host`, `run_login` (stamped). |
| `scan_run_result` | **Append-only.** One row when a run ends: `outcome` (`ok`, `partial`, `failed`, `unreachable`), the counts of files and groups, `bytes_read`, `message` and a `details` object; `finished_at` the database's clock (`trg_scan_run_result_policy`, the same rule). A run with no result is running or was interrupted. |
| `scan_file` | **Append-only.** The scan memory: a row is appended only when what the tool sees of a file differs from its latest row. `scan_run_id`, `storage_root_id`, `relative_path` (as spelled on disk), `size_bytes`, `mtime_ns` (`st_mtime_ns`, a whole number: it is compared for equality), `group_key`, `status`, `reason_code`, `reason`, `artifact_id`. |

**`scan_file.status`** is `pending` (seen, waiting to be seen unchanged),
`registered` (this tool registered it), `known` (another client had
registered these bytes at this path; confirmed by reading them), `held` (left
for a person; `reason_code` is required) or `cleared` (a pending or held file
is no longer there). `registered` and `known` rows name an artifact, and
only they do (a `CHECK`). The composite foreign key `(artifact_id,
storage_root_id, relative_path)` to `artifact` (§3.5) makes the artifact the
one at the row's own path: a memory row that named another file's artifact
would let the tool skip a file that was never registered. There is no
subject column and no derived id, for the reason `tag_assignment` has no
`entity_id`: a stored copy of the subject would have to follow a rename.

A `pending` row may carry a `reason` too. For a file of an ePsych session
judged with a recordings directory it is the pairing state (the recording it
pairs with, or that it pairs with none), which is compared like the size and
the modification time. With the `reason_code` `changed_during_scan` it says
what a read found when the file changed while it was read; no listing writes
such a row, so the wait starts again at the next listing.

**Mutable list, append-only logs.** The list says what is registered without
anyone looking, so it is an edited table with a history; the runs and the
memory are what the tool did, so they are logs. `fn_forbid_mutation()` blocks
`UPDATE` and `DELETE` on the three logs (and `TRUNCATE` is blocked as for the
other logs). A directory with runs cannot be deleted: `scan_run` refers to
it.

**Policy triggers.**

- `trg_scan_directory_policy` keeps `mode_changed_at` the database's (the time
  the row was added, then the time of each change of mode); checks the time
  zone when the row is added or the zone changes; and takes a transaction
  advisory lock per storage root to refuse a directory that is equal to, or
  nested with, another one that is not `off`, compared with `lower()` and
  `starts_with` on a `/` boundary, never `LIKE` (where the `_` of
  `epsych_files` is a wildcard). A directory that is `off` takes no part,
  which is how one is replaced. Once the directory has a run, its storage
  root, path, layout and time zone are frozen; `scan_directory_id` and the
  `created_*` columns never change. `uq_scan_directory_path` is the
  declarative half, for equal paths. `fn_check_integrity()` reports an
  overlap that got past the trigger (`scan_directory_overlap`, §4.2).
- `trg_scan_run_policy` takes, shared, the lock that an edit of a directory's
  frozen columns takes exclusively, so that edit and a first run happen one
  after the other, never at once. A client that has inserted its `scan_run`
  row reads the directory's row again and has the values its run is
  recorded under. It also draws `scan_run_id` from the sequence and sets
  `started_at` to the database's clock, whatever the client sent (a role
  with the owner's privileges keeps the `started_at` it gives), and
  `trg_scan_run_result_policy` sets `finished_at` by the same rule: the
  schedule reads the latest run by id and counts from those two times, so a
  login that could choose them could put a search off as long as it liked
  and silence its overdue alarm.
- `trg_scan_file_policy` draws `scan_file_id` from the sequence, whatever
  the client sent, once it holds a lock per directory of the row's run, so
  `scan_file_latest` is the order in which the database took the rows.
- `trg_scan_directory_stamp_login` and `trg_scan_run_stamp_login` set
  `created_login` and `run_login` to `session_user`. `row_history` does not
  record an `INSERT`, so the creator of a directory is on the row.
- `trg_scan_directory_normalize_path` and `trg_scan_file_normalize_path`
  normalise a path as for artifacts (`lab.fn_normalized_path`), so a
  directory's path has one spelling: `a/./b`, `a//b` and `a\b\` are stored
  as `a/b`, which the nesting rule then compares.

**The schedule has one definition**, `lab.fn_scan_status(p_now)`: one row per
directory, with its settings (the window as `HH24:MI` text, the interval and
the minimum age as whole minutes), its storage root's name, its latest run,
`due_at`, `window_open`, `is_due`, `is_overdue`, `is_running` and the numbers
of pending and held files under it. `scan_directory_status` is it at `now()`;
`fn_scan_due(p_now)` is its due rows, the one longest due first;
`fn_scan_window_open(id, p_now)` is the window test alone. Times of day and
durations are built with `make_interval(mins => ...)`, so the answer does not
depend on the session's `TimeZone`, and no client does interval arithmetic.
The rules (due, `due_at` after each outcome, overdue, daylight saving) are
in [nas-import.md](nas-import.md) §5. `scan_file_latest` is the latest row
per (storage root, path), in insertion order (`scan_file_id`); `scan_held` is
its `held` rows, with `held_at` and `first_held_at`.

**Privileges.** `grants.sql` revokes `INSERT` on all five tables, and on the
views over them, from `lab_rw`, and grants no `UPDATE`. A member who could
write `scan_run` could postpone a directory's search as long as they liked,
and one who could write `scan_file` could make the search pass over a file as
registered, or hide one that is held. The list is the administrator's, like
the reference tables; a layout arrives with its module. Members read all
five. No group role is added: the scheduled search connects as a login that
inherits `lab_rw` and is granted `INSERT` on the three logs (`lab_scanner`),
and a member the owner lets manage the list is granted `INSERT, UPDATE` on
`scan_directory` by name.

### 3.11 The breeding colony and IACUC protocols

The colony's records and the lab's IACUC protocols. They come first from the
"CarasLab Master Log" sheet
([plans/master-log-migration.md](../plans/master-log-migration.md)). While that
sheet is still kept, `tools/sync_master_log.py` copies it here, one way, under a
login of its own in the group role `lab_log_sync`
([master-log-sync.md](master-log-sync.md)); after the cut-over they are kept here
only. Which of the two it is, the database says (*Where the colony is entered*,
below).

| Table | Purpose |
|---|---|
| `breeder_pair` | One breeding pair: `pair_code` (primary key, the subject-id rule: not blank, no white space at either end), `dam_subject_id` and `sire_subject_id` (subjects, `ON UPDATE CASCADE`, not the same; either may be unrecorded), `arrived_on`, `retired_on` (not before `arrived_on`), `notes`, `created_*`. Mutable, in `row_history`. |
| `litter` | One litter: `litter_id` (primary key, the same rule), `pair_code` (`ON UPDATE CASCADE`), `litter_number` (above 0, unique per pair), `born_on`, `n_pups` (0 or more), `scheduled_wean_on`, `claimed_by` (a person), `notes`, `created_*`. Mutable, in `row_history`. |
| `protocol` | One IACUC protocol: `code` (primary key, the same rule), `title`, `description`, `approved_on`, `expires_on` (not before `approved_on`), `created_*`. Mutable, in `row_history`. |
| `protocol_species_limit` | `(protocol_code, species_code)` primary key and `approved_n` (0 or more): how many animals of the species the approval letter allows, typed in by hand; `note`, `created_*`. Mutable, in `row_history`. |
| `protocol_assignment` | **Append-only.** One row each time a subject is put on a protocol: `assignment_id`, `subject_id` (`ON UPDATE CASCADE`), `protocol_code`, `assigned_on`, `note`, `attributes`, `assigned_at`, `assigned_by`, `assigned_login`. |
| `protocol_assignment_withdrawal` | **Append-only.** The withdrawal of an assignment entered in error: `withdrawal_id`, `assignment_id` (unique), `reason` (required), `withdrawn_at`, `withdrawn_by`, `withdrawn_login`. |
| `colony_entry` | One row, always: `entered_in` is `database` (members enter the colony here; a fresh install) or `master_log` (the transition). Changed by the owner only, in `row_history`. |

**Records and a log.** The pairs, litters, protocols and approved numbers
say how things are. They are corrected in place, like a subject, and every
change is in `row_history`. Which protocol an animal is on is a history: an
animal moves from one protocol to another, and an inspection asks which
animals were ever on a protocol. So it is a log, `protocol_assignment`, like
the tag and variable logs (§3.7, §3.8), and `subject` has no protocol column.
A subject's protocol now is its latest assignment that is not withdrawn
(`protocol_assignment_current`). "Latest" is the order in which the database
took the rows (`assignment_id`), not `assigned_on`: for the reason
`tag_current` gives, and because `assigned_on` may be unknown. There is no
stored derived id, for the subject-rename reason of §3.7; a rename cascades
into `subject_id`, which the rename hatch admits.

**What the record gives, and nothing more.** `assigned_on` is the date the
animal went onto the protocol as the record states it, and NULL when the
record states none: the Master Log gives no dates, and none is made up.
`n_pups` is the breeding record's pup count, kept even when it is fewer than
the animals filed under the litter. `scheduled_wean_on` is a planned date,
not an event. A litter's pair and a birth's parents are each kept as
entered; when they disagree the integrity report says so (§4.2), and neither
is overwritten.

**Withdrawal, and why it is a table of its own.** An assignment entered in
error -- the wrong animal, the wrong protocol, an assignment made twice -- is
withdrawn by appending a `protocol_assignment_withdrawal` row with the reason
(`lab.fn_withdraw_protocol_assignment`). It follows `lab.retraction` (§4.3),
the schema's way to say that a row should never have been written: one row
per withdrawn row (`uq_protocol_assignment_withdrawal`), a reason that may
not be blank, who and when, and permanent (to undo it, assign again). It is
not an `op` column in the assignment log, as `add` / `remove` are in
`tag_assignment` and `set` / `unset` in `variable_value`, because a
withdrawal is not a change of state at a point in the log. A tag `remove`
ends a tag from that row on, and the latest row decides. A withdrawal takes
the row it names out of the log's meaning wherever that row is: withdrawing a
subject's latest assignment makes the one before it current again, and a
withdrawn assignment is never counted. As an `op = 'withdraw'` row of the
same table it would leave `protocol_code` and `assigned_on` meaningless on
that row and the `assigned_*` columns naming who withdrew, and every reader
would have to skip such rows: the withdrawal table under another name.

**Policy in the database.** `trg_protocol_assignment_policy` (`BEFORE
INSERT`, so a raw `INSERT` is held to the rules of `lab.fn_assign_protocol`)
takes an advisory lock per subject, then draws `assignment_id` and sets
`assigned_at` to the database's clock, whatever the client sent. It refuses
an unknown subject or protocol; the protocol the subject is on now (a repeat
says nothing new; to correct its date or note, withdraw it and assign
again); and an `assigned_on` earlier than that of the current assignment,
which would silently become the animal's protocol now. When either date is
unknown the order cannot be told, and the row entered last is the latest. It
does not refuse an endpointed animal, an expired protocol or a protocol over
its approved number: the record is a fact the database must be able to
hold, and the integrity report says what is wrong (§4.2).
`trg_protocol_assignment_withdrawal_policy` takes the same lock, refuses an
assignment that does not exist or is already withdrawn, and sets
`withdrawal_id` and `withdrawn_at`. `trg_*_stamp_login` set `assigned_login`
and `withdrawn_login`, and fill in the person mapped to the login when the
client names nobody. `tests/check_schema_concurrency.py` checks the lock with
two writers.

**Where the colony is entered.** During the transition the Sheet takes
precedence. An animal added here meanwhile would get a subject id the Sheet also
gives, and the sync could only report it afterwards. So while
`colony_entry.entered_in` is `master_log`, what the sync copies is written by its
login (a member of `lab_log_sync`, by `session_user`) and by a role with the
owner's privileges, and refused to everyone else by
`lab.fn_require_colony_entry`, the one definition: SQLSTATE `CLB11`, message
beginning `colony records are entered in the master log until cut-over: `. The
triggers `trg_*_colony_entry` ask it, so a function, a client and a plain
statement are held alike. Held are new rows and changes of `breeder_pair`,
`litter` and `protocol`; `protocol_assignment` and its withdrawal; a new
`subject`, and a change of its `project_id`, `sex`, `date_of_birth` or `notes`;
`birth` and `endpoint` events with their details, corrections and retractions;
and the five variables the sync writes (`marking`, `lab member`, `slide box`,
`housed with which non-littermates` of a subject, `data log number` of a
project). Not held: `protocol_species_limit`, projects, people, probes, viruses and rigs, a
subject's other columns, the cascade of `lab.fn_rename_subject`, and every other
event, variable, session, file, tag and form.
A privilege could not do this: `grants.sql` would differ from the deployed
database at every drift check, a grant cannot tell a birth from a recording, and
`permission denied` tells nobody where to go.
The switch is read under an advisory lock, shared by the writers and exclusive in
a change of it, so a change never passes a colony write that is not committed,
nor the reverse (`check_schema_concurrency.py`); as with every such rule, the
write needs a READ COMMITTED transaction, whatever the switch says.
`lab_log_sync` comes with `grants.sql`; in a database without that role nobody is
in it.

**Expired.** `lab.fn_protocol_expired(expires_on, at)` is the one
definition. A protocol is in force through its expiration date, the last day
of its approval period, and has expired when the lab's calendar date at that
instant is later. The lab's date is the date in America/New_York, the zone
the Master Log's dates are read in. The instant is converted to that zone by
name, so the answer does not depend on the session's `TimeZone`;
`current_date` would (at 21:00 in Maryland it is already the next day in
UTC). An expiration date that is not recorded is not taken as passed: the
function returns NULL. A lab in another zone changes the one zone name in the
function.

**Registering a litter's pups.** `lab.fn_add_litter_pups(litter, pups,
project, species, by)` writes a subject and a birth event for each pup of a
JSON list (`subject_id`, `sex`, `birth_weight_g`), all or none. What it
records comes from the records: the date of birth is the litter's `born_on`,
the dam and sire are the pair's (one the pair does not name is left NULL),
the source is `bred_in_house`. The record gives a date and not a time, so the
event's `occurred_at` is 12:00 in America/New_York on that date with
`attributes.occurred_precision` = `day`, as for a date-only session
(`nas-import.md`). It refuses a litter with no `born_on`, a subject that
exists, and, when no species is given, a litter whose dam and sire are not
recorded with one same species. It never changes the litter's `n_pups`. It
runs with the caller's privileges. The ids to give the pups are
`lab.fn_next_pup_ids(count)`: `SUBJ-ID-` and the numbers after the highest one
in use, with at least four digits, never filling a gap. That is the one
definition of the sequence; it reserves nothing, so a caller shows the ids before
it writes, and of two that write the same ones the second is refused.

**Reads and writes.** `protocol_assignment_current` is one row per subject;
`protocol_assignment_history` is every assignment with `is_withdrawn`,
`is_current` and its withdrawal; `protocol_usage` is one row per protocol and
species with `approved_n`, `n_ever_assigned` (the distinct subjects ever
assigned and not withdrawn: what an approved number counts),
`n_current_alive` (those on it now that are not endpointed, by
`subject_current`'s rule: an active endpoint event) and `n_remaining`.
Subjects with no species recorded are a row of their own, with
`species_code` NULL. `lab.fn_assign_protocol(subject, code, assigned_on,
note, attributes, by)` and `lab.fn_withdraw_protocol_assignment(id, reason,
by)` are the write path; both run with the caller's privileges. `lab_rw`
inserts and updates the four mutable records and inserts into the two logs;
no one is granted `DELETE`. `colony_entry` is the owner's to change. `lab_ro`
reads all of it.

---

## 4. Immutability & corrections

Events are facts; facts do not change. The schema forbids `UPDATE` and `DELETE`
on all event and artifact tables, `event_input`, and the logs
`artifact_verification`, `maintenance_log`, `row_history`, `schema_version`,
`tag_assignment`, `variable_value`, `retraction`, `artifact_disposition`,
`form_version`, the importer's logs `scan_run`, `scan_run_result` and
`scan_file`, and the protocol log `protocol_assignment` with its
`protocol_assignment_withdrawal` via `fn_forbid_mutation()`. A mistake is fixed
by **appending a superseding row** whose `supersedes` points at the row it
replaces. The partial unique index on `supersedes` keeps history *linear* — a
given row can be corrected by at most one successor, so there are no forks.

`TRUNCATE` is blocked separately. It bypasses row-level triggers entirely, so
the `BEFORE UPDATE OR DELETE ... FOR EACH ROW` trigger does **not** stop it —
a single `TRUNCATE lab.event CASCADE` would silently erase the whole log and
everything hanging off it. Each protected table therefore also carries a
`BEFORE TRUNCATE ... FOR EACH STATEMENT` trigger (statement level, because
`FOR EACH ROW` is not permitted for `TRUNCATE`).

`event_input` is append-only too, but it has no `supersedes` column, so a
mis-recorded input is corrected by superseding the *consuming event* and
re-declaring its inputs. `fn_forbid_mutation()` says so in its error message
rather than giving the generic "insert a superseding row" advice that cannot be
followed there.

A row is **active** when nothing supersedes it and it has not been
retracted (§4.3). The `event_active` and `artifact_active` views encapsulate
that filter so callers never hand-roll it. `event_version` and
`artifact_version` are the full-history counterparts: every row, with
`superseded_by`, `is_retracted` and `is_current` (false for a superseded or
a retracted row), so that a reader of history cannot mistake a row that is no
longer in force for a current one. `fn_event_current` /
`fn_artifact_current` return the current version of any row, and
`fn_event_versions` / `fn_artifact_versions` its whole chain.

**Nothing is written to a version a correction has replaced.** A variable, a
tag (put on or taken off) or an input edge written there after the correction
would never be read, so it is refused (`lab.fn_require_in_force`, SQLSTATE
`23514`: *"event `<id>` was corrected by `<id>`: …"*) with a hint to use the
current version. So is a new file registered as produced by such a version
(`trg_artifact_acyclic`), which the corrected event would never list; the
exception is another place of a file that version still has (an active row of
the same bytes that names it), because a copied or moved file keeps the
producer its row names. The check takes, shared, the lock per row that a correction
of the row takes, so such a write is either committed before the correction
is inserted, and there for it to carry, or refused. A correction therefore
reads what it carries **after** it has inserted its row. A retracted row that
nothing supersedes is not refused.

**Who wrote a row.** `recorded_by`, `created_by`, `verified_by`,
`applied_by`, `retracted_by`, `set_by`, `assigned_by` and `withdrawn_by` name
a *person*. The database also records the *login* that was connected, in
`event.recorded_login`, `artifact.created_login`,
`artifact_verification.verified_login`, `tag_assignment.applied_login`,
`retraction.retracted_login`, `variable_value.set_login`,
`protocol_assignment.assigned_login` and
`protocol_assignment_withdrawal.withdrawn_login`, in `event_input.recorded_login`
(with `recorded_at` the database's too; an edge names no person), in
`subject.created_login`, `session.created_login` and the `created_login` of
`project`, `breeder_pair`, `litter` and `protocol` (which never change
afterwards: `row_history` records no INSERT), and for the importer
`scan_directory.created_login` and `scan_run.run_login`: `trg_*_stamp_login` sets each to `session_user`
whatever the client sends, the same guarantee `row_history` gives for the
mutable tables. With one login per lab member that identifies the writer
without client cooperation; with a shared login it identifies nobody. Only
rows written before pre-launch schema version 4 have `NULL`.

The two are tied by `person.db_login`: `lab.fn_current_person()` returns the
person whose `db_login` is the connected login (NULL for a login mapped to
nobody, such as a service login). Where the client names no person,
`trg_*_stamp_login` fills the person column with it (and
`fn_set_variable` / `fn_unset_variable` / `fn_define_variable` do for
variables); a person the client does name is kept, because entering a record
on someone's behalf is legitimate and the login column says who typed it.
The clients use the same function to resolve the current person. `recorded_at` and
`created_at` default to the insert time but may be supplied (a client may
expose them), so they are the client's statement, not the
database's.

**Trigger functions pin their `search_path`.** A subject rename (§4.1)
cascades into the append-only tables, and PostgreSQL runs a cascaded `UPDATE`
— and the triggers it fires — as the *owner* of the referencing table, while
an unpinned function resolves names with the *caller's* search path, in which
`pg_temp` comes first for type names. A client able to start the cascade
could therefore have had its own code run as the owner. The same holds for
every other function a privileged role calls (`fn_check_integrity` run by a
restore as the superuser, say): an unpinned one would find a better-matching
overload a member planted in a schema on the caller's search path before the
built-in it meant. So every function in schema `lab`, trigger or not, is
declared `SET search_path = pg_catalog, pg_temp` and refers to `lab` objects
by qualified name, and `grants.sql` takes CREATE on schema `public` from
PUBLIC (a new cluster does not grant it; one upgraded from PostgreSQL 14 does);
`tests/roles_test.sql` asserts all three. For the same reason the schema
should be owned by a dedicated non-superuser role, not by `postgres`.

### 4.1 The one sanctioned mutation: renaming a subject

`subject_id` is a human-typed natural key, and humans mistype it. Because it is
*the* key, correcting a typo means updating every FK that points at it — and
those land in append-only tables. Without an explicit path a mistyped animal ID
would be **permanently uncorrectable**: the referencing rows can be neither
updated nor deleted, and creating the correctly-named subject strands that
animal's history under the wrong ID forever.

So the FKs to `subject(subject_id)` declare `ON UPDATE CASCADE`, and
`lab.fn_rename_subject(old, new)` performs the rename behind transaction-local
settings (`lab.maintenance`, `lab.rename_from`, `lab.rename_to`) that
`fn_forbid_mutation()` honours for `UPDATE` only — never `DELETE`, never
`TRUNCATE`. Any session can set a custom setting, so the flag alone is not
trusted: under it, an `UPDATE` passes only if every column other than the
subject-id columns is unchanged, each changed subject-id column went from
`rename_from` to `rename_to`, the old id no longer exists in `lab.subject` and
the new one does. That is exactly the cascade of a completed rename. Every
rename is recorded in `lab.maintenance_log` (and the `subject` and `session`
row changes in `lab.row_history`). A rename may change only the case of an id;
one to another subject's id, or to one that differs from it only in case, is
refused. This is a relabelling of *who* a row is about, not a
change to *what happened*, which is why it is the only exception. It is also
why `tag_assignment` has no derived `entity_id` column (§3.7). The function
is `REVOKE`d from `PUBLIC`; grant it only to an admin role.

The function is `SECURITY DEFINER` (its `search_path` pinned like every
trigger function's), so `EXECUTE` on it is the whole permission: it changes
the key and writes `maintenance_log` with its owner's privileges, and a
delegate needs neither `UPDATE` on `subject.subject_id` (with which they
could rename by a plain `UPDATE` under hand-set settings, leaving no
`maintenance_log` row) nor `INSERT` on `maintenance_log` (with which they
could forge entries). `maintenance_log.performed_by` is `session_user`, the
login that asked, since inside the function `current_user` is the owner.

Two things keep the rename behind that function. `grants.sql` gives `lab_rw`
`UPDATE` on the descriptive columns of `subject` only, not on `subject_id`;
and `trg_subject_id_guard` refuses a change of `subject_id` by any role that
may not execute `fn_rename_subject`, so the `EXECUTE` grant is the whole
permission even where the table grants are wider (the function's own
`UPDATE` runs as its owner, who may). Without them a member could
set the three settings by hand and rename an animal with a plain `UPDATE`,
leaving no `maintenance_log` row. Under the flag a `NULL` subject id is never
filled in: only a change from `rename_from` to `rename_to` passes.

### 4.2 Integrity report

Class-table inheritance leaves one hole no constraint can close: the composite
FK guarantees a detail row cannot attach to an event of the wrong type, but
nothing can force a detail row to *exist* — that would need a constraint
deferred across two tables. A client that inserts the base event and dies
before the detail insert leaves a typed event with no payload, which reads as a
real event everywhere and renders as a blank row.

`lab.fn_check_integrity()` is the scheduled check for that and related
conditions — run it on a schedule (the deployment guides' scheduled jobs);
it has 20 checks, and an empty result means healthy:

```sql
SELECT * FROM lab.fn_check_integrity();
```

| Check | Severity | Meaning |
|---|---|---|
| `event_missing_detail` | error | Typed event whose detail row was never written |
| `event_missing_subject` | warning | Non-analysis event with no subject; only possible for rows that predate `event_subject_required_ck` in a database migrated from a pre-launch schema |
| `artifact_verification_failed` | error | Latest integrity check of a present artifact's file was `missing` or `mismatch` (by file, so it survives a correction of the artifact row). A file recorded as replaced, moved or deleted (§4.4) is not present and is not reported |
| `event_recorded_before_occurred` | warning | `occurred_at` more than a day after `recorded_at` — usually a client timezone bug |
| `artifact_never_verified` | warning | Present artifact whose file has no verification on record |
| `artifact_producer_superseded` | warning | Active artifact whose producing event has been corrected; the corrected event does not list it until the artifact is re-pointed. A correction written without its files, or a retracted file restored after its event was corrected |
| `tag_not_carried_forward` | warning | Active event or artifact whose superseded predecessor has current tags that the successor lacks; the correction drops out of the tag filters the original matched. Reported against the successor, listing the missing tags |
| `artifact_event_mismatch` | warning | Active artifact filed under a different subject or session than the event that produced it; only possible for rows that predate `trg_artifact_matches_event` |
| `input_not_carried_forward` | warning | Active event whose superseded predecessor consumed artifacts while it declares none, so lineage through it stops. A correction that re-declares a different, non-empty set of inputs is deliberate and not reported |
| `tag_cardinality_violation` | error | An entity with more than one current tag in a single-valued namespace; only possible for assignments that raced before pre-launch schema version 4 |
| `artifact_producer_retracted` | warning | Active artifact whose producing event (in its current version) has been retracted; retract the file too, or supersede it with the event it belongs to |
| `input_retracted` | warning | Active event that consumed an artifact whose current version has been retracted: the analysis rests on a file the lab has withdrawn |
| `duplicate_active_path` | warning | Two present artifacts at one path; the file can only be one of them, so one was overwritten without a `replaced` disposition (§4.4) |
| `disposed_file_found` | warning | A file recorded as replaced, moved or deleted that a later checksum check found at its path with its bytes: one of the two records is wrong |
| `observation_invalid` | warning | Active form entry whose current values break the rules of the form version it was made on (a required value unset since, a number out of range, a value whose variable's type or units are not the field's); `lab.fn_record_observation` refuses such entries, so this catches values changed afterwards by another client (§3.9) |
| `form_variable_retired` | warning | Version of a form, used by subject forms that are not retired, with a field stored under a variable that has been retired: every new entry with that field is refused. `trg_variable_guard` refuses such a retirement and `trg_subject_form_version_policy` a move onto such a version, so this reports one that got past them (triggers off). One row per form version and variable (§3.9) |
| `scan_directory_overlap` | warning | Two directories of the importer's list, neither `off`, that are the same directory or one inside the other on one storage root (compared without regard to case). `trg_scan_directory_policy` refuses such a row, but it is a trigger and not a constraint, so a pair that got past it (triggers off, or two writers under snapshot isolation) is reported. One row per pair, under the lower id (§3.10) |
| `birth_parents_disagree_with_litter` | warning | Active birth event whose dam or sire is not the one of the breeder pair its litter is of. A parent that one side does not record is not a disagreement (§3.11) |
| `protocol_limit_exceeded` | error | More distinct subjects of a species have been assigned to a protocol, and not withdrawn, than it is approved for (`protocol_usage`). Reported against the protocol code, one row per species |
| `protocol_limit_exceeded` | warning | Subjects assigned to a protocol that has no approved number recorded for their species, or whose species is not recorded: the count cannot be checked |
| `subject_protocol_expired` | error | Subject that is not endpointed whose protocol now has expired (`lab.fn_protocol_expired`: in force through its expiration date, by the date in America/New_York) |

**Severities of the colony and protocol checks.** An *error* is something
that must be acted on and does not go away by itself; a *warning* asks a
person to look. A protocol over its approved number is an error: either the
lab used more animals than its approval allows, or a record (an assignment,
a subject's species, the approved number) is wrong, and either way it must
be dealt with. So is a live animal on an expired protocol: it must be moved
to a protocol in force, or its endpoint recorded. Animals of a species for
which no approved number is recorded are a warning: it may only mean that
the number has not been typed in from the approval letter yet. A birth that
disagrees with its litter's pair is a warning, like
`artifact_event_mismatch`: two records disagree, nothing is lost, and a
person decides which is right.

**Worked example — a recording logged with the wrong sample rate:**

```sql
-- Original (wrong: 20 kHz)
INSERT INTO lab.event (event_id, event_type, subject_id, session_id, occurred_at)
VALUES ('11111111-1111-1111-1111-111111111111', 'recording', 'SUBJ-ID-0042', :sess, now());
INSERT INTO lab.recording_event (event_id, acquisition_system_code, sample_rate_hz, n_channels)
VALUES ('11111111-1111-1111-1111-111111111111', 'intan_rhx', 20000, 64);

-- Correction (right: 30 kHz) — supersedes the original, original row is retained
INSERT INTO lab.event (event_id, event_type, subject_id, session_id, occurred_at, supersedes)
VALUES ('22222222-2222-2222-2222-222222222222', 'recording', 'SUBJ-ID-0042', :sess, now(),
        '11111111-1111-1111-1111-111111111111');
INSERT INTO lab.recording_event (event_id, acquisition_system_code, sample_rate_hz, n_channels)
VALUES ('22222222-2222-2222-2222-222222222222', 'intan_rhx', 30000, 64);

-- event_active now shows only the 30 kHz row; the audit trail keeps both.
SELECT event_id, sample_rate_hz
FROM lab.event_active e JOIN lab.recording_event r USING (event_id)
WHERE e.session_id = :sess;

-- The files the original recording produced still point at it. Re-point each
-- by superseding it with a copy whose producer is the correction; the file
-- itself (root, path, checksum) is unchanged.
INSERT INTO lab.artifact (produced_by_event_id, storage_root_id, relative_path,
                          checksum, checksum_algo, size_bytes, role, format,
                          subject_id, session_id, attributes, supersedes)
SELECT '22222222-2222-2222-2222-222222222222', storage_root_id, relative_path,
       checksum, checksum_algo, size_bytes, role, format,
       subject_id, session_id, attributes, artifact_id
FROM lab.artifact_active
WHERE produced_by_event_id = '11111111-1111-1111-1111-111111111111';
```

`lab.fn_supersede_event`, which the clients' `supersedeEvent` calls, does all of
this in one transaction: the new base and detail rows, the event's
`event_input` edges, the re-pointed artifacts, and the current tags of the
event and of each re-pointed artifact:

```sql
SELECT lab.fn_supersede_event('11111111-1111-1111-1111-111111111111', '{}',
                              '{"sample_rate_hz": 30000}');
```

It takes the changes as `{column: value}` of `lab.event` and of the detail
table (or, with `p_carry_columns => false`, the whole new record), copies every
other column from the old row inside the database, and answers the new ids and
the tags carried and left out. `lab.fn_supersede_artifact` corrects one
artifact in the same way. A correction
written in SQL like the above must carry the tags itself, or
`tag_not_carried_forward` reports it; the `INSERT … SELECT` is in
[tagging.md](tagging.md) §8. It must likewise copy the event's `event_input`
rows to the new event (`input_not_carried_forward`), and if the correction
moves the event to another subject or session the re-pointed artifacts must
move with it (`trg_artifact_matches_event` rejects them otherwise).

What a correction does *not* need to do: re-verify the files (verification
follows the file, §3.5) or touch the events that consumed them. Their
`event_input` rows still name the superseded artifact — edges are immutable —
and lineage resolves them (§5). Nor does it need to carry variables: the
database copies them (§3.8).

### 4.3 Retraction

A correction replaces a statement of fact with a better one. Some rows
should never have been written at all — an event entered twice, a file
registered by mistake — and inventing a "corrected" successor for them would
be a lie. `lab.retraction` records that an event or artifact is
**withdrawn**, with a mandatory reason:

```sql
SELECT lab.fn_retract('event', '<event_id>', 'entered twice');
SELECT lab.fn_retract('artifact', '<artifact_id>', 'registered under the wrong path');
```

The row, and everything that refers to it, stays in the database; the `*_active`
views (and so `subject_current`, `fn_find_by_tags` and the clients' default
reads) stop returning it, and `event_version` / `artifact_version` show it with
`is_retracted = true`. `retraction` is append-only (one row per retracted row,
`uq_retraction_event` / `uq_retraction_artifact`), and `trg_retraction_policy`
accepts only the current version of a row, once. It decides that under a
transaction-level advisory lock per row (`lab.supersedes:<kind>:<id>`) that the
insert of a correction of the row takes as well
(`trg_event_supersede_same_type`; `trg_artifact_acyclic`, after the provenance
lock), so a retraction and a correction of one row happen one after the other: a
retraction that comes second is refused as superseded, never recorded on a row a
correction replaced meanwhile, and a correction that comes second is allowed
(below). A retraction is permanent; to bring a retracted row back, **supersede**
it: the successor is an ordinary active row. (The entries of forms are the
exception: a withdrawn one takes no correction, whichever way it is written,
§3.9.) Retracting an event does not retract the files it produced or the events
that consumed them; `fn_check_integrity()` reports those as
`artifact_producer_retracted` and `input_retracted` until they are dealt with.
`retracted_by` and `retracted_login` are filled like the other attribution
columns.

### 4.4 File disposition

An artifact row says that a file with these bytes was produced at this path.
Files then move on: a step is run again and overwrites its output, outputs
are copied to the NAS and the local copy removed, a clean-up deletes an
intermediate. The row is still a true statement of what was produced, and
the analyses that read the old bytes must go on pointing at it, so it is
neither **superseded** (a correction, which `fn_artifact_lineage` follows to
the successor -- the lineage of those analyses would then name bytes they
never read) nor **retracted** (which says it was entered in error).
`lab.artifact_disposition` records what happened to the file instead:

| Disposition | Meaning | Successor |
|---|---|---|
| `replaced` | other bytes are at the path now | the row for them, at the same path with another checksum, if registered |
| `moved` | the bytes are elsewhere now | required: the row for the same checksum at another path |
| `deleted` | the file is gone | none |
| `restored` | the same bytes are back at the path | none |

Like a verification, a disposition belongs to the **file** -- (storage root,
relative path, checksum) -- not to one row: a correction of the artifact row
describes the same file and shares its dispositions.
`lab.artifact_disposition_latest` gives each artifact row its file's latest
disposition (insertion order, `disposition_id`), and `lab.artifact_present`
is the active rows whose file is not replaced, moved or deleted (or was
restored since): where a file is now. `trg_artifact_disposition_policy` takes
an advisory lock per file and allows a disposition only while the file is
present, and `restored` only while it is not; it checks a move's and a
replacement's successor as the table says. The log is append-only, and
`recorded_by` / `recorded_login` are filled like the other attribution
columns. The checks of files in §4.2 read `artifact_present`, so a file that
is gone by design is not reported as missing; `tools/verify_artifacts.py`
checks only present files. `duplicate_active_path` then means a file was
overwritten without a `replaced` disposition, and `disposed_file_found` that
one recorded as gone was later found intact.

A file that the verifier reports `missing` because it was moved is recorded
from the MATLAB app in CarasLabDB-app (Locate file…, or the integrity
report's Find files…, which opens the same search): it looks for it by size and
checksum under a mounted storage root (optionally only among files whose
name matches a regular expression, which is also how a file registered
without its size is looked for), and `lab.fn_record_artifact_move`, which the
client's move-recording method calls, writes, in one transaction, the row of the bytes at their new path (a new
row copying the old one's event, checksum, size, role, format, subject,
session and attributes, unless one is registered there already), the check
just made of it, and the `moved` disposition. When the file moved is not
known; the app proposes the first check that did not find it, an upper
bound, and says so in the note.

### 4.5 Copies

A copy is the same bytes at another place, kept alongside the original. It
is not a move (no disposition: the original stays present) and not a
correction (no `supersedes`: each file's row is a true record of its own
file). Each file has its own `artifact` row; `lab.artifact_copy` records
that the file of `artifact_id` was copied from the file of
`source_artifact_id`, with `recorded_at`, `recorded_by` / `recorded_login`
(filled like the other attribution columns) and a `note`. Like a
disposition, the relation belongs to the files -- (storage root, relative
path, checksum) -- not to the two rows: a correction of either row
describes the same file. `trg_artifact_copy_policy` holds it to what a copy
is, under one advisory lock for all copy records:

- the two rows have the same checksum and checksum algorithm, and are at
  different places (another storage root or another relative path);
- a file is a copy of one file: a second record for the copy's file, through
  any of its rows, is refused;
- no chain of copies comes back to where it started (a copy of a copy is
  fine).

The log is append-only. `lab.provenance_edge` lists each record as a
`copy_of` edge from the copy to its source; `fn_artifact_lineage` does not
follow them, since a copy is the same bytes, not a step of the analysis.

The MATLAB app's Copy or move files window (CarasLabDB-app) records a copy
with the client's copy-recording method, which calls
`lab.fn_record_artifact_copy`: it writes in one transaction the
row of the bytes at the new place (the source row's event, checksum, size,
role, format, subject, session and attributes, as stored), the check just
made of it, and the `artifact_copy` row; an existing pair of rows is marked
with one `artifact_copy` row.

On a copy and on a move the two functions carry the file's current tags and
variables onto the row at the new place, in the same transaction, so the
file there is found by the same tag filters and has the same values. Tags
are added as new `tag_assignment` rows noted "carried forward from <id>";
variables through `lab.fn_carry_variables`, which keeps each value's
`set_at` and `set_by`. When the row at the new place was registered already
and has tags or values of its own, nothing of it is overwritten: a tag it
has is not added again, a single-valued namespace in which it has another
tag is left as it is, and with `p_skip_existing` a variable it already has
keeps its value; the answer lists what was not carried (`not_carried`), and
the clients warn. A retired tag
cannot be assigned and is not carried (as for a correction). From then on
the two rows' tags and variables are separate: an edit of one does not
change the other.

---

## 5. Provenance & the lineage query

Provenance is the DAG of `event → artifact → analysis → artifact`. Upstream
lineage of an artifact answers "everything that contributed to producing this
file": the artifact was produced by an event, that event consumed input
artifacts, each of which was produced by an earlier event, and so on.

`fn_artifact_lineage(artifact_id, 'up'|'down', follow_corrections)` walks it
with a recursive CTE (depth-guarded for safety). A NULL direction or a NULL
`follow_corrections` is refused, never read as one of the walks.

**By default it follows corrections.** Provenance edges are immutable, so
after a correction they still name the superseded rows: an analysis that
consumed raw file `a1` keeps its edge to `a1` when `a1` is corrected to `a2`.
Walked as recorded, nothing is derived from `a2`, and the ancestry of the
analysis output ends at a row `artifact_active` hides. With
`follow_corrections` (the default) each node therefore stands for its whole
correction chain and every id returned is the end of its chain
(`fn_event_current` / `fn_artifact_current`):

- an artifact is produced by the *current version* of its producing event;
- an event's inputs are those its current version declares (a correction
  re-declares them, so it is authoritative), each resolved to its current
  artifact;
- an artifact's consumers are the current events with an edge to *any* of its
  versions, and their outputs the current artifacts produced by any version of
  the event.

`'up'` and `'down'` walk this one graph, so (to the depth cap) `b` is among
the ancestors of `a` exactly when `a` is among the descendants of `b`.

**A retracted row is walked through, in both directions.** A retraction
withdraws a row from the `*_active` views; it does not change what a file was
made from or what was made from it. So a retracted event or artifact stays in
the graph and is returned like any other node, and the files beyond it are
reached: the files derived from a raw file still include those made through
an analysis that was retracted, and their ancestry still reaches the raw
file. The rows returned do not say which nodes are retracted;
`event_version` / `artifact_version` (`is_retracted`) do, and
`fn_check_integrity()` reports the active rows that rest on one
(`artifact_producer_retracted`, `input_retracted`, §4.2).

Pass `false` to walk the rows exactly as recorded, superseded and retracted
ones included — the audit view of what was written. Ancestors, as recorded:

```sql
WITH RECURSIVE lin AS (
    SELECT 0 AS depth, a.produced_by_event_id AS event_id, a.artifact_id
    FROM lab.artifact a
    WHERE a.artifact_id = :target
  UNION
    SELECT l.depth + 1, ain.produced_by_event_id, ain.artifact_id
    FROM lin l
    JOIN lab.event_input ei  ON ei.event_id = l.event_id
    JOIN lab.artifact    ain ON ain.artifact_id = ei.artifact_id
    WHERE l.depth < 64
)
SELECT * FROM lin ORDER BY depth;
```

The `provenance_edge` view exposes both edge types as a uniform edge list for
graph tooling.

---

## 6. The DDL

The full, runnable DDL is **[schema.sql](schema.sql)** — the canonical schema,
kept as a single source of truth so nothing drifts from a copy. Apply it to a
fresh database:

```bash
createdb lab && psql -d lab -f design_docs/schema.sql
```

`schema.sql` creates everything described above, in dependency order: the `lab`
schema; the reference/lookup tables; the `project` tables; the `subject` /
`session` dimensions; the colony and protocol tables (`breeder_pair`,
`litter`, `protocol`, `protocol_species_limit`, `protocol_assignment`,
`protocol_assignment_withdrawal`, `colony_entry`); the base `event` and its nine detail tables; `artifact` /
`event_input` / `artifact_verification` / `artifact_verification_repeat` /
`retraction`; the tag tables
(`tag_namespace`, `tag`, `tag_assignment`); the variable tables (`variable`,
`variable_value`); the form tables (`form`, `form_version`, `subject_form`,
`observation_event`); the importer's tables (`scan_layout`, `scan_directory`,
`scan_run`, `scan_run_result`, `scan_file`); all indexes; the immutability
(`UPDATE`/`DELETE` **and** `TRUNCATE`) and validation triggers; the identity
maintenance function, `maintenance_log`, `row_history` and `schema_version`;
the `event_active` /
`artifact_active` / `event_version` / `artifact_version` /
`artifact_verification_latest` / `artifact_verification_history` /
`provenance_edge` / `subject_current` /
`tag_current` / `entity_tags` / `variable_current` / `entity_variables` /
`observation_active` / `scan_file_latest` / `scan_held` /
`scan_directory_status` / `protocol_assignment_current` /
`protocol_assignment_history` / `protocol_usage` views; `fn_artifact_lineage()` and the
correction-chain helpers (`fn_event_current()`, `fn_artifact_current()`,
`fn_event_versions()`, `fn_artifact_versions()`), the functions that write a
correction, a move or a copy whole (`fn_supersede_event()`,
`fn_supersede_artifact()`, `fn_record_artifact_move()`,
`fn_record_artifact_copy()`), the tag functions (`fn_tag()`,
`fn_register_tag()`, `fn_tag_match()`, `fn_find_by_tags()`,
`fn_canonical_tag()`, `fn_tag_filter_problems()`, `fn_tag_problem()`), the variable functions
(`fn_set_variable()`, `fn_unset_variable()`, `fn_define_variable()`,
`fn_variable_number()`, `fn_variable_text()`, `fn_canonical_variable()`,
`fn_carry_variables()`), the form functions (`fn_publish_form()`,
`fn_add_subject_form()`, `fn_record_observation()`, `fn_set_entry_note()`,
`fn_set_entry_tags()`, `fn_form_definition_problems()`,
`fn_observation_problems()`, `fn_entry_tag_problems()`, `fn_form_tags()`,
`fn_canonical_tags()`,
`fn_subject_project_columns()`, `fn_event_original()`), the schedule functions
(`fn_scan_status()`, `fn_scan_due()`, `fn_scan_window_open()`), the
colony and protocol functions (`fn_add_litter_pups()`, `fn_next_pup_ids()`,
`fn_subject_id_key()`, `fn_assign_protocol()`,
`fn_withdraw_protocol_assignment()`, `fn_require_colony_entry()`,
`fn_protocol_expired()`),
`fn_current_person()`,
`fn_retract()` and `fn_check_integrity()`;
and the seed vocabulary
(including the starting tag namespaces). It
targets PostgreSQL 17+ (`gen_random_uuid()` is in core).

The seed `INSERT`s use `ON CONFLICT DO NOTHING`, so re-applying the file to a
database that already has the vocabulary is not a hard failure. The `CREATE
TABLE` statements are not idempotent, however — this is still a
fresh-database script. After launch, an existing database is upgraded by
applying the scripts in [`migrations/`](migrations/) in order (§3.6). Roles and privileges are in
[`grants.sql`](grants.sql), applied after either.

---

## 7. Portability notes

The schema is designed for PostgreSQL. For single-writer SQLite use, the deltas
are:

| Feature | PostgreSQL | SQLite equivalent |
|---|---|---|
| Primary-key generation | `uuid DEFAULT gen_random_uuid()` | app-generated UUID stored as `text` |
| `timestamptz` | native | ISO-8601 `text` (store UTC) |
| `jsonb` | native, GIN-indexable | `text` via the JSON1 extension (no GIN) |
| Immutability | `BEFORE UPDATE OR DELETE` triggers | equivalent `BEFORE` triggers with `RAISE(ABORT, …)` |
| Identity columns | `GENERATED ALWAYS AS IDENTITY` | `INTEGER PRIMARY KEY AUTOINCREMENT` |
| `LATERAL` subqueries | native | correlated subqueries in `SELECT` |
| Case-insensitive email uniqueness | `UNIQUE INDEX ON (lower(email))` | `COLLATE NOCASE` on the column |
| `TRUNCATE` protection | statement-level `BEFORE TRUNCATE` trigger | not needed — SQLite has no `TRUNCATE` |
| Subject-rename escape hatch | transaction-local GUC read by the trigger | a `PRAGMA`-guarded flag, or drop the triggers for the rename |
| Regex `CHECK`s on paths/checksums/tags | POSIX `~` / `!~` | `GLOB` patterns, or enforce in the client |
| `text[]` (`tag_namespace.applies_to`) and array filters (`fn_tag_match`) | native arrays, `<@`, `= ANY` | JSON `text`, or a child table `(namespace, entity_kind)`; the filter functions need rewriting as joins |

The event/artifact/provenance model itself is unchanged; only these
type/idiom substitutions apply.

---

## 8. Related documents

- [overview.md](overview.md) — purpose, philosophy, and data flow.
- [schema.sql](schema.sql) — the canonical, runnable DDL.
- [tagging.md](tagging.md) — the tag system: syntax, policy flags, filter
  grammar, corrections, and per-client usage.
- [variables.md](variables.md) — user-defined variables: naming, units,
  history, queries, corrections, and per-client usage.
- [forms.md](forms.md) — data-entry forms: templates, subject forms,
  entries, the CSV files, the server and the browser outbox.
- [nas-import.md](nas-import.md) — registering the files already on the NAS:
  the list of directories, the schedule, what is held and why, the tool.
- [mcp-server.md](mcp-server.md) — the read-only MCP interface over this schema.
- [testing-locally.md](testing-locally.md) — how to load and verify the schema
  on a scratch database.
- [grants.sql](grants.sql) — the roles and privileges every deployment guide
  applies.
- [migrations/](migrations/) — upgrade scripts for existing databases, from
  launch on; `pre-launch/` archives the pre-launch ones.
- [CarasLabDB-client](https://github.com/dstolz/CarasLabDB-client) — the
  MATLAB, Python and R clients, with their examples; programs connect through
  it (its `INTEGRATING.md`), never to this repository.

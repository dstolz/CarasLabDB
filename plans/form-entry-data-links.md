# Linking form entries to recorded data

## Context

At present a form entry (an `observation` event) is not linked to any recorded data. The forms server never passes `p_session_id`, and nothing else records a relation. Most entries describe a behavior and/or ephys session, so the lab needs a link between the two.

### Decisions taken

- **Unit of association: files (artifacts), resolved through their events.**
  - Automatic matching works on events, because an artifact row has no file time: `created_at` is when the row was inserted, and file mtimes exist only from the NAS importer.
  - Every file of a matched event is then linked. Every artifact has a producing event (`produced_by_event_id NOT NULL`).
  - The user can **change this afterwards, at the event level or at the single-file level:**
    - add another event (all its files);
    - add a single file from anywhere;
    - remove a whole event;
    - remove a single file.
  - Changes are kept as an append-only log, so the original match and every correction stay visible.
- **Agnostic to file type.** A "dataset" is any event of the subject with at least one active artifact. The rule never looks at the event type, the artifact `role` or the `format`. Recordings, behavior files, video, TDT tanks/blocks, and types or formats added later all link with no change.
  - Automatic matching skips `observation` (the entries themselves) and `analysis` (its time is when a computation ran).
  - Both kinds can still be linked by hand, except an entry to an entry.
- **Dataset time:** the event's span, from `occurred_at` to its end.
- **Entry time:** the entry's `occurred_at`, i.e. the session time on the form. It is editable, so a correction of the entry corrects the match.
- **Scope:** database, forms page, both dashboards, the MATLAB/Python/R clients, the MCP server, and a CSV column.

### Not `event_input`

- `event_input` means "consumed".
- `fn_record_observation` does not carry it to a correction, so every corrected entry would raise `input_not_carried_forward`.
- It has no way to withdraw an edge or to say who made it.

## Design

There are two halves:
- **Automatic matches are derived, never stored.** A view computes them from current data, so the order in which data arrives does not matter. An entry made before the NAS search registers the files links as soon as they appear. Corrections and retractions on either side are reflected at once.
- **The user's changes are an append-only log.** It works like `tag_assignment`: the latest row per (entry, target) decides.

### 1. Template option (`form_version.definition`)

New top-level key: `"datasets": {"link": true|false, "window_minutes": <whole number 0..1440>}`. Both inner keys are optional.
- A missing key or inner key means the default: link on, 10 minutes.
- The builder leaves the key out when it equals the default, following the `tags` precedent, so `fn_publish_form`'s identity comparison is unchanged.
- `lab.fn_form_definition_problems` (`design_docs/schema.sql` ~4844): add `'datasets'` to the allowed keys. Validate that the value is an object with only those keys, that `link` is a boolean, and that `window_minutes` is a JSON whole number in range.
- `lab.fn_form_dataset_window(definition jsonb) RETURNS interval`: IMMUTABLE, with a pinned `search_path`. It returns NULL when link is off. This is the one reading of the option.
- The window is that of the entry's own `form_version`. A correction keeps the version.
- `link: false` turns off **automatic** matching only. Manual links still work.

### 2. Matching rule: `lab.fn_entry_dataset_matches(p_subject_id text, p_at timestamptz, p_window interval)`

This one function is the definition of the rule. The view, the policy trigger and the forms page's preview all call it.
- **Candidates:** rows of `lab.event_active` of the same subject, other than `observation` and `analysis`, that have at least one `lab.artifact_active` row produced by them.
  - Any event type and any file role or format qualifies.
  - An event whose files are registered after it matches once they are.
- **Span:**
  - start `s` = `occurred_at`;
  - end `e` = `greatest(s, coalesce(<detail duration>, session.ended_at, s))`.
  - Today the only detail column holding a duration is `recording_event.duration_s`, the single type-specific term. A future type with a duration adds its column here.
- **Match** when `s - W <= p_at <= e + W`, both ends inclusive.
- **Excluded:** an event with `attributes->>'occurred_precision' = 'day'`. Its time is a made-up noon.
- The arithmetic uses only minutes and seconds, so it does not depend on `TimeZone`.
- Every match is returned; none is chosen over another. Wrong ones are removed by hand.

### 3. Table `lab.entry_data_link` (append-only log of the user's changes)

Columns:
- `link_id bigint` — drawn by the trigger after it takes its lock.
- `entry_event_id uuid NOT NULL REFERENCES lab.observation_event(event_id)`
- `target_kind text NOT NULL CHECK IN ('event','artifact')`
- `event_id uuid REFERENCES lab.event`, `artifact_id uuid REFERENCES lab.artifact`, with a CHECK that exactly the one matching `target_kind` is set. This is the shape of `retraction`.
- `op text NOT NULL CHECK IN ('add','remove')`
- `note text`
- `set_at timestamptz` — forced to `now()`.
- `set_by uuid REFERENCES lab.person` — filled from `fn_current_person()` when not given.
- `set_login text` — stamped.

It stores only uuids, so a subject rename never touches it.

`trg_entry_data_link_policy`:
1. Take the lock `'lab.observation:'||entry_event_id`, the one `fn_set_entry_note` / `fn_set_entry_tags` take.
2. Require the entry version to be current and not retracted.
3. **Event target:**
   - It must be current, not retracted, not an observation, and have at least one active artifact.
   - Its subject must equal the entry's.
4. **Artifact target:**
   - It must be current and not retracted.
   - Its subject (`artifact.subject_id`, else its event's) must equal the entry's, or be NULL (a multi-subject output). A file of another subject is refused.
5. `add` is refused when that target's latest row is already `add`.
6. `remove` is refused when the target is not linked now.
7. A `remove` needs a non-blank note (the reason).
8. Draw the id and set the time.

A target is keyed by `fn_event_original` / `fn_artifact_original`, and the entry by `fn_event_original`, so a manual row survives corrections on any side.

Also:
- Add the table to the `fn_forbid_mutation` loop with the "append-only log" message, add a `fn_stamp_login` branch, and add it to `CLAUDE.md`'s immutable-table and `*_login` lists.
- `grants.sql`: the defaults give `lab_rw` INSERT and `lab_ro` SELECT. Nothing more is needed. Verify in `roles_test.sql`.

Write paths, neither SECURITY DEFINER, both with a pinned `search_path`:
- `lab.fn_link_entry_data(p_entry uuid, p_kind text, p_id uuid, p_note text DEFAULT NULL, p_set_by uuid DEFAULT NULL)`
- `lab.fn_unlink_entry_data(p_entry, p_kind, p_id, p_note, p_set_by)`

### 4. View `lab.entry_data` (current links, one row per file)

For each active entry, a file is linked when the **most specific** decision says so:
1. **The file's own latest manual row**, if there is one: `add` links it and `remove` unlinks it. This holds whichever event the file belongs to.
2. **Else the latest manual row for the file's event:** `add` links every active file of the event, including files registered later; `remove` unlinks them.
3. **Else the automatic match** of the event, on time (`basis = 'time'`) or because the entry's `event.session_id` equals the event's (`basis = 'session'`).

Resolution of what a link names:
- Both ends resolve through `fn_event_current` / `fn_artifact_current` to active rows. A retracted target drops out, and comes back if it is corrected.
- A file-level link follows `moved` dispositions (same bytes) to the row in force.
- It does **not** follow `replaced`, since that is different bytes. The view shows the linked row with `is_present = false` and `replaced_by`, so the user can relink deliberately.

Columns:
- `entry_event_id`, `entry_id`, `subject_id`
- `artifact_id`, `event_id`, `event_type`
- `storage_root_id`, `relative_path`, `format`, `role`
- `is_present`, `replaced_by`
- `event_start`, `event_end`, `entry_at`
- `basis` (`artifact` | `event` | `session` | `time`), `window_minutes`

`fn_record_observation` and its digest are **unchanged**. Links are never part of an entry, so the outbox and replays are unaffected.

No new integrity check: the count stays at 19.

### 5. Forms page (`web/forms/`)

- **Builder:**
  - A "Recorded data" card: a checkbox "Link entries to recorded data automatically" (on by default) and "within ± [10] minutes".
  - `cleanDefinition` (`forms.js` ~2754) must carry the key, and leave it out at the default.
- **Entry form:**
  - A read-only hint under the session time: "Recorded data within ±10 min: …" or "none yet".
  - It comes from `GET api/data/match?subject_form=&occurred_at=`, which calls the SQL function, so the rule is not copied into JS.
- **Entries list:**
  - `SQL_ENTRIES` (`server.py` ~458) adds `data`: the entry's rows from `lab.entry_data`, grouped by event.
  - Each row shows a chip per event, with its type, time, number of files, the formats as stored, and the basis.
- **"Linked data…" editor** (per entry, with a shortcut in the page's existing scheme):
  - Lists the linked files grouped by event, each with its basis and a "missing" or "replaced" mark.
  - Removal works per file or per event and asks for a reason.
  - "Add":
    - (a) the subject's events with files within an adjustable range around the entry time (default ±24 h), as a whole event or file by file, from `GET api/data/candidates?entry=&hours=`;
    - (b) a path search for any file: `GET api/data/files?prefix=`, using `starts_with` on `lab.fn_normalized_path(<given>)` and never `LIKE`, bounded by a limit.
  - Each change is `POST api/entry/data` `{event_id, kind, id, op, note}`.
  - It follows every existing POST rule: the headers, `Origin`, the login check, 503 on a retryable error, and 409 with nothing written when the database refuses.
  - It needs the server: there is no outbox, the same as the baseline weight.
  - All text is set through `textContent`. No inline style.
- **CSV (`csv_export.py`):**
  - New column `Linked data` after `Tags`. Each item is `<event type> <event id>` for a whole event, or `file <artifact id>` for a file linked alone, joined by `; `.
  - Every item starts with a letter, so there is no formula risk and no rewriting.
  - **Staleness:** links change without any entry changing. The manifest will record each file's link digest, an md5 of its `lab.entry_data` rows.
  - The server's existing once-a-minute loop gains a sweep every 5 minutes: a subject whose digest differs has its CSV rewritten under `root_lock`.
  - A manual change rewrites the CSV at once. `--rebuild-csv` covers everything.

### 6. Dashboards

- **`web/live/lab_data.sql`:** add `entryData`, the rows of `lab.entry_data`, and `entryDataLinks`, the log.
  - The page never computes a match itself.
- **`web/lab-dashboard.html`:**
  - The synthetic generator emits both, consistent with its times.
  - The new entry times are drawn from a **separate** mulberry32 stream, so the existing draws, and the rest of the demo, are unchanged.
  - The demo covers in-window, out-of-window, a manual event add, a single-file add, and file and event removals.
- **Display:**
  - the subject page's entry tables get a "Data" column of event links;
  - the observation dialog gets "Linked data" (files, basis, and the change log);
  - the dialog of any event with files gets "Form entries".
- Regenerate `web/live/lab-dashboard-live.html` and extend `tests/check_lab_data.py`.

### 7. Clients (one surface, three languages)

- **MATLAB** (inline in `CarasLabDB.m`):
  - `getEntryData(EntryId=, EventId=, ArtifactId=, SubjectId=, PresentOnly=)`;
  - `getEntryDataLinks(EntryId=)`, the log;
  - `linkEntryData(entryEventId, kind, id, Note=, SetBy=)`;
  - `unlinkEntryData(entryEventId, kind, id, Note=, SetBy=)`.
  - The writes go through the SQL functions via `pWrite` in `pTransact`.
  - The `@CarasLabDBApp` GUI is not part of this change.
- **Python** `_events.py` and **R** `events.R`: `get_entry_data`, `get_entry_data_links`, `link_entry_data`, `unlink_entry_data`, with values bound. `tests/check_clients.py` must pass.
- **MCP:** `get_entry_data` and `get_entry_data_links` in `mcp-server/src/caraslabdb_mcp/tools/entries.py`, with filters and `limit`. Add `db.DEFAULT_ORDER_BY` entries for both.

### 8. Docs

- `forms.md`:
  - new §2.4 "Recorded data" (the automatic match, the editor, and how the levels decide);
  - §3, a builder bullet;
  - §6, the CSV column and its refresh;
  - §9.1, §9.2 and §9.3.
- `database-design.md` §3.9: the table, the view, the rule, and why matches are derived.
- `CLAUDE.md`, `python-r-clients.md`, `mcp-server.md`, and the `testing-locally.md` §4.1 checklist.

## Critical files

- `design_docs/schema.sql`: `fn_form_definition_problems`, the new functions, table, trigger and view, and the `fn_forbid_mutation` and `fn_stamp_login` lists.
- `web/forms/server.py`, `forms.js`, `forms.css`, `csv_export.py`.
- `web/live/lab_data.sql`, `web/lab-dashboard.html`, and the live page's generator.
- `@CarasLabDB/CarasLabDB.m`, `python/src/caraslabdb/_events.py`, `r/caraslabdb/R/events.R`, `mcp-server/src/caraslabdb_mcp/`.

## Verification

- **`tests/schema_test.sql`:**
  - Definition faults; the default left out at publish.
  - Matching: inside and outside the window, the exact boundaries, the end from `duration_s` and from `session.ended_at`, a day-precision event excluded, another subject excluded, `link:false` (no automatic match, manual links still work).
  - Type-agnostic cases:
    - a behavior event with only an `mp4` matches;
    - a TDT block of an unlisted format matches;
    - a type added to `lab.event_type` in the test matches;
    - an event with no files does not match until a file is registered;
    - `analysis` and `observation` are not matched automatically.
  - Changes afterwards:
    - add an event outside the window, and a file registered to it later is included;
    - add a single file of another event;
    - remove one file of a matched event while its other files stay;
    - remove a whole event;
    - a file-level add wins over an event-level remove;
    - re-add after a remove;
    - a moved file is followed;
    - a replaced file shows `is_present = false` with `replaced_by`;
    - a retracted target drops out and comes back when corrected;
    - an entry correction keeps every link.
  - Refusals: a duplicate add, removing what is not linked, a remove with no reason, a file of another subject, an observation as target, a non-current entry.
  - Immutability, the database's id and time, the login stamp.
- **`tests/roles_test.sql`:** `lab_ro` is refused; `lab_rw` may link and may not UPDATE or DELETE.
- **`tests/check_schema_concurrency.py`:** two concurrent adds of the same target end with exactly one row.
- **`tests/check_forms_server.py`:** publish with the key; the match preview; `data` on entries; candidates and path search; link and unlink at both levels (including 401 and 409); the CSV column; the sweep rewriting a CSV after a file is registered.
- **The other suites:** `check_lab_data.py`, the live-page freshness check, `python -m pytest python/tests`, `run_r_client_tests.R`, the MCP pytest suite, `check_clients.py`, and the MATLAB tests (new `EntryDataTests.m` against `LabScratchDb`).
- **Manual:**
  - Run the forms server against a scratch database. Make an entry, register a recording 5 minutes later, and confirm the chip and the CSV column appear without touching the entry.
  - Then remove one file, add a video from another folder by path, and confirm the view, the log and the CSV.

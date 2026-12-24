# NAS import: registering the files already on the NAS

The raw data of the lab's rigs sits on the NAS. This feature finds new files
there, works out what each one is, and registers it: a session, the event
that produced it and one artifact row per file, with its SHA-256. The
administrator keeps a list of NAS directories and how often each is
searched. A scheduled tool searches the ones that are due, reads only files
it has not seen, and registers what is new and unambiguous. Everything it is
not sure of it holds, and reports, for a person to settle.

- Tool: `tools/import_nas_files.py` and the package `tools/nas_import/`
  (`run`, `check`, `scan`, `apply`; §10)
- Data model: [database-design.md](database-design.md) §3.10
- Deployment: [deployment-windows.md](deployment-windows.md) §4.4
- Two readers: the **administrator** who keeps the list (§3, §4, §5) and the
  person who deals with **held files** (§7 to §9).

## 1. What it does and what it never does

Registration is permanent. Artifacts and events are append-only, and a
file's first row can never be entered twice, even after a retraction. So the
tool is built to be safe to run again and again, and to hold anything
uncertain.

It never:

- writes, renames or deletes anything on the NAS. It lists folders and reads
  files, and never follows a symbolic link, a junction or a reparse point;
- creates a subject. A file in a folder that is not a known subject is held
  until the subject is added to the database;
- guesses. A name it cannot read, a subject it cannot match, a pairing that
  is ambiguous, a file that is damaged is held with a reason; a file that
  changed while it was read is not registered, and its wait starts again
  (§6.3);
- concludes anything from a folder it could not list. If any folder cannot
  be listed, in the directory or in the directory it is paired with, the
  whole search of that directory fails, and nothing is registered and
  nothing is marked missing;
- deletes a row, or writes a `*_login` column (the database stamps those).

**An unattended run only adds.** It never supersedes an event or artifact,
never retracts one and never records a disposition. What would need one of
those is held (`would_correct`, `content_changed`, `late_recording`,
`registered_but_withdrawn`, §7) and left for a person, who reads a plan
(`scan`) and has it written (`apply`, §10.3).

A search that finds nothing new writes almost nothing: a file that does not
change has one row in the scan memory however often its directory is
searched.

## 2. The pieces

| Piece | What it is | Where |
|---|---|---|
| **The list** | Which directories are searched, how they are laid out and how often. Edited by the administrator. | `lab.scan_directory` (and `lab.scan_layout`) |
| **The schedule** | When each directory is next due, whether it is overdue. One definition, in the database. | `lab.fn_scan_status`, `lab.scan_directory_status`, `lab.fn_scan_due` |
| **The run log** | One row when a search starts, one when it ends. | `lab.scan_run`, `lab.scan_run_result` |
| **The scan memory** | What the tool last saw of each file and what it concluded: `pending`, `registered`, `known`, `held`, `cleared`. | `lab.scan_file`, `lab.scan_file_latest`, `lab.scan_held` |
| **The tool** | `import_nas_files.py`: `run` (scheduled, unattended), `check` (monitoring), `scan` and `apply` (the reviewed path, §10). | `tools/` |
| **The dialog** | "Scan directories…" in the MATLAB app (Ctrl+Shift+D): the list, its runs and its held files; editing for a login that may. | CarasLabDB-app |
| **The MCP tools** | `get_scan_directories`, `get_scan_runs`, `get_scan_files`: the same reads for an agent. | `mcp-server/` |

## 3. Setting up

### 3.1 A storage root and its marker

Every directory is under a storage root (`lab.storage_root`). A root is a
folder of the NAS, such as one rig's backup folder, and paths are stored
relative to it. Register it once (any member may):

```sql
INSERT INTO lab.storage_root (name, description)
VALUES ('nas-rig3', 'RIG3 backup folder on the NAS share');
```

Where the root is mounted is not in the database. Each run says it with
`--root NAME=PATH` (§10). Give each root a marker file, so that one folder
cannot be searched under two names. Put a file called
`.caraslabdb-root.json` in the root folder, holding the root's name:

```json
{"name": "nas-rig3"}
```

The tool refuses a `--root` whose marker names another root. Without the
marker nothing stops two invocations from searching one folder under two
root names, and its files would be registered under both. The marker is
never registered or held: the walker ignores it.

### 3.2 The scanner login

The scheduled search connects as its own login. It inherits `lab_rw`, which
lets it write sessions, events, artifacts and verifications, and it has
`INSERT` on the three scan logs, which `grants.sql` withholds from `lab_rw`:

```sql
CREATE ROLE lab_scanner LOGIN PASSWORD 'CHANGE_ME_SCAN' IN ROLE lab_rw;
GRANT INSERT ON lab.scan_run, lab.scan_run_result, lab.scan_file TO lab_scanner;
```

The schema's owner may run the tool as well. Why not `lab_rw`: the logs
decide what the search does next. A member who could write `lab.scan_run`
could postpone a directory's search as long as they liked, and one who could
write `lab.scan_file` could make the search pass over a file as registered,
or hide one that is held. Members read all five tables. A login in `lab_rw`
without the grant is refused at start with exit 2 (`run` and `apply`, except
for `--dry-run`), and nothing is searched.

A `lab.person` row with `db_login = 'lab_scanner'` is optional. Without it
`recorded_by` and `created_by` are NULL on what the tool registers, and
`recorded_login` and `created_login` still say `lab_scanner`.

### 3.3 Who may change the list

Only the schema owner may insert into `lab.scan_directory`, and no UPDATE is
granted to `lab_rw`. The list says what is registered without anyone
looking, so it is the administrator's, like the reference tables. To let a
member manage it, grant the table to that member's login by name:

```sql
GRANT INSERT, UPDATE ON lab.scan_directory TO jdoe;
```

INSERT and UPDATE are separate. A member with UPDATE alone can change a
directory but not add one. Whoever may UPDATE can switch a directory to
`register`, so grant it to few. Take it back with `REVOKE INSERT, UPDATE ON
lab.scan_directory FROM jdoe;`. Every change is kept in `lab.row_history`
under the login that made it, and each row names its creator
(`created_login` is stamped by the database). The grant does not include
DELETE, and a directory that has been searched cannot be deleted anyway. A
layout (`lab.scan_layout`) is a module of the tool, so only the owner adds
one (§12).

### 3.4 The scheduled tasks

Two tasks on a machine that mounts the NAS: `run` every 15 minutes, which
searches only the directories that are due, and `check` once a day, which
exits 1 when something is wrong, a failed search of the last 26 hours
included. `scan` and `apply` are run by hand (§10.3).
[deployment-windows.md](deployment-windows.md)
§4.4 has the task definitions; [deployment-linux.md](deployment-linux.md)
§5 and [deployment-synology.md](deployment-synology.md) §5 the equivalents.

Both scheduled tasks are given `--status-dir DIR` and leave
`nas_search.json` (`run`) and `nas_search_check.json` (`check`) there when
they end, whatever the outcome (`tools/task_status.py`; stale after 26
hours, `--status-stale-hours H` to change it): the exit status and one line
on what was searched, registered and held, or what is wrong. The dashboard
reads them, and `task_status.py check` tells somebody. `run --now` and `run
--dry-run`, made by hand, write none; `scan` and `apply` take no
`--status-dir`. The file of `run` is the latest wake's, so a wake that found
nothing due replaces that of a failed search. The failure stays in the
database's log, and `check` reads it there and fails (§10.2). A deployment
that does not run the search names the tasks it does run with `--expect`
([deployment-windows.md](deployment-windows.md) §4.8).

## 4. The list of directories

One row of `lab.scan_directory` is one directory to search. Add one in the
dialog (§9.2), with `CarasLabDB.addScanDirectory`, or in SQL:

```sql
INSERT INTO lab.scan_directory
    (storage_root_id, relative_path, layout, rig, time_zone, scan_interval_min)
SELECT root_id, 'epsych_files/Data', 'epsych', 'RIG3', 'America/New_York', 1440
FROM lab.storage_root WHERE name = 'nas-rig3';
```

| Setting | Meaning | Default |
|---|---|---|
| `storage_root_id` | The root the directory lies under. | required |
| `relative_path` | The directory, relative to the root. Stored in one spelling (`lab.fn_normalized_path`): `\` is read as `/`, and `.` segments, `//` and a trailing `/` are removed (`a/./b/` is `a/b`). A `..` segment, an absolute path or a drive letter is refused, and so is an empty path: the root itself cannot be listed, list its folders. | required |
| `layout` | Which module reads it: `epsych` or `intan`, or `openephys` once the owner has enabled it (§12.3). | required |
| `rig` | Recorded on the sessions registered from it. | none |
| `pair_with` | Another directory on the **same root** whose files belong with this one's. Set it on the Intan directory, naming the ePsych directory (§6.5). Both must have the same `time_zone`. | none |
| `time_zone` | The zone of the wall-clock times in the file names, and of the window. A name from `pg_timezone_names`, spelled as it is there (`America/New_York`), not an abbreviation or an offset. | required |
| `scan_interval_min` | Minutes between searches, 1 to 527040 (366 days). | required |
| `window_start`, `window_end` | The hours of the day, in `time_zone`, in which the directory may be searched: from `window_start` up to, not including, `window_end`. Both or neither. Whole minutes. Wraps midnight when the start is after the end (22:00 to 04:00). | none: any time |
| `min_age_min` | How many minutes a group of files must have been seen unchanged before it is registered (§6.3). | 1440 |
| `mode` | `off`, `report` or `register` (below). | `report` |
| `notes` | Free text. | none |

`mode_changed_at`, `created_at`, `created_by` and `created_login` are kept
by the database. The dialog and the MATLAB methods take the interval and the
minimum age as whole minutes (the dialog also as hours or days) and the
window as `HH:mm`.

### 4.1 The three modes

| Mode | What a search does |
|---|---|
| `off` | Not searched. It takes no part in the overlap rule, so this is how a directory is replaced. |
| `report` | Lists the directory, reads the headers of recognised files, and writes what it saw to the scan memory (`pending`, `held`, `cleared`). Reads no file to its end and registers nothing: no session, event, artifact, `registered` or `known` row. Its report names the groups that have been seen unchanged long enough and would be registered. |
| `register` | As `report`, and registers every group that is stable (§6.3). |

**A new directory starts in `report`.** What is registered cannot be taken
back. Add the directory, let it run once or twice, read the report and the
held files (§9), settle what needs settling (§7, §8), and only then switch
it:

```sql
UPDATE lab.scan_directory SET mode = 'register' WHERE scan_directory_id = 1;
```

Groups that were already stable in `report` mode are registered by the next
run. Switching restarts the overdue count (§5).

### 4.2 What cannot overlap, and what is frozen

- Among the directories that are not `off`, no two on one storage root may be
  equal or nested, compared without regard to case (an SMB share does not
  tell `Data` from `data`). The database refuses the second one. A pair that
  got past it is reported by `lab.fn_check_integrity()` as
  `scan_directory_overlap`, and `check` exits 1.
- Once a directory has been searched (it has a row in `lab.scan_run`), its
  storage root, path, layout and time zone are frozen: the runs, and the
  files they registered, were made under them. The interval, the window,
  `min_age_min`, `mode`, `rig`, `pair_with` and `notes` can still be
  changed.
- A directory that has been searched cannot be deleted.

**To replace a directory** (a renamed folder, another layout): turn the old
one `off` and add a new one.

```sql
UPDATE lab.scan_directory SET mode = 'off' WHERE scan_directory_id = 3;
```

The scan memory belongs to the files' paths, not to a directory row. A new
directory on the same path therefore continues from what the old one saw.

## 5. The schedule

`lab.fn_scan_status(now)` is the one definition. The tool asks it which
directories to search, the dialog shows it, and no client does arithmetic on
times. All durations are counted in minutes, and the only time zone used is
the directory's own, so the answer does not depend on any session's
`TimeZone`.

A run of a directory is **scheduled** when it answers a `due_at`. A run made
by hand (`--now`) has none and never moves the schedule. A run with no result
row is running or was interrupted, and does not count either: an interrupted
run does not stall its directory.

- **Due** when the mode is not `off`, the time has reached `due_at` and the
  window is open.
- **`due_at`**, from the latest scheduled run that has a result:

  | Latest scheduled run | `due_at` |
  |---|---|
  | none yet | the time the directory was added |
  | `ok` | its `due_at` plus the interval (not the time it actually ran, so a daily search does not start a little later every day); if that is more than one interval in the past, now: one search is owed, not one for every interval missed |
  | `partial` | now: the rest is done at once, which with a window means at its next opening |
  | `failed` or `unreachable` | when it finished plus the interval or 60 minutes, whichever is shorter |

- **Overdue** when the mode is not `off` and now is later than *D* plus the
  interval plus 26 hours. *D* is the due time of the last `ok` scheduled run
  plus one interval (the time the directory was added, when there is none),
  or the time the mode last changed, whichever is later. It is measured from
  the last search that succeeded, so repeated failures or a stopped
  scheduler make a directory overdue and do not reset it. `check` exits 1
  for it.
- **Daylight saving.** The interval is counted in minutes, so a daily
  search moves by an hour on the wall clock at a change; with a window it
  then starts at the window's next opening. A window that lies inside the
  skipped hour does not open that day. The repeated hour is harmless.
- **Window.** The window is asked again before each group is registered.
  When it has closed, the run ends `partial` and continues at the next
  opening. (A run made with `--now` ignores the window.)

Outcomes of a run (`lab.scan_run_result.outcome`):

| Outcome | Meaning |
|---|---|
| `ok` | The directory was listed completely and everything that could be done was done. |
| `partial` | It stopped early because the window closed. |
| `failed` | A folder could not be listed, a file or the connection failed, or the run broke off. Nothing was concluded from what was absent. |
| `unreachable` | The directory is missing or empty (an unmounted share looks like this). |

## 6. How a file gets registered

### 6.1 Listing

A search lists the directory completely with the file system's directory
listing: names, sizes and modification times (`st_mtime_ns`, a whole
number). No file is opened for this. A directory it is paired with (§6.5) is
listed in the same pass, whatever its mode. A directory whose stored path is
spelled on disk with other letter case fails the run. So does a partner
directory that is missing, empty or not listed completely: the run is
`failed`. (A missing or empty directory of its own is `unreachable`.)

### 6.2 What is opened

| When | What is read |
|---|---|
| A file whose name a layout recognises, not yet registered | Its **start**: for a `.mat` file the beginning of each variable, for an `.rhd` (an `info.rhd` too) its header, for a `.ts` its first packets, for a `.continuous` its 1024-byte header and the sample count of its first and last record, for a `.nwb` its first 8 bytes; a `structure.oebin` is read whole. This is how the content check is made. Files whose size alone is checked (`time.dat`, `amplifier.dat`, `amp-*.dat`, `continuous.dat`) are not opened. |
| A registered file whose size and modification time are as the memory says, whose artifact is still active and present | **Nothing**, when the cache holds its header (§11). Without a cache entry its start is read again, as for a new file. |
| A file of a stable group, in `register` mode, not yet registered | **All of it**, once: SHA-256 in 4 MiB chunks (and the MD5 as well, when another client registered a file at that path with an MD5 checksum). Its size and modification time are checked before, during and after the read, and those of every file of the group once more when the last one was read, immediately before the group is written. An ePsych `.mat` file is read a second time for a structural check: every variable is walked to its end, nested matrices included, and a compressed one is inflated. A damaged file holds its group, and only held rows are written for it. |
| A file held after it was read to its end | Not read again while it and every other unregistered file of its group keep their size and modification time: the hold stands until a person acts or a file of the group is added, changed or gone. |

A registered file whose size or modification time changed is treated like a
new one: it waits (§6.3) and is read once. If its bytes are the registered
ones (a backup tool touched it) it gets a `known` row and an `ok` check on
its existing artifact, and no artifact is written. Other bytes at the path
are held `content_changed`. A file another client registered with an MD5
checksum is compared by its MD5; one registered with a BLAKE3 checksum cannot
be compared, and is held `checksum_unsupported` before it is read.

A file that is not what the listing said when it is read (its size or
modification time differs before, during or after the read, or by the time
the last file of its group was read, or it is gone)
is not registered, and neither is its group. Its memory row (none, when the
file is gone) is `pending` with the reason code `changed_during_scan` and a
sentence giving both states; this is not a hold. The group is looked at again
at the next run (§6.3). A file that cannot be read at all (the operating
system refuses it) is not a hold either: the group waits, and the run ends
`failed` and names it.

A registered file whose artifact a person corrected (a new row for the same
file) is not read: its memory row follows the artifact to its current row,
and the run's `details.files_repointed` counts those rows. They are the only
`registered` or `known` rows a run in `report` mode can write.

### 6.3 The stability wait

A group is registered only when it has been seen unchanged for at least
`min_age_min`. It does not use modification times: a backup tool that
preserves them would make a half-copied recording look old, and a rig clock
that runs ahead would make a file look young for ever. It uses the scan
memory and the **database's clock**: a run's `started_at` and its result's
`finished_at` are set by the database whatever the tool sends (only the
schema's owner may give its own, to load the rows of an earlier day), and
the memory rows' order (`scan_file_id`) and the runs' (`scan_run_id`) are
drawn by the database too, so a login that can write the logs cannot
postpone a search, silence an overdue alarm or make an old sighting look
new.

A run registers a group only when every file listed in it now, registrable
or held one by one:

1. has a latest memory row written by an **earlier** run;
2. that row gives the same size, the same modification time, the same group
   and the same state the file would be given now, so that this run appends
   no row for any file of the group (for a pending file of an ePsych session
   that is judged with a recordings directory, the state includes its
   pairing: the recording it pairs with, or that it pairs with none and why;
   §6.5); and
3. no file that belonged to the group is gone without being recorded
   `cleared`;

and at least `min_age_min` minutes have passed between the start of the
latest run that wrote one of those rows (or wrote a `cleared` row for a file
of the group) and the start of this run.

So the time is counted from the start of the last run that saw the group
new or different. A file added, changed or gone appends a row, moves that
run forward and starts the wait again **for the whole group**. The first
sighting of a group never registers it, also with `min_age_min = 0`; the
second can. The wait is counted from the *start* of the earlier run, and its
listing ended a little later, so the true interval between the two listings
can be shorter than `min_age_min` by the length of a listing. Choose
`min_age_min` with that in mind.

A change of pairing counts as a change of the file. One listing in which an
ePsych session's recording folder is missing therefore does not let the
session be registered alone: its pending rows say that it pairs with no
recording, which differs from the earlier rows, and the wait starts again.

A file found changed while it is read (§6.2) is written as `pending` with the
reason code `changed_during_scan`. No listing writes such a row, so it never
equals what the next listing gives: that listing appends its own `pending`
row, and the wait starts at the start of *that* run, never at the run that
read the file.

When a hold is lifted (§7), the files become `pending` at the next run and
the wait starts again.

### 6.4 One group, one transaction

A group is one session's files (one recording folder, or one ePsych session
with its twin files and videos). It is registered in **one database
transaction**: the session if it is new, the event and its detail row, one
artifact per file, one `ok` verification per file (the tool has just read and
hashed it, so otherwise every file would show as `artifact_never_verified`)
and the group's memory rows. A session is registered whole or not at all,
and an interrupted run continues where it stopped.

What makes a run safe to repeat:

- Ids are deterministic (`uuid5` of the session path, and of the event type
  and source path), so a second try writes the same ids.
- Each event stores a digest of what it was registered from in
  `attributes.client_digest`. The same id with the same digest is the same
  event: its new files are added to it and it is not touched. Another digest
  would be a correction, so `run` holds the group `would_correct`.
- A file registered already with the same bytes at the same path is reused
  (`known`); `uq_artifact_file_original` makes a second registration
  impossible.
- **The copy rule.** A group with no event of its own whose raw files are,
  every one of them by checksum, raw files of exactly one active event that
  another client registered (for example from a local copy) is a copy: its
  files are added to that event, with attributes naming it (`copy_of_event`),
  and no event or session is made. This is decided after the files are read,
  so a session of another client that has the folder's label does not hold
  the group before it is read. What is not a copy is held:
  - `copy_ambiguous`: the files are those of more than one event;
  - `copy_event_mismatch`: the event is another subject's or of another type;
  - `copy_session_mismatch`: the group is an ePsych session paired with a
    recording (§6.5), and the event is in another session than the
    recording's: added to it, the session would lie apart from its
    recording;
  - `duplicate_content`: the event is one this tool registered (the same
    bytes under two names on the NAS);
  - `copy_partial`: some of the raw files, a data file (`.mat` or `.rhd`)
    among them, are raw files of another client's event and some are not, or
    no one event holds them all. An unattended run never adds part of a
    recording to another event and never makes a second event for it. (A
    file that two recordings made with the same settings share, such as an
    Intan `settings.xml`, is not a data file and decides nothing; the event
    then names the events that hold its bytes in
    `attributes.raw_files_also_in_events`.)

  A group some of whose files are registered already, all under one event,
  has its other files added to that event; a retracted event holds it
  (`registered_but_withdrawn`).
- A lock per directory (a PostgreSQL advisory lock) keeps a second process
  out of a directory being searched: it skips it. The lock only saves work;
  the ids, the unique index and the transaction are what prevent a double
  registration.

A registered event carries `attributes.import` (tool, layout, root, path, the
name the time was read from, and the override if one applied),
`captured_by_tool` (`import_nas_files`), `code_version`,
`occurred_at_source` and `client_digest`; a date-only session also has
`occurred_precision` (`day`). Find them with
`WHERE attributes->>'captured_by_tool' = 'import_nas_files'`.

### 6.5 Pairs are judged together

A recording directory (Intan) is paired with a behavior directory (ePsych)
through `pair_with`. A directory and the one it is paired with are listed
and judged together, whichever of the two is being searched, and a run
writes memory rows and registers only for its own directory's files. The
pairing is the rule of `findCopySessions.m` in ephys_analysis:

- An ePsych session is a candidate for a recording of the same subject if it
  starts between 10 minutes before and 2 minutes after the recording starts
  (both ends included). The names' wall-clock times are compared.
- Candidates are paired closest first, one to one. When a rival candidate for
  the same recording or the same ePsych session is less than 30 seconds
  further away in time than the chosen one, the whole connected set is
  ambiguous and nothing in it is paired: its ePsych sessions are held
  `pairing_ambiguous`.
- A recording shorter than 2 minutes takes no part. A session known by its
  date only (§12) is never paired.
- A paired ePsych session joins the recording's session (when the recording
  was registered from a copy by another client, the session of that
  client's event). Its files are added to another client's event (the copy
  rule, §6.4) only when that event is in the recording's session: a copy of
  an event in another session, for example the session another client made
  for it before the recording reached the NAS, is held
  (`copy_session_mismatch`), and joining the two is a correction of that
  event for a person. It is registered after its recording is, and is held
  (`paired_recording_held`) while the recording is held, or when the event it
  was registered under was retracted. Until the recording is registered it
  waits.
- A recording whose subject is not settled (`subject_mismatch`,
  `unknown_subject`, `subject_folder_case_variant`,
  `override_unknown_subject`) takes part under the subject of its folder and
  the subject in its name, so it holds the ePsych sessions of both
  (`paired_recording_held`) until an override names its subject.
- A session with no recording is registered on its own, with a session whose
  path is the ePsych file, only when no recording folder of that subject
  that could pair with it is in sight in any state. A folder that is held
  for any reason still counts, so a session near it is paired with it, and
  held, never registered alone. A recording skipped by an override no longer
  counts.
- A recording that reaches the NAS after its ePsych session was registered on
  its own is held `late_recording`: joining them would be a correction. Give
  the ePsych directory a `min_age_min` longer than the longest delay between
  the two backups.

A partner directory is listed and judged whatever its mode, so a session
that pairs with a recording on disk waits while the recordings' directory is
`off` or in `report` mode. `check` says how many groups wait so (§10.2); they
are registered once that directory is in `register` mode, or by `scan` and
`apply`. More than one directory that is not `off` may not name the same
directory in `pair_with`: the search of each of them fails, and `check`
exits 1. A directory and the one it is paired with must have the same
`time_zone`, spelled the same: the names' wall-clock times are compared as one clock. Two
different zones -- also two names of one zone, such as `US/Eastern` and
`America/New_York` -- are never paired or guessed at: the search of each of
them fails (`run` exits 1, `scan` reports the directory failed, `apply`
refuses it) with a message naming both directories and both zones, and
`check` exits 1. A searched directory's zone cannot change (§4.2): turn the
one with the wrong zone off and list its path again with the right zone (and
`pair_with`), or clear its `pair_with` -- an `off` directory that still names
its partner is judged with it.

### 6.6 Subjects and times

The subject of a group is its level-1 folder, which must be an existing
`lab.subject` row, compared exactly. A name that spells the subject with
other letter case is accepted and noted. A name that names another subject
holds the group (`subject_mismatch`) until an override names the subject.
Nothing inside a file names the subject: the tool does not read
`settings.xml`.

Names carry lab wall-clock time. The tool sends that text with the
directory's `time_zone` and PostgreSQL converts it. A time that does not
exist in the zone (skipped by a daylight-saving change) or occurs twice is
held, never converted by guessing. So is one whose start or end is not at or
after 1990-01-01 and before 2200-01-01 (UTC), the times the database accepts
(`time_out_of_range`). A file known by its date only gets
`occurred_at` of 12:00 on that date, with `occurred_precision: "day"` in the
event's attributes.

## 7. What is held and why

A held file is in the scan memory with its reason, in `lab.scan_held`. It is
never registered while the reason stands. Most holds are decided anew at
every run and end by themselves when their cause is gone (a subject added, a
file renamed, the other file arriving); the files then become `pending` and
wait again (§6.3). The exceptions are holds decided after a file was read to
its end (their reason ends in `[read: sha256=...]`), which stand until a
file of the group is added, changed or gone, or a person acts (§6.2). The
last column says what resolves a hold, and, where it names `scan`, what the
reviewed path does with it (§10.3). Every other hold is held by `scan` as
well: a plan never acts on it.

A file whose header makes its reader fail in a way the reader did not
foresee (a number too large to convert, a structure nested too deep) is held
with that reader's "bad file" code (`mat_corrupt`, `rhd_bad_header`,
`video_not_mpeg_ts`, `openephys_oebin_bad`, `openephys_continuous_bad`,
`openephys_nwb_not_hdf5`) and a reason naming what was raised; the rest of
the directory is searched as usual. Such a hold is not kept in the header
cache, so a later version of the tool that reads the file reads it again.

A reason may quote the file (a variable's name, a stream's folder). What a
database text cannot hold or a report should not is written visibly there: a
control character or a byte that is not UTF-8 as `\xNN`, a lone surrogate as
`\uNNNN`. Only what is told is written so; a path or a value that cannot be
stored as it is holds its file, and is never stored under another spelling.

| Code | Why | What resolves it |
|---|---|---|
| **Any layout** | | |
| `symbolic_link` | A symbolic link, junction or reparse point. Never followed. | Replace it by the real file or folder on the NAS. |
| `not_a_regular_file` | Neither a regular file nor a folder (device, FIFO, socket). | Remove it on the NAS. |
| `path_not_storable` | The path is not UTF-8, holds a backslash or a control character, has white space at the end of a name, a name that ends in a period (`REV-1.`, which Windows opens as `REV-1`), or holds a character outside printable ASCII (`é`, a no-break space) or one of `< > : " \| ? *`. No memory row can name it, so none is written: the file is told in the report (action `not_storable`) and in the run's `details.not_storable`, and the group it belongs to is held. | Rename it on the NAS. |
| `mtime_not_storable` | The file's modification time is outside the years 1677 to 2262, which is all the scan memory's column (nanoseconds since 1970, a `bigint`) can hold: a damaged timestamp, or a Windows one of zero (1601). As for `path_not_storable` no memory row is written: the file is told in the report (`not_storable`) and in `details.not_storable`, and its group is held. | Set the file's time on the NAS. |
| `unreadable_file` | The file could not be opened or read. Not kept in the header cache: tried again at every run. | Fix the permission or the lock; nothing else is needed. |
| `changed_during_scan` | Its size or modification time changed between the listing and reading its start, or (as a `pending` row, not a hold) between the listing and reading it to its end (§6.2). | Wait; it is looked at again at the next run, and the wait starts again (§6.3). |
| `zero_byte` | The file holds zero bytes. Held alone; the rest of its group is registered. | The file is written; it is then added to its event. |
| `not_in_subject_folder` | A file directly in the listed directory. | Move it into a subject folder. |
| `unexpected_depth` | A file deeper than the layout allows. | Move it. |
| `unrecognised_name` | The name matches no rule of the layout. | Rename it, or leave it: a stray file stays held, and stays in `lab.scan_held`, until it is gone. |
| `invalid_name_time` | The name has the form but holds a date or time that does not exist. | Rename it. |
| `name_case_conflict` | Another name in the same folder differs from it only in letter case. No override releases it. | Rename one on the NAS. |
| `listing_incomplete` | Part of the listing could not be read. It fails the whole run, so it is never in the scan memory. | Fix the folder; the next run lists it again. |
| **MAT files** (ePsych) | | |
| `mat_v73` | A MATLAB v7.3 (HDF5) file; only MAT 5.0 is read. | Save it as v7 or earlier, or leave it held. |
| `mat_not_mat5` | Not a MAT 5.0 file (a v4 file, or not a MAT file). | As above. |
| `mat_truncated` | The file ends inside its header or a variable. | Copy it again. |
| `mat_corrupt` | The structure cannot be read. Includes damage found by the structural check made when the group is registered (any variable, nested matrices included), dimensions giving more than 2^48-1 elements (more than MATLAB allows), and an ePsych `Data` of more than 2^31-1 elements. | Copy it again. |
| `mat_big_endian` | A big-endian MAT file, which is not read. | None in the tool. |
| `mat_not_epsych` | It lacks the variables `Data` and `Info` of an ePsych session. | Rename or move it. |
| `mat_data_size_unknown` | The size of `Data` cannot be read from its header. | None in the tool. |
| **ePsych groups** | | |
| `epsych_trials_disagree` | The files of one session give different trial counts. | A person looks at the files. |
| `epsych_duplicate_session` | Two sessions of one subject folder share a time and spell the subject differently. | Rename one. |
| `no_valid_epsych_file` | No file of the session is a readable ePsych file. | Fix the files. |
| `video_without_mat` | A `.ts` or `_conv.mp4` that matches no session file of its folder. | Add or rename the `.mat`, or the video. |
| `video_not_mpeg_ts` | A `.ts` file without MPEG-TS sync bytes. | Replace it. |
| `converted_video_without_source` | A `_conv.mp4` whose `.ts` is not in the folder. | Add the `.ts`. |
| `converted_video_source_held` | A `_conv.mp4` whose `.ts` is held. | Resolve the `.ts`. |
| **Intan and Open Ephys groups** | | |
| `not_in_recording_folder` | A file directly in a subject folder. | Move it. |
| `unrecognised_folder` | A folder whose name is not the layout's recording folder name (`intan`: `<name>_<yyMMdd>_<HHmmss>`; `openephys`: `[<text>_]<yyyy-MM-dd_HH-mm-ss>[_<text>]`). | Rename it. |
| `not_acquisition_output` | A file in a recording folder, at any depth, that the acquisition system does not write there (§12.2, §12.3): a spike sorter's output, a manifest, typed notes. It is no part of the recording: it never holds the recording's own files, nor restarts their wait, and `scan` never offers to register it. A file that another client registered at its path is not held: nothing is left to decide. | A person registers it, for example as an output of the analysis that wrote it; or it stays held. |
| **Intan groups** | | |
| `recording_folder_without_rhd` | A recording-named folder with no `.rhd` directly in it. Still takes part in pairing. | It is registered once an `.rhd` arrives. |
| `rhd_in_subfolder` | An `.rhd` in a subfolder of a recording folder. | Move it. |
| `intan_split_format` | Retired: nothing produces it any more (the split formats are read, §12.2). | — |
| `intan_mixed_format` | An `info.rhd` beside other `.rhd` files, or both `amplifier.dat` and `amp-*.dat` files: two save formats in one folder. | A person separates the recordings on the NAS. |
| `intan_info_has_data` | An `info.rhd` that holds data blocks after its header. | A person looks at the recording. |
| `intan_split_no_time` | A split-format recording without `time.dat`. | Copy the recording again. |
| `intan_dat_partial_sample` | `time.dat` is not a whole number of 4-byte samples. | Copy the recording again. |
| `intan_split_no_amplifier_data` | A split-format recording with neither `amplifier.dat` nor `amp-*.dat` files. | A person looks at the recording. |
| `intan_dat_size_mismatch` | `amplifier.dat` is not 2 bytes x enabled channels x samples, or an `amp-*.dat` not 2 bytes x samples (samples: `time.dat`'s size / 4). | Copy the recording again. |
| `intan_dat_channel_mismatch` | The `amp-*.dat` files are not exactly the enabled amplifier channels `info.rhd` names. | Copy the recording again, or a person looks at it. |
| `rhd_unknown_version` | The main version of an `.rhd` is not 1, 2 or 3. | None in the tool. |
| `rhd_bad_magic`, `rhd_truncated`, `rhd_bad_header`, `rhd_partial_block` | An `.rhd` that is not one, ends inside its header, holds a value the reader will not accept (a sample rate RHX does not offer; in a version 3 file, a signal group whose amplifier-channel count differs from its channel records), or is not a whole number of data blocks. Holds the whole recording. | Copy the recording again. |
| `rhd_header_mismatch` | The `.rhd` files of one recording disagree on sample rate or channel count. | A person looks at the recording. |
| `rhd_no_amplifier_channels` | The header (or `info.rhd`) has no enabled amplifier channel. | None in the tool. |
| `rhd_duration_inexact` | Retired: nothing produces it any more (the recording is registered with the duration left empty, §12.2). | — |
| **Open Ephys groups** | | |
| `openephys_no_data` | A recording folder with no `structure.oebin`, `.continuous` or `.nwb` file. | It is registered once a data file arrives. |
| `openephys_oebin_bad` | A `structure.oebin` that is not UTF-8 JSON, is over 16 MiB, or names a stream without a usable folder name, a positive rate (at most 10^12 Hz and at least 10^-6 Hz, written with at most 32 digits) or a channel, with a `num_channels` that disagrees, or twice. | Copy the recording again, or a person looks at it. |
| `openephys_missing_continuous_dat` | A stream that a `structure.oebin` names has no `continuous.dat`. | Copy the recording again. |
| `openephys_partial_sample` | A `continuous.dat` that is not whole samples of its stream's channels (2 bytes each). | Copy the recording again. |
| `openephys_unindexed_data` | A `continuous.dat` that no `structure.oebin` names. | A person looks at the recording. |
| `openephys_continuous_bad` | A `.continuous` file whose header is not accepted: not the Open Ephys data format, a version below 0.2, a block length other than 1024, no positive sample rate (within the bounds of a `structure.oebin`'s), or a record that does not hold 1024 samples. | Copy the recording again, or a person looks at it. |
| `openephys_partial_record` | A `.continuous` file that is not its header plus whole 2070-byte records. | Copy the recording again. |
| `openephys_unrecognised_continuous` | A `.continuous` file not named `<processor>_[<name>_]<channel>[_<n>].continuous`. | Rename or move it. |
| `openephys_nwb_not_hdf5` | A `.nwb` file without the HDF5 signature at byte 0. | Copy the recording again. |
| **Subjects and overrides** | | |
| `unknown_subject` | The level-1 folder is not a known subject (`TEST`, `videos`, a misspelt folder, a subject not yet in the database). A folder is compared with the ids as they are written: `SUBJ-ID-0597` is not the subject `SUBJ-ID-597`, although the database refuses the two as separate subjects. | Add the subject to the database, or an override that skips the folder or names the subject (§8). |
| `subject_folder_case_variant` | The folder matches a subject only when case is ignored. | Rename the folder, or an override that names the subject. |
| `subject_mismatch` | The name says one subject and the folder another. | An override that names the subject. |
| `override_unknown_subject` | An override names a subject that does not exist. | Add the subject, or correct the override. |
| **Pairing** | | |
| `pairing_ambiguous` | Another candidate lies within 30 seconds (§6.5). | Skip one of the recordings with an override, or fix the names. |
| `paired_recording_held` | The recording it pairs with is held or not registrable, or was registered under an event that was retracted. | Resolve the recording. For a retracted one, a person decides whether the recording is registered again (`scan` and `apply`) or the session is registered on its own. |
| `session_label_conflict` | Two sessions of one subject would get the same label. | A person looks at the two. |
| **Against the database** | | |
| `would_correct` | The group's event is in the database with another digest: registering would be a correction. | `scan` plans the correction and `apply` writes it, after a person has read the plan (§10.3). |
| `content_changed` | Other bytes at a registered path: registering them would record the registered file as replaced. Raw data should not change. | `scan` plans a new artifact with the old one recorded `replaced`; `apply` writes it. Several registered files at the path: `scan` holds it too. Bytes that were registered at the path before (a file put back) are `registered_but_withdrawn`. |
| `late_recording` | A recording arrived for an ePsych session already registered in a session of its own. Joining them is a correction. The ePsych session is itself held `would_correct` meanwhile. | `scan` plans the ePsych event corrected into the recording's session (`move_session`) and the recording as new; `apply` writes both. |
| `path_case_conflict` | The path differs only in case from a registered one, from another listed path, or from the path of a session. | Rename on the NAS. |
| `registered_but_withdrawn` | The file's artifact, or the group's event, was retracted, or the file was recorded as moved, replaced or deleted. Also a file at a registered path whose bytes are again those of an earlier row there that was so withdrawn (a file put back after it was recorded `replaced`): `run` and `scan` hold it alike, since neither a new artifact nor a replacement can register those bytes. A file's first row can never be entered twice. | A person decides in the database (a `restored` disposition, or superseding a retracted row; for a file put back, the row there now recorded `replaced` and the earlier one `restored`), then `scan` and `apply`: the file is `known`. |
| `copy_ambiguous` | The group's files are files of more than one event already in the database (§6.4). | A person looks at the events named in the reason. |
| `copy_event_mismatch` | The event the files already belong to is another subject's or of another type. | As above. |
| `copy_partial` | Some, not all, of the raw files (a data file among them) are raw files of another client's event, or no one event holds them all (§6.4). | `scan` plans `attach_copy`, adding the rest to that event, when every matching file is in one event of the same type and subject; otherwise a person decides. |
| `copy_session_mismatch` | An ePsych session paired with a recording whose files are a copy of another client's event in another session than the recording's (§6.5). Decided after the files are read; the hold stands while they stay as they are. | A person corrects that event into the recording's session (or decides the files are not that session's), then `scan` and `apply`. |
| `duplicate_content` | The group's raw files, or some of them, hold bytes this tool registered already under another name. | A person looks at the paths named in the reason. |
| `session_conflict` | The session the group needs cannot be used: another session holds its label or path, or belongs to another subject, or (a paired session) the session of its recording does not exist or has none. For a session of another client with the folder's label this is decided after the files are read, and only when they are not a copy of that session's files. | A person relabels or moves the other session, then `scan` and `apply`. |
| `local_time_nonexistent`, `local_time_ambiguous` | The name's wall-clock time does not exist in the zone, or occurs twice (§6.6). | A person decides the time. |
| `time_out_of_range` | The recording or session starts, or ends (its start plus its duration), outside the times the database accepts: from 1990-01-01 up to, not including, 2200-01-01, UTC. Held before anything is read to its end; the reason gives the time. | Correct the folder's name; for a duration from a damaged header, copy the recording again. |
| `group_too_large` | The group has more than 2000 files (`engine.MAX_GROUP_FILES`). One transaction takes an advisory lock per file, and more would fail with "out of shared memory" at PostgreSQL's default `max_locks_per_transaction` of 64 with `max_connections` 100. It is held before anything is read. | A person registers it in parts, or raises `max_locks_per_transaction`. |
| `project_locked` | The subject's project is locked (`lab.project_locked`), so the database takes nothing new about the subject. Held before anything is read to its end, by `run` and `scan`; the reason names the project. | Remove the lock, if the files are to be added (`lab.fn_unlock_project`, or *Projects* on the forms page). The files are then registered after their usual wait. |
| `checksum_unsupported` | A file is registered at this path with a checksum algorithm this tool cannot compute (BLAKE3; it compares SHA-256 and MD5). | A person compares the file. |

Not held, only reported: an empty folder (`empty_folder`), the files under a
folder an override skips (`override_skip`), names ignored on purpose
(`.DS_Store`, `Thumbs.db`, `desktop.ini`, `@eaDir`, `#recycle`, `_gsdata_`,
names that start with `~$`, in any letter case, the root marker, and a file
named `.<name>.caraslabdb-partial-<8 hexadecimal digits>`: the hidden name
under which the MATLAB app writes a copy until it is verified, left when that
copy was cut off) and
registered files that are not in the listing (`missing`: recording a deletion
is a person's decision, `lab.artifact_disposition`). The code
`not_a_subject_folder` is retired: nothing produces it any more
(`unknown_subject` took its place).

Every listed file ends in exactly one place: a group's files, a held file, a
reported file or an ignored one. After a search the counts add up to the
files on disk, which can be checked against an independent listing
(`Get-ChildItem -Recurse -File`).

## 8. Overrides

An overrides file is a reviewed CSV that tells the tool what a person
decided about a subject. It is given to `run` and to `scan` with
`--overrides FILE`; the plan that `scan` writes carries the rows it was made
with, and `apply` interprets the tree again with exactly those. Rows:

| Column | Meaning |
|---|---|
| `root` | The storage root's name. |
| `relative_path` | A path under it: a group's folder, an ePsych session's base path (without extension) or its `.mat` path, any one file of a group, or a level-1 folder. |
| `subject_id` | A subject of the database, or the word `skip`. |
| `reason` | Why. Stored on the event. |

```
root,relative_path,subject_id,reason
nas-rig3,intan_files/Data/SUBJ-ID-1225/SUBJ-ID-1255_260709_095155,SUBJ-ID-1225,name says 1255; the folder and the timing say 1225
nas-rig3,epsych_files/Data/TEST,skip,test subject
```

- A group-level row names the subject whatever the folder says. `skip` leaves
  the group unregistered and reported.
- A folder-level row (a level-1 folder) can only `skip` it: everything under
  it is reported, not held. A group-level row wins over a folder-level one.
- The file is UTF-8, with the header above (a BOM is allowed). No value may
  be empty or have white space at an end, a path must be clean, and a
  (root, path) may appear once. A malformed file is refused before anything
  is written, with the line.
- A row that matches nothing is listed at the end of the report.
- The reason is part of the event's digest. Rewording a reason of a group
  already registered makes the run hold it as `would_correct`.
- An override cannot resolve `name_case_conflict`: it cannot say which
  spelling is meant.
- Adding, changing or withdrawing an override after its group was registered
  changes the group's digest, so it is a correction: `scan` plans it and
  `apply` writes it. A correction to another subject moves the old session
  aside; when the override is withdrawn, the path goes back to the subject's
  own session (§10.3).

Overrides stay a file, not part of the database. A scheduled run reads the
file at every start, so keep it where the service account can read it and
under version control.

## 9. Reading the results

### 9.1 Reports

`--report-dir DIR` writes two files for each directory run in which something
happened: a file seen for the first time or changed, a registration, a hold
that began or changed, a file cleared, a registered file that is missing, a
group that would be a correction, or an error. A failed or unreachable run
is reported unless the run before it failed in the same way. They are named
`<run start, UTC>_dir<scan_directory_id>_run<scan_run_id>`, with `.csv` and
`.txt`. A `--dry-run` names them `..._dryrun`.

The text report starts with the run's line and the totals ("Files now:
registered, known, pending, held, reported, ignored"), then lists groups
(registered, would be registered now, waiting with the time from which they
may be registered, held, held because it would be a correction, changed
while read, errors) and files (seen new or changed, held with the reason,
cleared, registered, registered already with the same bytes, missing from
the listing). The CSV has one row per line of that, with these columns:

| Column | Meaning |
|---|---|
| `what` | `file`, `group` or `directory` |
| `action` | For a file: the row written (`pending`, `held`, `cleared`, `registered`, `known`), `missing`, or `not_storable` (a path or a modification time the database cannot store: nothing is recorded, its group is held). For a group: `registered`, `would_register` (stable; `report` mode or `--dry-run`), `waiting`, `held`, `would_correct`, `changed` (a file changed while it was read) or `error`. For a directory: `failed` or `unreachable`. |
| `root`, `path` | The storage root's name and the path under it (a group's folder or base path). |
| `group_key` | The group the file belongs to. |
| `reason_code`, `detail` | Why it is held, and the sentence for people. |
| `size_bytes`, `mtime_ns` | As listed. |
| `artifact_id`, `event_id` | Of a registered or known file; the event a file was registered under. |
| `until` | For a waiting group: from when it may be registered (UTC). |

`apply --report-dir DIR` writes the same two files, with the same columns,
for each directory it applied to (not for `--dry-run`): a `group` row per
group with `action` `applied` or `refused` (the plan's action and, for a
refusal, the reason are in `detail`), a `file` row (`registered` or `known`)
for each file written, and a `group` row with `action` `note` for each note
(a tag that could not be carried). The text ends with a line saying whether
the files were read again (§10.3). A report that cannot be written does not
undo anything: what was applied stands, and `apply` exits 1.

The result row of every run (`lab.scan_run_result`) holds the counts as
columns and the rest in `details`: `totals` (the files now, by state, and
`not_storable`: listed files whose path or modification time no row can hold),
`files_opened` and `files_read` (files opened for their start, files read to
their end), `files_repointed`, and lists with `count`, `digest` and the first
50 entries (`missing`, `not_storable` (paths as told: bytes of a name that
is not UTF-8 as `\xNN`), `would_correct`, `would_register`, `held_groups`);
a report is also written when one of these lists changes.
The counts are those of `database.RESULT_COUNTERS`, which says what each one
counts: `files_registered` is files newly registered (one artifact row and one
`ok` verification each), `files_known` files read and found registered
already, `files_pending`, `files_held` and `files_cleared` the rows written,
and `groups_registered` the groups written (a new event, files added to an
event, a copy attached, or, for `apply`, a correction).

### 9.2 The dialog

"Scan directories…" in the toolbar of the MATLAB app (CarasLabDB-app), or Ctrl+Shift+D, opens
the list. Every member can open it.

- **The list** shows for each directory: root, path, layout, mode, how often
  ("Every"), the hours it may be searched, the minimum age, the last run with
  its outcome ("running", or "interrupted" when a run has no result and is
  not running any more), when it is next due, and the files pending and held
  under it. The State column says `off`, `overdue`, `running` or `due`; an
  overdue row is shaded and an `off` row grey.
- **The form** under it edits the selected directory, or a new one (Ctrl+N).
  Ctrl+S saves it. The interval and the minimum age are a number and a unit.
  What is wrong is said under the form and nothing is written then; a
  refusal by the database (an overlap, a frozen column, an unknown time
  zone) is shown with the database's own message. Once a directory has been
  searched, its root, path, layout and time zone are disabled, with a tooltip
  that says to turn it off and add another. Without INSERT or UPDATE on
  `lab.scan_directory` every control that writes is disabled and the top
  line says so.
- **The tabs** at the bottom list the selected directory's runs, and its
  **Held files** with the reason code and the sentence of each.
- Ctrl+R reloads, Esc closes, Ctrl+? lists the keys. The window's size and
  position are remembered.

### 9.3 SQL, MATLAB and MCP

SQL (every member may read these):

```sql
-- every directory, with the schedule
SELECT scan_directory_id, storage_root, relative_path, mode, last_run_outcome,
       due_at, is_due, is_overdue, n_pending, n_held
FROM lab.scan_directory_status;

-- what is waiting for a person
SELECT storage_root, relative_path, reason_code, reason, first_held_at
FROM lab.scan_held
ORDER BY reason_code, relative_path;

-- the latest runs of one directory
SELECT r.scan_run_id, r.started_at, r.command, r.mode, x.outcome,
       x.files_registered, x.files_held, x.message
FROM lab.scan_run r LEFT JOIN lab.scan_run_result x USING (scan_run_id)
WHERE r.scan_directory_id = 1
ORDER BY r.scan_run_id DESC LIMIT 20;
```

`lab.scan_held.first_held_at` is when the file was first held for this
reason, without interruption. `lab.scan_file_latest` is each path's current
state; `lab.scan_file` is the whole log.

MATLAB (`CarasLabDB`):

```matlab
T = db.getScanDirectories();                          % the schedule, as the database gives it
H = db.getScanFiles(Status="held", StorageRootId=1, PathPrefix="epsych_files/Data/");
R = db.getScanRuns(ScanDirectoryId=1, Limit=20);
c = db.canEditScanDirectories();                      % c.Insert, c.Update
```

`addScanDirectory`, `updateScanDirectory` and `getScanLayouts` write and
read the list; their help says what each takes.

MCP: `get_scan_directories` (with `due_only` and `overdue_only`),
`get_scan_runs` and `get_scan_files` (`status="held"`, `reason_code`,
`relative_path_prefix`, `latest_per_file=False` for the whole log). They
read the same views.

## 10. The tool

```
python tools/import_nas_files.py COMMAND [options]
```

| Command | What it is | Writes to the database |
|---|---|---|
| `run` | The unattended search of the directories that are due (§10.1). | Yes: the scan logs, and what it registers. |
| `check` | The monitor (§10.2). | No. |
| `scan` | The reviewed path, first half: reads, and writes a plan to a folder (§10.3). | No. |
| `apply` | The reviewed path, second half: writes exactly a plan (§10.3). | Yes. |

The connection comes from the libpq environment (`PGHOST`, `PGPORT`,
`PGDATABASE`, `PGUSER`, `PGPASSWORD` or the password file). It needs
Python 3 and `psycopg` v3 (`pip install "psycopg[binary]"`). The login of
`run` and `apply` inherits `lab_rw` and has `INSERT` on the three scan logs
(`lab_scanner`), or is the schema's owner; both refuse to start without
(exit 2, except with `--dry-run`). `check` and `scan` only read. Every
command exits 2 on a usage or connection error, and `--help` of each says so.

### 10.1 `run`

The unattended search. It reads the due directories (`lab.fn_scan_due()`,
the longest due first) and searches each in turn: takes its lock, appends the
`lab.scan_run` row, lists, remembers, registers (mode `register`), appends
the result row, writes the report.

| Option | Meaning |
|---|---|
| `--root NAME=PATH` | Where storage root NAME is mounted here; repeatable, at least one. Refused: an unknown root, a path that is missing or empty (an unmounted share), two paths one inside the other (two Windows drives or shares are never nested), a root whose marker names another root. A due directory whose root was not given is skipped and counted. |
| `--directory ID` | Only this `scan_directory_id`; repeatable. |
| `--now` | Search the named directories (or all that are not `off`) whether due or not. A run made by hand: it records no `due_at`, never moves the schedule and does not ask whether the window is open. Naming an `off` directory is refused. |
| `--overrides FILE` | The overrides CSV (§8). |
| `--cache-file FILE` | The header cache (§11). A cache that cannot be written is a warning in the run's line, not an error. |
| `--report-dir DIR` | Where the reports go (§9.1). Created if missing. |
| `--log-file FILE` | Append one line per process run, `OK` or `ERROR`. The folder of this file must exist. |
| `--status-dir DIR` | Write `DIR/nas_search.json` when the run ends (§3.4). The folder must exist; a file that cannot be written is a warning and does not change the exit status. None with `--now` or `--dry-run`. |
| `--status-stale-hours H` | After how many hours without a new file the task counts as stale (default 26). |
| `--dry-run` | Write nothing to the database, the cache or a report; read no file to its end; print the text report of what would be done. |

Exit status:

| Code | Meaning |
|---|---|
| 0 | Every directory searched ended `ok` or `partial`. Directories skipped (locked by another process, root not given, no longer due) do not change it. |
| 1 | Some directory ended `failed` or `unreachable`, or a report could not be written to `--report-dir` (the run's rows stand and the other directories are still searched). |
| 2 | A usage or connection error, including a login that may not write the scan logs, and a lost connection that could not be restored. Nothing, or not everything, was searched. |

When the connection drops the tool reconnects once and takes its lock again,
or stops. A group is never half written.

### 10.2 `check`

```
python tools/import_nas_files.py check [--root NAME=PATH ...] [--log-file FILE]
                                       [--status-dir DIR] [--status-stale-hours H]
```

It searches nothing and writes nothing. It prints each directory that is not
`off` with its pending and held files and its last outcome, and exits 1 when
a search of one of them ended `failed` or `unreachable` in the last 26 hours
(`--failed-within HOURS`; 0 switches this off), when
a directory is overdue (§5), when two listed directories overlap, when more
than one directory that is not `off` names the same directory in `pair_with`
(none of them can be searched, §6.5), when a directory that is not `off` is
paired with one of another `time_zone` (its searches fail, §6.5), or when a
directory that is due lies on
a storage root not given with `--root`. The last test is skipped, and says
so, when no `--root` is given. Held files do not make it fail: read them
(§9). It also says how many groups wait for a recording whose directory is
not in `register` mode (§6.5); that does not change the exit status.

A failed search is read from `lab.scan_run_result`, by the database's clock,
so it is reported also when a later wake or a later search went well; a daily
check sees each one once. One line per directory gives the latest failure,
`failed at …` or `unreachable at …` (UTC), then `searched successfully since at
…` or `not searched successfully since`, the number of failures when there
were several, and the run's message. For *not searched successfully since*:
put right what the message names (mount the share, restore the folder, give
the login its access) and search once by hand (`run --now --directory ID`);
for a failure searched successfully since, find out why it happened if it
comes back. The searches counted are those of `run`, by hand (`--now`) too,
not those of `apply`, which tells the person who runs it. What leaves no
ended run in the log is not seen here: a usage or connection error (exit 2), a
directory not searched because the connection was lost as it was started, a
run that was interrupted, a report that could not be written (exit 1 of
`run`, `nas_search.json` of that wake and `--log-file` say those; a directory
that stays unsearched becomes overdue).

Schedule it and alert on it, as for `backup_lab.py --check`. Exit 0 means
none of this; 2 is a usage or connection error. With `--status-dir` it leaves
`nas_search_check.json` (§3.4).

### 10.3 `scan` and `apply`

The reviewed path: for what an unattended run holds, and for a first look at
a tree. A person reads a plan, and `apply` writes exactly that plan.

```
python tools/import_nas_files.py scan --root NAME=PATH ... --directory ID ... --out DIR
                                      [--overrides FILE] [--cache-file FILE]
python tools/import_nas_files.py apply PLANFILE --root NAME=PATH ...
                                      [--only GROUP_KEY ...] [--dry-run] [--reread]
                                      [--cache-file FILE] [--report-dir DIR]
                                      [--log-file FILE]
```

**`scan`** reads the named directories (in any mode; name a directory and the
one it is paired with together, so that a pair is judged together) and the
database. It writes **nothing** to the NAS, the database or the cache file
(`--cache-file` is read, never written), and it makes no `lab.scan_run` row.
It reads to their end the files an action would write (SHA-256, and the MD5
where another client registered one; an ePsych `.mat` is also checked
structurally). It does not wait: whether the files are old enough is decided
by `apply`. `--directory` (at least one), `--root` and `--out` are required.
Directories that name a partner (the recordings) are read before the others.
Into `--out` it writes, named for the database's clock in UTC
(`plan_<yyyyMMddTHHmmssZ>`):

- `.jsonl`, the plan, in the format `caraslabdb-nas-plan/2`: one JSON line
  per record (the plan's head, the overrides it was given, each directory
  with the time of its complete listing, each held file, each group and the
  time its files were read), and an end line (below);
- `.csv` and `.txt`, the report to read, with the columns of §9.1. For a group
  `action` is what the plan does with it; for a file it is the file's state.
  For every group the plan acts on they also show what `apply` will write:
  the event (subject, time and zone, duration, trial count, detail), the
  session made or used (its label, path, start with its zone, duration and
  rig), sessions moved aside, given back their path or given a note, the
  artifact rows that a correction supersedes (each with its root and path),
  files recorded as replaced, a copy's extra files, and that tags, input
  edges and variables are carried when the plan is applied. The CSV carries
  these as rows with `what` `event`, `session` and `artifact`.

A group's action:

| Action | What `apply` writes |
|---|---|
| `register` | A new session (unless it exists), the event and its detail row, one artifact per new file. |
| `add_files` | New files on the group's event, which is there with the same digest. |
| `attach_copy` | The group's files are added to an event another client registered; no event or session is made. For a paired ePsych session, only an event in its recording's session (§6.5). Also the rest of a group some of whose data files are already in one event of the same type and subject (`copy_partial`, §6.4); the report lists those files as the copy's extras. |
| `correct` | The event is there with another digest. A new event supersedes it (the report lists each changed value, old and new), the event's inputs are carried, each active artifact of the old event is superseded by a row of the new one (every file of the event, including files other clients put on other roots, each named with its root and path), tags are copied (a retired tag is skipped and noted), and the database carries variables. |
| `move_session` | A `correct` whose only change is the session: a recording arrived for an ePsych session registered on its own. The session it leaves stays and gets a note. |
| `none` | Nothing to do. |
| `wait`, `held` | Not carried out; the reason code and the sentence say why. `wait`: a paired session whose recording is neither registered nor in this plan, so scan both directories together. |

A file in a group the plan acts on is `new`, `replace` (other bytes at a
registered path: a new artifact, and the old file is recorded `replaced` by
it), `known` (registered already with these bytes: a memory row and an `ok`
check), `registered` (unchanged, nothing written) or `held`. A correction to
another subject cannot reuse the session: the old session is moved aside
(its path gets the suffix `#superseded-by-<new session id>` and a note) and a
session of the new subject takes the path. When the override is withdrawn
later, the subject's own session is given its path back, with a note.

**`apply`** carries out the groups whose action writes something, each in
one transaction, and refuses a group, writing nothing for it, unless all of
this holds. A plan that is not usable at all is refused with exit 2 and
nothing is written (the first bullet).

- The plan is as it was written (the digest on its last line matches its
  lines, and the line count), has the format `caraslabdb-nas-plan/2`, carries
  the overrides it was made with, names only storage roots given with
  `--root`, and was made against this database (its name, oid and the
  cluster's system identifier). `--only` names a group of the plan that
  acts. The login may write the scan logs (not for `--dry-run`).
- The directory is as the plan says: its storage root has the name the plan
  gives (not only the same id), and its path, layout and time zone are the
  same; nobody else is searching it (a directory another process holds is
  refused with all its groups); it is paired with the directory the plan
  says.
- The directory and its partner are listed completely again, and
  interpreted again with the plan's overrides (file headers only; nothing is
  hashed). A listing that cannot be made completely refuses every group of
  the directory.
- The plan's listing of the directory is at least the directory's
  `min_age_min` old (the database's clock, the directory's value now).
- Every listed file of the group has the size and modification time the plan
  recorded, and the group is as the scan found it: the same files with the
  same sizes and times, none added, none gone, and the same subject, session,
  label, rig, time and zone, detail, override and pairing. A recording that
  grew, or whose partner arrived, after the scan is refused, with the
  difference named.
- The database is as the scan found it: the event (current, same digest, not
  retracted), the event a copy is added to, the artifacts at the group's
  paths, each registered file still current and present, the active artifacts
  of an event being corrected, the sessions involved and their paths, a
  session about to be made not blocked, and the events that hold the raw
  bytes of a copy. A paired session is applied after its recording (the plan
  lists the recordings first): its session must exist by then, or the group
  is refused.
- A paired ePsych session (`register`, `attach_copy`, `correct`,
  `move_session`) goes into its recording's session, the session the plan
  names for its event: inside the group's transaction, the recording's event
  must still be registered there (its current version, not retracted, in
  that session; in a dry run, a recording the plan registers in it counts).
  A recording corrected into another session, or retracted, since the scan
  refuses the group, and nothing is written apart from it. (`add_files`
  only adds files to the session's own event, wherever that is.)
- With `--reread`: each file the action writes is read to its end again, a
  `.mat` of an ePsych session is checked structurally again, and the SHA-256
  is the plan's. Without it the files are **not read again**: `apply` takes
  every SHA-256 from the plan, and the verification rows carry the time of
  the scan's read.
- The database accepts the group's transaction. A refusal by the database
  is reported as the group's reason.

A refused group is reported and the others go on. `--only GROUP_KEY` applies
one group (repeatable). `--dry-run` makes every check and writes nothing (no
run row, no report). `--report-dir DIR` writes the report of §9.1. `--cache-file`
is read, never written. `apply` works on a directory in any mode and does not
ask whether its window is open. A run is recorded in `lab.scan_run` with
command `apply`, mode `register` and no `due_at`, so it never moves the
schedule; its result is `ok`, or `failed` when a group was refused, and its
details name the plan (file and SHA-256), the groups applied and refused and
whether the files were read again. Applying a plan again refuses the groups
already applied: the database is no longer as the scan found it. Run it as
the scanner login or the owner.

**What the plan's digest protects.** The last line of a plan holds a SHA-256
over every line before it, so that a plan edited by accident or truncated is
refused. It is a plain SHA-256 with no key: whoever can write the plan can
also compute a new digest, and `apply` then takes every value from the plan,
the SHA-256 of each file among them, unless `--reread` reads the files again.
Keep plans where only the people who review them can write. The plan names
the database by its name, oid and the cluster's system identifier. These do
not tell a physical clone of the cluster (a restored base backup, a promoted
standby) from the original: do not apply a plan to a clone of the database it
was made against unless that is what you mean.

Exit status of `scan`: 0 when a plan was written for every named directory; 1
when a directory could not be listed completely (it is in the plan as
failed, and nothing is planned for it); 2 on a usage or connection error. Of
`apply`: 0 when every group the plan acts on (all, or those named with
`--only`) was applied; 1 when any was refused, also because another process
holds its directory, or a report could not be written; 2, with nothing
written, for a plan that was edited or truncated, has another format, was made
against another database or names a storage root not given, and on a usage or
connection error, including a login that may not write the scan logs. Groups
the plan holds or lets wait are never applied and do not count.

## 11. The header cache

`--cache-file` names a JSON file in which `run` keeps the header results of
registered files, so that they are not opened again every time. `scan` and
`apply` read it for the listings they make and never write it. It is an
optimisation only:

- A missing, unreadable or malformed cache loads as empty, and every file
  not in it is read exactly as without one.
- An entry is trusted for the key it was stored under (storage root, path,
  size, modification time) and for nothing else. A file whose bytes changed
  while its size and modification time did not would be answered from the
  cache. That is the same assumption under which registered files are not
  read again at all.
- Only the entries of files whose registration is confirmed are used or
  kept. An entry that is damaged, hostile, or written by an older reader is a
  miss. The file is replaced atomically, so its folder must exist; a cache
  that cannot be written is a warning in the run's line and changes nothing
  else.
- Nothing in it decides what is registered: no hash and no database row
  comes from it.

Delete the file at any time.

## 12. Layouts

A layout is a module of the tool that turns a directory tree into **groups**
(one session and one event each, with its files). `lab.scan_layout` lists
the layouts a directory may be given: `epsych` and `intan`. The tool also
implements `openephys`, which the owner enables (§12.3). The
walker lists the tree; a layout only interprets the listing. TDT Synapse
tanks have no layout yet: the lab's TDT folders have not been profiled.

### 12.1 `epsych`

Tree: `<directory>/<subject folder>/<files>`, no deeper folders.

| Name | Becomes |
|---|---|
| `<SUBJ>_<yyMMdd>T<HHmmss>[_<suffix>].mat` | Behavior data, start to the second. A suffix is one run of letters and digits (`_psych`, `_delay`). |
| `<SUBJ>_<dd-Mon-yyyy>[_A\|_B].mat` and `<SUBJ>_<yyMMdd>.mat` | Behavior data, date only. |
| `<stem>.ts`, `<stem>-<n>.ts` | A session video, where `<stem>` is the stem of one of the session's `.mat` files or `<SUBJ>_<stamp>`. |
| `<stem>_conv.mp4` | A converted video of `<stem>.ts` of the same folder. |

- `<SUBJ>` is any run of characters without `_` or white space. A subject id
  that contains `_` is not recognised: its files are held
  `unrecognised_name` (§13).
- Name first, then content. A `.mat` file must be MAT 5.0 with the top-level
  variables `Data` and `Info`; the trial count is the number of elements of
  `Data`, read from the variable's header. A `.ts` file must show MPEG-TS
  sync bytes at the start of its first packets.
- Files sharing the subject (as spelled) and the date or time text are one
  session and one event: the twin files `_psych`, `_delay` and so on, and the
  videos. Their trial counts must agree. The session's identity never
  depends on which files exist, so adding a twin or a video later changes
  neither the session, the event, the label nor the digest.
- Session: `label` is the base stem `<SUBJ>_<stamp>`; `relative_path` is
  `<directory>/<subject folder>/<SUBJ>_<stamp>.mat` whether or not that plain
  file exists (unless it is paired: it then joins the recording's session).
  Event: `behavior`, with `trials_completed`.
- Artifacts: a `.mat` is role `raw`, format `mat`, attributes
  `{"kind": "epsych"}`; a `.ts` role `video`, `{"kind": "video"}`; a
  `_conv.mp4` role `video`, `{"kind": "video_converted", "converted_from":
  <path>}`. Every artifact also holds `source_mtime`, the modification time
  as listed.
- A member held for a reason that depends on the moment (`unreadable_file`,
  `changed_during_scan`) holds the whole session: what could be read at that
  moment must not decide it.

### 12.2 `intan`

Tree: `<directory>/<subject folder>/<name>_<yyMMdd>_<HHmmss>/<files>`. A
**recording folder** is a folder directly under a subject folder with a name
of that form. It is registrable when it holds at least one `.rhd` file
directly in it (compared without regard to case).

Three save formats of Intan RHX are read. Which one a folder holds is decided
by the files directly in it:

| Format | Files | Values from |
|---|---|---|
| Traditional | one or more `.rhd` files (header and data blocks) | each `.rhd` header and size |
| One file per signal type | `info.rhd` (header only), `time.dat`, `amplifier.dat`, other signal types' `.dat` | `info.rhd`; samples = `time.dat` bytes / 4; `amplifier.dat` must be 2 x channels x samples bytes |
| One file per channel | `info.rhd`, `time.dat`, `amp-<channel>.dat` per enabled amplifier channel, other signal types' `.dat` | `info.rhd`; samples as above; each `amp-*.dat` must be 2 x samples bytes, and their names exactly the enabled channels of `info.rhd` (compared without letter case) |

The other `.dat` files of the split formats (auxiliary, supply, analog and
digital inputs and outputs, filtered or spike outputs) are registered with
the recording and their sizes are not checked. The values inside `time.dat`
are not read.

- **What RHX writes** into the folder is the recording: one session, one
  `recording` event, and one artifact per file, role `raw`, attributes
  `{"kind": "raw", "reader": "intan"}` plus `source_mtime`. These are, by
  name (compared without regard to letter case) and directly in the folder:
  the `.rhd` files, `settings.xml`, the live notes
  `notes_<yyMMdd>_<HHmmss>.txt`, and, when an `info.rhd` is there (or no
  `.rhd` at all yet), the `.dat` files of the split formats: `time`,
  `amplifier`, `lowpass`, `highpass`, `spike`, `auxiliary`, `supply`,
  `analogin`, `analogout`, `digitalin` and `digitalout`, or
  `amp-`, `low-`, `high-`, `spike-`, `aux-`, `vdd-` and `board-` with the
  channel's name. (The names are those of RHX's source,
  `Engine/Processing/SaveManagers`.) A zero-byte file of these other than an
  `.rhd` is held alone.
- **Anything else** in the folder, at any depth, is no part of the recording:
  a spike sorter's folder, a `_manifest.json`, `notes.txt`, a `.dat`
  converted for a sorter. Each such file is held by itself
  (`not_acquisition_output`, §7). It never holds the recording or restarts
  its wait, whichever comes first, and a file another client registered (the
  output of an analysis event) is left alone. The one exception is an `.rhd`
  in a subfolder: it is recorded data in an unexpected place and holds the
  recording (`rhd_in_subfolder`).
- Session: `label` is the folder name, `relative_path` the folder,
  `started_at` from the name and `ended_at` that plus the duration. Event:
  `acquisition_system_code` `intan_rhx`, `modality` `ephys`, and from the
  headers `sample_rate_hz`, `n_channels` (enabled amplifier channels) and
  `duration_s` (the samples over the sample rate, exact; in the traditional
  format the sum of each file's samples).
- **A duration without a finite decimal** (most recordings at 30 kS/s and
  15 kS/s) is never rounded: `duration_s` and the session's `ended_at` are
  left empty, and the event says why in `attributes.left_empty`, with the
  exact number of samples and rate, as does the report (note
  `duration_inexact`). A sample rate without one (3333 1/3 S/s) is left empty
  in the same way (`sample_rate_inexact`). The pairing (§6.5) compares the
  exact fraction.
- Held: files directly in the listed directory or in a subject folder; a
  folder of another name; a recording whose `.rhd` files cannot be read or
  disagree; an `.rhd` (an `info.rhd` too) in a subfolder; a split-format
  recording whose files are missing or of other sizes than `info.rhd` and
  `time.dat` give, or two formats in one folder (the `intan_*` codes of §7).
  A link, a special entry, an unstorable name or an unstorable modification
  time holds the whole recording when the entry's name is one of the
  recording's files (`b.rhd` followed by a space); any other is held by
  itself.
- Which files are the recording's data, for the copy rule (§6.4): the
  `.rhd` files other than `info.rhd`, `amplifier.dat` and `amp-*.dat`.
  `settings.xml`, `info.rhd` and `time.dat` can be byte for byte the same in
  two recordings, and match nothing by themselves.
- Not read: the timestamps inside the data blocks. Gaps and resets of the
  acquisition clock are not detected: the duration is samples over rate.

### 12.3 `openephys`

**Not enabled as installed.** This layout has never read a real folder of
the lab (§13), and a registration is permanent, so `lab.scan_layout` has no
row for it and a directory cannot be given it (the database refuses it: no
such layout). The schema's owner enables it:

1. In a database restored from a backup (`tools/restore_lab.py`), not in
   production, insert the row, list the directory that holds a real folder in
   `report` mode, and make a plan with `scan` (§10.3), which writes nothing.
2. Compare the plan with what the lab knows of those recordings: the files
   taken as the recording's, the start, the sample rate, the channel count,
   the duration.
3. When they agree, insert the row in production:

```sql
INSERT INTO lab.scan_layout (code, label) VALUES ('openephys', 'Open Ephys recording folders');
```

Tree: `<directory>/<subject folder>/<recording folder>/<files>`, where the
recording folder is named as the Open Ephys GUI names it,
`[<text>_]<yyyy-MM-dd_HH-mm-ss>[_<text>]`: its date-and-time folder with the
optional prepended and appended text, each joined by one `_` and itself
without `_` or white space. The time is the recording's start, in the
directory's time zone.

- **What the GUI writes** into the folder is the recording: one session, one
  `recording` event, one artifact per file, role `raw`, attributes
  `{"kind": "raw", "reader": "openephys"}` plus `source_mtime`. By name
  (without regard to letter case) and place:

  | Where | Files |
  |---|---|
  | the recording folder or a `Record Node <N>` folder in it | `settings.xml`, `settings_<n>.xml`, `*.events`, `*.spikes`, `*.openephys` |
  | any depth | `structure.oebin`, `*.continuous`, `experiment<n>.nwb`, `experiment_<n>.nwb` |
  | a segment folder (one with a `structure.oebin`, or `experimentK/recordingM`) | `sync_messages.txt` |
  | `continuous/<stream>/` of a segment | `continuous.dat`, `sample_numbers.npy`, `timestamps.npy`, `synchronized_timestamps.npy` |
  | `events/` of a segment | `states`, `channel_states`, `channels`, `text`, `data_array`, `full_words`, `metadata`, `sample_numbers`, `timestamps` (`.npy`) |
  | `spikes/` of a segment | `waveforms`, `electrode_indices`, `clusters`, `metadata`, `sample_numbers`, `timestamps` (`.npy`); in a `spike_group_<n>` folder also GUI 0.5's `spike_waveforms`, `spike_times`, `spike_electrode_indices`, `spike_clusters` |

  (The names are those of the GUI's record engines, versions 0.4.6, 0.5.5 and
  the current source.) A zero-byte file of these other than a data file is
  held alone.
- **Anything else** in the folder, at any depth, is held by itself
  (`not_acquisition_output`), exactly as in `intan`: a sorter's output beside
  a `continuous.dat` or in a folder of its own, another `.nwb`, typed notes.
  A link whose name is one of the GUI's folders holds the recording.
- Subject: the subject folder, as in every layout. A prepended or appended
  text that differs from the folder (other than in letter case) is taken as
  the subject the name gives: the recording is held `subject_mismatch` until
  an override names the subject (§8). Text that is not a subject id (for
  example `_baseline`) therefore needs an override per recording.
- Session: `label` is the folder name, `relative_path` the folder,
  `started_at` from the name, `ended_at` that plus the duration when the
  duration is set. Event: `acquisition_system_code` `open_ephys`, `modality`
  `ephys`.
- Data files (at least one, else `openephys_no_data`):

| Format | Files | Read |
|---|---|---|
| Binary | `structure.oebin` in each segment folder (`[Record Node N/]experimentK/recordingM/`), `continuous/<stream>/continuous.dat` | Each stream's rate (the JSON number as written, never a binary float) and channels from `structure.oebin`; samples = `continuous.dat` bytes / (2 x channels) |
| Open Ephys | `<processor>_[<name>_]<channel>[_<n>].continuous`, one per channel and segment `<n>` | Each file's 1024-byte header (rate) and its number of 2070-byte records (1024 samples each) |
| NWB | `*.nwb` | Only the HDF5 signature; nothing else |

- A **stream** is one `structure.oebin` entry (identified by the folder above
  `experimentK/recordingM` and its folder name), or the `.continuous` files
  of one folder, processor and name. Its samples are summed over its
  segments (`recordingM` of every experiment, or `_<n>`), as the Intan
  layout sums its files.
- The event's values: `sample_rate_hz` when every stream is read and they
  all have the same rate; `n_channels` likewise (a stream's channels as
  `structure.oebin` lists them, or its `.continuous` files: auxiliary and
  ADC channels of the stream included, unlike `intan`, which counts enabled
  amplifier channels); `duration_s` when every stream gives the same exact
  duration. Otherwise the value is left empty, never one chosen among
  several, and the report and the event's `attributes.left_empty` say why
  (`detail_not_single`; a duration
  with no exact decimal, `duration_inexact`; an NWB stream,
  `openephys_nwb_not_read`). Two Record Nodes recording the same stream
  agree, so their values are set. Within one segment of an Open Ephys format
  stream, channels that disagree on rate or length leave that stream's
  values unknown.
- Held: a damaged or unreadable data file, a stream without its
  `continuous.dat`, a `continuous.dat` no `structure.oebin` names, a
  `.continuous` file of another name (the `openephys_*` codes of §7), and
  as in `intan` files outside a recording folder, folders of another name,
  links, special entries and what the database cannot store.
- Not read: timestamps and sample numbers, so gaps between records or
  between segments are not detected (the duration is samples over rate, and
  `ended_at` is start plus that duration, which is earlier than the wall
  clock end when the recording was stopped and started again), events,
  spikes, `settings.xml`.
- The copy rule's data files (§6.4): `continuous.dat`, `.continuous` and
  `.nwb` files.
- Pairing with ePsych is not defined for this layout.

### 12.4 Adding a layout

A layout is a module `tools/nas_import/layouts/<name>.py` with a function
that turns a listing into groups, held items and reported items (a file the
acquisition system does not write is held by itself,
`_common.not_acquisition`), registered
in `tools/nas_import/layouts/__init__.py`, and a row in `lab.scan_layout`
inserted by the schema's owner:

```sql
INSERT INTO lab.scan_layout (code, label) VALUES ('newlayout', 'Label shown in the dialog');
```

A row without its module names a layout nothing can read, and a module
without its row cannot be chosen: the row is what enables a layout, and it is
inserted once the layout has read real folders of the lab correctly (§12.3).
Pairing is defined only for `intan` with `epsych`. Each new layout needs its
own tests (`tests/check_nas_import_parsing.py`), and its data files a line
in `engine.is_data_file` (the copy rule, §6.4).

## 13. Limits and what is not verified

**What has not been checked**

- **No file from the lab's NAS has been read by this code.** No reader has
  met a real recording or a real ePsych file from the lab's rigs. The split
  Intan formats and the three Open Ephys formats were written from the
  formats as the readers of the neo package (0.14.6, `intanrawio.py`,
  `openephysbinaryrawio.py`, `openephysrawio.py`) read them, and are tested
  only on files built in the tests. The lab's Open Ephys folders have not
  been profiled either; the layout follows the GUI's own folder names. It is
  therefore not enabled as installed (§12.3).
- **What the checks used.** The repository's MAT 5.0 fixtures
  (`tests/testdata/nas_import`) are written by scipy, and the tests of the
  `.rhd` reader use synthetic headers built in the tests. Separately, an
  independent review checked the `.rhd` reader against files built from the
  Intan RHX writer's source, and the MAT reader against scipy's own test
  corpus and 21 MATLAB-written files in the lab's `ephys_analysis`
  repository. The scripts of that review are not in this repository, so
  nothing here re-runs it. The `.rhd` reader is a port of
  `parseIntanHeader.m` (its docstring names the RHX source files it follows);
  the MAT reader is stricter than scipy in a few ways its docstring lists.
- **Windows and SMB.** CI runs the tool on Linux only. Reading a UNC path,
  the treatment of reparse points, and the way a share reports sizes and
  modification times on Windows have not been exercised there. The
  scheduled-task definitions are not verified either.
- **PostgreSQL.** The schema, the grants and the tool's end-to-end check run
  in CI on PostgreSQL 17 and 18, and on nothing else.
- **`apply` on a real tree.** The reviewed path is checked end to end on
  fixture trees in CI (`tests/check_import_nas_files.py` drives `run`,
  `check`, `scan` and `apply`); it has not been used on the lab's data.

**Limits of the design**

- **The plan's digest is not a key** (§10.3): it catches an accident, not a
  person who can write the plan. And the database's identity (name, oid,
  system identifier) does not tell a physical clone of the cluster from the
  original.
- **`apply` does not read the files again** unless `--reread` is given: it
  takes each SHA-256 from the plan and the file's size and modification
  time from the file system. A file whose bytes changed while both stayed
  the same is registered with the plan's checksum.
- **A group of more than 2000 files is held** (`group_too_large`, §7).
- **Checksums.** A file another client registered with MD5 is compared by
  MD5; one registered with BLAKE3 is held (`checksum_unsupported`).
- **Durations at 30 kS/s and 15 kS/s are mostly left empty**
  (`duration_inexact`, both recording layouts): the duration has no finite
  decimal for most sample counts, `duration_s` is a numeric column, and the
  tool never rounds. The exact numbers are in the event's
  `attributes.left_empty`. The usual 25 kS/s is exact.
- **What the acquisition system writes is known by name** (§12.2, §12.3). A
  file of a later version of RHX or the GUI under a new name is held
  `not_acquisition_output`, beside its registered recording, until the layout
  knows it.
- **A subject id containing `_` is not recognised** in ePsych names or in
  Intan folder names.
- **Pairing compares wall-clock times**, as `findCopySessions.m` does. Across
  a daylight-saving change the comparison is off by the hour that changed.
- **The wait is counted from the start** of the earlier run (§6.3).
- **Date-only ePsych sessions are never paired** and get a session of their
  own.
- Only `.mat`, `.ts`, `_conv.mp4` (ePsych) and recording folders (Intan,
  Open Ephys) with the files their system writes are recognised. Other files
  are held. TDT Synapse, miniscope
  and the folders beside `Data` have no layout yet, nor do RIG1 and RIG2
  until their trees are profiled.
- **Open Ephys `n_channels`** counts every channel of the stream, auxiliary
  and ADC channels included; for Intan it is the enabled amplifier channels.
- **NWB files** are registered without their content being read: their
  recordings have no sample rate, channel count or duration.
- **The size of the split Intan formats' other `.dat` files** (auxiliary,
  supply, digital) is not checked; nor, for Open Ephys, are events, spikes
  or `.npy` files.
- What is inside an ePsych file beyond the trial count (protocol, box, notes)
  is not read.

**First use on real data** (the procedure of `plans/nas-file-registration.md`,
Part 4; not yet carried out):

1. Restore a backup into a new database (`tools/restore_lab.py`) and work
   there. The subjects must exist first: the tool never creates one.
2. Register the storage root, put its marker on the NAS, add the directories
   in `report` mode and run them by hand (`run --now --dry-run`, then
   `run --now`), or make a plan with `scan`, which writes nothing. Read the
   reports and the held files with the lab, and settle them in the overrides
   file.
3. Check the three points where ephys_analysis meets these rows, by copying
   sessions with it: a paired session is recognised as a copy and no second
   recording event appears; an ePsych event with two `raw` twins and a video
   is still recognised; an unpaired ePsych copy takes the importer's
   file-path session without error. If one fails, adjust the mapping before
   anything is written to production.
4. On production, add the directories in `report` mode, read the first
   reports, then switch to `register`. The first run reads every file once;
   later runs read only new files.
5. After a week, compare the counts of each directory with an independent
   listing: registered, known, pending, held, reported and ignored files add
   up to the files on disk.
6. `tools/verify_artifacts.py --root NAME=PATH` reports every registered file
   `ok`, and `lab.fn_check_integrity()` shows nothing new.

# The master log during the transition

The lab has kept its colony in a Google Sheet, the "master log". In the end
the database is the only place. Until then other lab members go on editing the
Sheet, and `tools/sync_master_log.py` copies it into the database, one way, on
a schedule or by hand. This document is for the person who sets that up, reads
its reports and ends it.

- Tool: `tools/sync_master_log.py` and the package `tools/master_log/`
- Plan and history: [plans/master-log-migration.md](../plans/master-log-migration.md)
- The colony's tables: [database-design.md](database-design.md) §3.11

## 1. The one rule

**During the transition colony facts are entered in the Sheet and nowhere
else.** Animals, litters, breeder pairs, deaths, protocols, experiments and
their notes: the Sheet takes precedence, and the database follows it. Everything
the Sheet does not hold (sessions, recordings, weights, forms, tags, files) is
entered in the database only, as it will be afterwards.

**The database holds everyone to it**, by one value that only its owner changes:
`lab.colony_entry`, one row, `entered_in`.

| `entered_in` | Colony facts are entered | `sync` |
|---|---|---|
| `master_log` | in the Sheet only | writes |
| `database` (a fresh install, and for good after the cut-over) | in the database | writes nothing and exits 1 |

The owner sets `master_log` before the first sync (§3.3) and `database` as the
last step of the cut-over (§8). `SELECT entered_in FROM lab.colony_entry;` shows
it to anyone, and `lab.row_history` who changed it and when.

**What a member meets while it is `master_log`.** Whatever the tool copies is
refused, on the forms page, in the app, in MATLAB, Python and R and in `psql`
alike, with the reason:
`colony records are entered in the master log until cut-over: subject SUBJ-ID-0123 was not added`
(SQLSTATE `CLB11`). That is:

- a new animal, of any species, also as a litter's pup; and an animal's project,
  sex, date of birth and notes;
- births and deaths (endpoint events), their corrections and retractions;
- breeder pairs, litters and protocols, and which protocol an animal is on;
- the variables `marking`, `lab member`, `slide box`, `housed with which
  non-littermates` (animals) and `data log number` (projects).

Everything else goes on: recordings, behavior, weights and husbandry, surgeries,
histology, analyses, forms, tags, files, sessions, every other variable, an
animal's strain, genotype and source, projects, people, probes, viruses, rigs, and the approved
numbers of a protocol. The forms page's *Colony* tab shows what was copied, says
so at its top and offers the approved numbers only.

The tool's login and the owner (`lab_admin`) are let through. An animal the Sheet
does not hold, such as one of another species, is therefore added by the owner;
the tool then reports it at every run as one that is in the database only.

What another login did write, before the transition or as the owner, the tool
does not overwrite. It reports the difference at every run until a person makes
the two agree.

What the tool never does: write to the Sheet; delete, retract, withdraw or
clear anything in the database; overwrite a value that another login wrote;
trim, pad, correct or complete a value; make up a date.

## 2. What the Sheet must look like

A run checks this first. If anything here does not hold, it writes nothing,
says why and exits 1.

- **The ids are typed values, not formulas.** `SUBJ-ID` in *Master Animal
  Log*, `Unique Litter ID` in *Breeding Log*, and `Dam ID` and `Sire ID` in
  *Breeder Pairs*. A formula that counts rows gives every animal below a
  deleted row another animal's id. To freeze a column once: select its cells
  from row 2 to the last filled row, copy, then *Edit > Paste special > Values
  only* onto the same cells. From then on the id of a new row is typed, the
  next number. The other formulas may stay.
- **No id twice** (`SUBJ-ID-12` and `subj-id-12` are one id), and no breeder
  in two pairs.
- **The header rows are as they are now**, every column in its place and no new
  one (`COLUMNS` in `tools/master_log/log.py` is the list). A renamed or moved
  column stops the run; it is never guessed by its position.

What single cells hold matters too, but does not stop the run: the record is
**held** (§4), with everything that needs it, and the rest goes on. Once the
cell is corrected, the next run takes it.

- **A date cell holds a date**: a real date shown as `2025-Aug-11`, `8/11/2025`,
  `08/11/2025`, `8/11/25` or `August 11, 2025`, where what is shown and what the
  cell holds are the same day; or text in one of these forms with a four-digit
  year. Anything else (`Aug 11`, `#N/A`, a time of day) is not read.
- **A count is a plain whole number**, and no imported cell shows an error.

An unreadable cell is never taken for a removed or a different value, so it does
not count as a change of identity (§5).

**A lookup error in *Date of Birth*.** The Sheet looks that date up from the
litter. An animal whose litter id is mistyped therefore shows `#N/A` there, and
in *Parent Breeder Pair* and *Breeder Litter #*. The report has a line for each
of the three, such as `animal "SUBJ-ID-12", Date of Birth: it is an error (#N/A),
not a date (Master Animal Log!E13)`, under *Held*. Correct the *Unique Litter ID*
of that row, not the date. If the animal is in the database already, nothing of
it is changed meanwhile; the mistyped litter id itself does read as another
litter, so that animal counts as one change of identity (§5). A litter with an unreadable date is held the same way,
and its animals that are not in the database yet wait for it.

## 3. Setting it up

### 3.1 The service account (the owner, once)

The tool reads the Sheet as a *service account*: an identity of its own at
Google, with a key file in place of a password. It is given this one Sheet, as
Viewer, and asks Google for a token that can only read spreadsheets.

1. On <https://console.cloud.google.com/>, create a project (for example
   `caraslab-master-log`) or choose one of the lab's.
2. *APIs & Services > Library*: find **Google Sheets API** and enable it.
3. *IAM & Admin > Service Accounts > Create service account*. A name such as
   `master-log-reader`. Give it no role in the project; it needs none.
4. Open it, *Keys > Add key > Create new key > JSON*. The browser downloads the
   key file, once. If the organization forbids keys, its administrator has to
   allow one.
5. In the Sheet, *Share*: add the account's address (it ends in
   `.iam.gserviceaccount.com`) as **Viewer**, without a notification. Google
   counts it as somebody outside the university, so sharing may need IT.
6. Copy the Sheet's id: the part of its address between `/d/` and `/edit`.

**The key file is a password.** Move it to the server, keep no other copy, and
never put it in a repository, a message or a synced folder. Only the account
that runs the task and the administrators may read it (the commands are in
§3.4). If it may have been seen, delete the key at step 4's page and make
another; the Sheet's sharing stays as it is.

### 3.2 The database login (the administrator, once)

The tool may change only what it wrote itself, and it knows that by the login
the database stamps on each value. So it has a login of its own, in the group
role `lab_log_sync` that `grants.sql` creates, and a person row mapped to it.
As `lab_admin`:

```sql
CREATE ROLE lab_master_log LOGIN PASSWORD 'CHANGE_ME_MLOG' IN ROLE lab_log_sync;
INSERT INTO lab.person (full_name, role, db_login)
VALUES ('Master log sync', 'scheduled task', 'lab_master_log');
```

`lab_log_sync` is in `lab_rw` and adds no privilege: `lab_rw` may insert
everything the tool adds and edit everything it edits. The login cannot edit a
person or a probe, set `db_login`, rename an animal or delete anything. `sync`
refuses every other login, a member's and the owner's too. Never put a person's
login in the role: whose a value is, is told by the login the database stamped
on it, never by the person a row names as its creator. Keep `lab_master_log`
mapped to its own person, so that the rows it adds name it.

People: the tool adds the names of the *Personnel* tab to `lab.person`. When
you onboard a member after that, set `email` and `db_login` on the row that is
there instead of adding a second one. With two people of one name, a litter
claimed by that name waits.

### 3.3 The first run

Do it on a copy of the database first (a backup restored into a new database,
`tools/restore_lab.py`): what a sync writes stays.

**Begin the transition**, as `lab_admin`, in that database and later in `lab`,
before anyone enters an animal there:

```sql
UPDATE lab.colony_entry SET entered_in = 'master_log';
```

From then on members enter colony facts in the Sheet only (§1), and `sync`
writes. Run the statement by itself, not inside a longer transaction: it waits
for the colony writes in progress, a running sync included, and the next ones
wait for it.

```sh
python tools/sync_master_log.py check --credentials KEY.json --spreadsheet-id ID \
    --snapshot-dir SNAPSHOTS --report-dir REPORTS
```

The very first read of the Sheet tries the access too: §3.6 says what each
failure means.

`check` writes nothing to the database, and any login that can read will do. It
works before the switch is set too, and its report says which state it found.
Read its report (§4), correct the cells it names, then run `sync` with the same
options as `lab_master_log`. `check` finds by reading what the database would
refuse of three kinds: a protocol that is not registered, an experiment title it
does not take (one that ends in a space), and a marking, lab member, slide box
or housing cell of blanks only. Any other refusal is known only when a `sync`
sends the record (§4).

### 3.4 The schedule

Once a day, early in the morning. `--spreadsheet-id` may be left out when
`CARASLABDB_MASTER_LOG_ID` is set, and `--credentials` when
`GOOGLE_APPLICATION_CREDENTIALS` is; use the first for the id, so that it is
not on a command line. Needs `pip install "psycopg[binary]" cryptography`, and
HTTPS from the server to `oauth2.googleapis.com` and `sheets.googleapis.com`
(a proxy named in `HTTPS_PROXY` is used).

**Windows** *(not verified in this repository's testing)*. The folders and the
key, elevated:

```powershell
New-Item -ItemType Directory -Force C:\ProgramData\CarasLabDB\master-log\snapshots, C:\ProgramData\CarasLabDB\master-log\reports
Move-Item .\key.json C:\ProgramData\CarasLabDB\master-log\key.json
icacls C:\ProgramData\CarasLabDB\master-log /inheritance:r /grant:r "LAB\svc-caraslabdb:(OI)(CI)M" "BUILTIN\Administrators:(OI)(CI)F"
icacls C:\ProgramData\CarasLabDB\master-log\key.json /inheritance:r /grant:r "LAB\svc-caraslabdb:R" "BUILTIN\Administrators:F"
```

A launcher, `C:\src\CarasLabDB\deploy\run-master-log.cmd`, registered with the
function of [deployment-windows.md](deployment-windows.md) §4; the login's
password is a line of `pgpass.conf` (§3.2 there):

```bat
@echo off
set PGHOST=localhost
set PGDATABASE=lab
set PGUSER=lab_master_log
set CARASLABDB_MASTER_LOG_ID=THE_ID
"C:\Program Files\Python312\python.exe" C:\src\CarasLabDB\tools\sync_master_log.py sync ^
    --credentials C:\ProgramData\CarasLabDB\master-log\key.json ^
    --snapshot-dir C:\ProgramData\CarasLabDB\master-log\snapshots ^
    --report-dir C:\ProgramData\CarasLabDB\master-log\reports ^
    --status-dir C:\ProgramData\CarasLabDB\status ^
    --log-file C:\ProgramData\CarasLabDB\master-log.log >> C:\ProgramData\CarasLabDB\master-log.out 2>&1
exit /b %ERRORLEVEL%
```

**Linux** *(not verified in this repository's testing)*. The key and the two
folders `chmod 700` / `600`, owned by the account that runs the job; the
password in its `~/.pgpass`:

```cron
CARASLABDB_MASTER_LOG_ID=THE_ID
45 6 * * * PGHOST=dbhost PGDATABASE=lab PGUSER=lab_master_log python3 /srv/CarasLabDB/tools/sync_master_log.py sync --credentials /var/lib/caraslabdb/master-log/key.json --snapshot-dir /var/lib/caraslabdb/master-log/snapshots --report-dir /var/lib/caraslabdb/master-log/reports --status-dir /var/lib/caraslabdb/status --log-file /var/log/caraslabdb/master-log.log
```

**Being told.** The task writes `master_log_sync.json` in the status folder
(stale after 26 hours). It is not among the tasks expected by default, since it
ends with the transition. While it lasts, add it to the `--expect` list of the
status check and of the dashboard server. `--expect` replaces the default list,
so name every task you run:

```sh
python tools/task_status.py check --status-dir DIR --expect backup backup_check \
    verify_artifacts base_backup wal_check forms_csv_rebuild schema_drift \
    nas_search nas_search_check integrity_check master_log_sync
```

`sync --dry-run` and `sync --from-snapshot` are runs by hand and write no
status file.

### 3.5 What it leaves on the server

| Folder | What | Holds |
|---|---|---|
| `--snapshot-dir` | what Google answered, byte for byte, with the time it was read (about 3.5 MB a file for the lab's log); one file for each answer that differs from the one before | **people's names and every note of the log** |
| `--report-dir` | a CSV and a text file per run | names and notes, where something is said about them |
| `--log-file` | one line per run: the counts and the snapshot's SHA-256; why a run stopped (which names ids and cells) | ids |

Keep these on the server only. A saved snapshot runs the tool again:
`--from-snapshot FILE` with any of the three commands.

**One copy of an answer.** The answer is saved before it is judged. When it is
byte for byte the newest snapshot's, no second copy is saved: the run is made
from that file, is judged as read now, and its report and log line say which
read it equals. The Sheet computes its *Current Age* columns from today's date,
so its answer changes from one day to the next: expect about one file for each
day, and one for more than one run of a day only when the Sheet was edited in
between.

**Old snapshots are removed.** After a read of the live Sheet, `check`, `sync`
and `verify` remove the snapshots whose answer was not read for
`--keep-snapshots` days (default 90; 0 keeps everything). Ninety days is long
enough to trace a difference someone notices weeks later, and about 300 MB at
one file a day; the record of each value (tab, row, column and the text) stays
in the database whatever is removed. Never removed: the newest snapshot, the
one the run used, and any that a report of `--report-dir` written within those
days names. The age is the file's modification time, which a read of the same
answer renews. A file that cannot be removed, or a report that cannot be read
(then nothing is removed), is said on the screen and in the log file (`NOTE old
snapshots: ...`) and changes no exit status. A copy of the folder that lost the
modification times counts from the copy.

The reports and the log are not removed by the tool. After the cut-over keep the
last snapshot and its reports and remove the others, by hand: once the task is
gone nothing prunes them.

### 3.6 First connection

With the account made (§3.1) and the Sheet shared with it, run `check` by hand
in a terminal, as in §3.3. It writes nothing to the database. When it cannot
read the Sheet it says one sentence, what is wrong and what to do, and exits 2.
The sentence is chosen by what Google answers (the status, the error and its
reason, and the time of the answer against this computer's clock) or by the kind
of network error; what fits none is given as answered, with no cause guessed.

| The message begins or contains | What to do |
|---|---|
| `the key file cannot be read`, `is not JSON` | give `--credentials` the downloaded JSON file, readable by the account that runs the tool |
| `is not a service account's key`, `is not a whole service account's key`, `private key in the key file ...` | make a new key (§3.1 step 4); an OAuth client's or a person's credentials do not work |
| `Google does not know the service account of the key file` | the account was deleted: make the account and a key again, and share the Sheet with its new address |
| `Google refuses the key file's signature` | that key was deleted or the file altered: make a new key |
| `the clock of this computer is off` | synchronize the computer's time |
| `the Google Sheets API is not enabled` | enable it in the account's project (§3.1 step 2) and wait a few minutes |
| `the Sheet is not shared with the service account` | *Share* the Sheet with the address as Viewer (§3.1 step 5). On a terminal the message ends with the address; otherwise it is `client_email` in the key file |
| `there is no spreadsheet of that id` | copy the id again (§3.1 step 6) |
| `the spreadsheet has no tab` | the id is of another Sheet, or a tab was renamed or removed |
| `cannot be resolved`, `cannot be reached`, `did not answer`, `is not trusted`, `the TLS connection`, `the proxy did not let` | the network: the server needs HTTPS to `oauth2.googleapis.com` and `sheets.googleapis.com`; a proxy is named in `HTTPS_PROXY` |
| `does not answer as Google does`, `redirect`, `without the member access_token` | something between this computer and Google answered, such as a filter or a sign-in page |
| `limit of requests`, `Google's service failed` | run again later (a `Retry-After` of Google's is waited for, up to two minutes) |
| `does not have the shape` | Google's answer lacks what the tool reads; the member is named. Keep the snapshot and report it |

The address of the account is printed only to a terminal: the log file, the
status file and output that a task sends to a file never hold it.

**How far this is tested.** The refusals of the token endpoint for an unknown
account and of the Sheets API for a missing or made-up token were seen from the
real service. The others (a shared, unshared or missing spreadsheet, a disabled
API, a deleted key, a wrong clock, a rate limit) only a real account gets; the
tool and its tests take them as Google's published error format gives them.
**A successful token and a successful read have never been made**: the first
`check` with a real key is that test.

## 4. Reading a report

The text report starts with a table: what was said about each kind of record.
Then come the lists, those that need a person first. The CSV has the same, one
line each, with the cell in the Sheet.

| Heading | Means | What to do |
|---|---|---|
| `refused` | the database does not take it; its own message is given, with its code when the record was sent | correct the cell in the Sheet |
| `refused`, with `CLB13` | the record is of a project somebody locked (`database-design.md` §3.2) | nothing, or remove the lock: a later run sends it again |
| `held` | the tool cannot take it as it is: a cell no rule reads, the log contradicts itself, an identity changed (§5) | correct the Sheet, or decide |
| `waits` | it needs a record that is refused or held | nothing: it comes in by itself |
| `reported` | the two differ and the tool may not decide (§5) | make them agree |
| `changed` | the Sheet's new value was applied; the old one is kept | nothing |
| `added` | it is in the database now | nothing |
| `note` | worth knowing, such as an experiment the *Experiments* tab does not list | nothing |

Refusals you will meet: `project_name_ck` (a title that starts or ends with a
space), `person_name_ck` (the same of a name in the *Personnel* tab; a litter
that person claimed, and its animals, wait until the name is corrected in both
places), `variable_value_text_ck` (a cell of blanks only), `protocol ... is not
registered` (the *Protocols* tab does not have it, spelled exactly so). These
four are *found by a read*, as the line says, and are not sent: the tool looks
the protocol up, and has the database evaluate its own rule for the text. They
carry no code.

Every other refusal is found by sending the record, which is done again at every
run until the cell is corrected. Among them: a sex other than `M`, `F` or `U`; an
id the database does not take (`uq_subject_id_key`: it has the animal under
another spelling, such as `SUBJ-ID-0597` for `SUBJ-ID-597`); a title or name a spreadsheet would run as a
formula (`=...`); a date before 1990; a pair retired before it arrived or a
protocol that expires before its approval; a litter number that is 0 or that the
pair has twice; a variable whose definition somebody changed or retired.

**Exit codes**: 0, nothing needs a person. 1, something above does, or the run
stopped (§2, or `lab.colony_entry` says `database`). 2, it could not run: options, the key, Google, or the database.
Exit 1 repeats every day until the last item is settled; so does the dashboard's
*failed*.

A run writes each record on its own. If the connection is lost half way, what
was written stays, whole, and the next run goes on. A run over a Sheet that did
not change writes no row and uses up no number of an id sequence. (One exception:
a value sent for a variable that somebody restricted to other things than animals
or projects. The gap means nothing.)

## 5. What a sync does with a difference

| In the Sheet | In the database | What happens |
|---|---|---|
| a new row, or a cell filled in | nothing | added |
| changed | the sync's own value | applied. A row edited in place keeps its old version in `lab.row_history`; a death gets a new version (`lab.fn_supersede_event`); a protocol a new assignment, its date not recorded; marking, lab member, slide box and housing a new row of the value log |
| anything | written, changed, cleared or withdrawn by another login | **reported**: "changed in the database by *login* at *time*: Sheet says *X*, database says *Y*" |
| a value removed (a death date, a marking, the experiment) | the value | **reported**, never applied |
| a row that is gone | the animal, litter, pair, protocol or project | **reported**, never removed |
| no such row | an animal or litter somebody added | **reported** |
| an animal's sex, litter or date of birth; a litter's pair, number or date of birth; a pair's dam or sire | the sync's own, another value | **held**: nothing at all is written for that record until the two agree. More than 3 in one run (`--max-identity-changes`): the run stops and writes nothing, because rows have probably shifted |
| a person's position, an electrode's channel count | another value | **reported**: those tables are the administrator's |
| as before | renamed there | **held**, never added a second time. Give it the new name in the Sheet too |
| (an older snapshot run again) | written after the snapshot was read | **reported**: an old snapshot never undoes a newer value |

**Settling one.** If the database is right, change the Sheet. If the Sheet is
right, the owner changes the database, in the app or in `psql` as `lab_admin`: a
member is refused (§1). The value is then the owner's, so later changes of that
cell in the Sheet are reported too and not applied. Equal values are left alone
whoever wrote them.

**A litter's date of birth corrected in the Sheet** changes every pup's, since
theirs is looked up. With more than three records in all that stops the run. Look
at the list (`check --max-identity-changes 999` prints all of it), correct the
litter, the animals and their births in the database (as the owner), or accept
the holds for once with a higher number.

## 6. What always needs a person

- Everything under `refused`, `held` and `reported`.
- A death entered by mistake: clear it in the Sheet **and** have the owner
  retract the endpoint in the database.
- An animal entered by mistake: the database keeps it. Say so in its notes; an
  id that was mistyped is renamed (`lab.fn_rename_subject`, the administrator).
- An experiment that was renamed in the Sheet: the new title is a new project and
  its animals move to it. The old project is reported until it is set inactive.
- The approved numbers of animals per protocol. The log has none.
- The deaths of breeders. The log mentions them in notes only, so all breeders
  count as alive in the database.

## 7. How each column is taken

Text is the text the Sheet shows, whole: trailing spaces, line breaks and
accents included. Ids are as written (`SUBJ-ID-597`, never padded). A number in
a text column is taken only when the cell shows exactly what it holds, so a
marking `5-6` that the Sheet turned into a date is held.

| Tab, column | Goes to |
|---|---|
| Master Animal Log: SUBJ-ID, Sex, Date of Birth, Notes | `lab.subject` (species gerbil, source `bred_in_house`) |
| Unique Litter ID, Date of Birth | a `birth` event with the litter, and the dam and sire of its pair |
| Parent Breeder Pair, Breeder Litter # | compared with the *Breeding Log*; an animal that disagrees is held |
| Date of Death, Manner of Death | an `endpoint` event; the manner is its `method`, empty when the log has none |
| Experiment | the animal's project. Blank: the project "Unassigned" |
| Protocol Number | `lab.fn_assign_protocol`, `assigned_on` empty |
| Marking, Lab Member, Slide Box, Housed with... | subject variables `marking`, `lab member`, `slide box`, `housed with which non-littermates` |
| Breeding Log | `lab.litter`; *Date of Wean* is `scheduled_wean_on`; *Dam ID* and *Sire ID* are compared with the pair |
| Breeder Pairs | `lab.breeder_pair`; each dam and sire is a subject in the project "Breeding colony", without a date of birth |
| Protocols, Personnel, Electrodes | `lab.protocol`, `lab.person`, `lab.probe` (the electrode's text is its `description`) |
| Experiments | `lab.project`; *Data Log #* is the project variable `data log number` |
| Viruses, Rigs | `lab.virus`, `lab.rig`: one column of names each (headers *Virus* and *Experimental Rig*), as written. An empty cell is no row. A name is added once and never renamed or retired; the same name in two rows is noted; one the database does not take (white space at either end, a control character) is refused; one that differs only in the case of `A`-`Z` from a name there, or from another in the tab, is held. A name the sync added that left the tab is reported as no longer in the log. Nothing else refers to these lists, and the dashboards and clients do not show them yet |
| Data Log # and Current Age per animal or litter; the tabs ALIVE, UNASSIGNED, Current Animal Counts | not imported: the Sheet computes them |
| The lists of markings, sexes, manners of death and slide boxes | not imported |

A date without a time of day is filed as the database's own function for pups
(`lab.fn_add_litter_pups`) files a birth: 12:00 in America/New_York with
`attributes.occurred_precision` = `day`. Each such event, and each protocol
assignment, carries in `attributes.import` the tab, row, column and text it came
from and the SHA-256 of the snapshot.

## 8. The cut-over

1. Settle every `refused`, `held` and `reported` item, until a `sync` exits 0.
2. Tell everyone the day. From that hour nobody edits the Sheet: set everyone
   but the owner to Viewer.
3. Run `sync` once more, with `--report-dir`.
4. Run the reconciliation over the snapshot that sync saved:

   ```sh
   python tools/sync_master_log.py verify --from-snapshot SNAPSHOT.json \
       --sync-report REPORTS/..._master_log_sync.csv --report-dir REPORTS
   ```

   It reads every mapped value back from the database as text and compares it
   with its cell, in both directions. Exit 0: every cell is there as written, or
   absent for the reason that sync stated, and the database holds nothing in
   those columns that the Sheet does not account for. Otherwise the report lists
   each one. A person reads the list and signs it off; an animal that only the
   database has cannot be removed, so it may have to stand there with its
   explanation.
5. `python tools/check_integrity.py`: no error that was not there before.
6. **The Sheet stays view-only**, for good. Put a line at its top that says so
   and names the database.
7. Remove the scheduled task and `master_log_sync` from the `--expect` lists,
   delete `master_log_sync.json`, disable the login (`ALTER ROLE lab_master_log
   NOLOGIN;`, never `DROP ROLE`: its name is in the log), delete the service
   account's key at Google and on the server.
8. **Colony entry in the database begins.** As `lab_admin`:

   ```sql
   UPDATE lab.colony_entry SET entered_in = 'database';
   ```

   From that moment members enter new litters, animals, deaths and protocol
   changes on the forms page's *Colony* tab or in the app (a page that is open
   already: *Reload* on that tab), and a sync writes nothing any more, also one
   that was left scheduled. New ids count on from the highest one with four
   digits.

## 9. Open decisions of the owner's

The tool does the first of each. Changing one later means changing values that
are in the database by then, so decide before the first real sync where you can.

1. **Date of Wean** is stored as the *planned* date. Is it ever the day it
   happened?
2. **Lab Member** is text on the animal. Should that person also become a member
   of the animal's project?
3. **Slide Box** is text. Should "tissue collected: yes or no" be derived from it?
4. **Marking** and **Housed with which non-littermates?** are text on the animal;
   animals named in the second are not linked.
5. **Protocol changes**: the log has only the latest protocol and no dates. Leave
   the dates empty, or supply them?
6. **Breeders** are subjects without a date of birth, in a project of their own,
   and alive. Should somebody enter their deaths from the notes?
7. **People** are all marked active. Who has left?
8. **Pup counts** are taken as written where they disagree with the number of
   animals. Check them first?
9. **Electrodes**: the whole text is the description. Should maker and model be
   filled in?
10. **Viruses and rigs** are kept as two lists of names that nothing refers to.
    Should a session, a surgery or an animal name one?
11. **An animal without an experiment** is in the project "Unassigned".

## 10. Tests

`tests/check_master_log_sync.py` runs the tool as a user would against a
synthetic log, a stand-in for Google on the same computer and a database of its
own (`CLAUDE.md`, *Running things*). The stand-in answers as §3.6 says the
service was seen or documented to, and the test keeps a table of the members of
the answer the tool relies on, as the API publishes them. Nothing in it contacts
Google. **Not tested**: a real service account (§3.6).

# Forms: entering session data in the browser

A form is a page for entering what happened in one session of one subject
(a daily check, a post-operative check, a recording checklist). Lab
members fill forms in in a browser. They build the forms themselves from
**templates** that any subject in any project can use. Every entry goes to
the database. For each subject in each project, a CSV file of all its
entries is kept up to date automatically.

- Server and page: `web/forms/` (`server.py`, `forms.html`, `forms.js`,
  `forms.css`, `forms-sw.js`, `csv_export.py`); the status file of
  `--rebuild-csv --status-dir` is written by `tools/task_status.py`
- Data model: [database-design.md](database-design.md) §3.9
- Deployment: [deployment-windows.md](deployment-windows.md) §3.6

## 1. Concepts

| Concept | What it is | Where it lives |
|---|---|---|
| **Template** | A named, reusable form: its fields, and what is shown at the top. Any subject in any project can use it. Editing it publishes a new **version**. Old versions never change. | `lab.form`, `lab.form_version` |
| **Subject form** | A template put to use for one subject in one project. By default the project is the subject's own, but a subject used in another project gets its forms there. It is pinned to the template version that new entries use. | `lab.subject_form` |
| **Entry** | One session's data on a subject form. It holds when the session happened, a free-text session label, the field values and a note. | an `observation` event (`lab.observation_event`), with its values as variables on the event |
| **Note** | One free-text note per entry. It can be changed after the entry is made, and every earlier text is kept. | the reserved variable `entry note` on the entry's event |
| **Tags** | Labels on an entry (`perceptual_learning`, `hardware_issue`). A template can put tags on every entry made on it; the person filling in chooses others from the lab's existing tags (§2.2). | ordinary tags on the entry's event ([tagging.md](tagging.md)) |
| **CSV file** | One file per subject per project. It has one row per entry, from all of that subject's forms in that project. | `<CSV root>/<project>/<subject>.csv` |

A session here is a label and a date and time. It does not need to be a
`lab.session` row, because those stand for a recording folder on the NAS.

An entry is an ordinary event:

- a correction supersedes it and keeps the old version;
- a withdrawal (`lab.fn_retract`) takes it out of use and keeps the reason;
- the dashboard, the MCP server and MATLAB see it like any other event.

Its values are ordinary variables ([variables.md](variables.md)), so each
field has one type and one set of units, and its history is kept.

## 2. Filling in a form

Open the page (`https://<server>/forms/` in the lab) and sign in with your
own database login, the one you use from MATLAB. Everything you enter is
recorded under that login.

1. **Subject.** Type part of its id in the subject box (Ctrl+K), then choose
   it with the arrow keys and Enter. The subject's forms appear, grouped by
   project, under its **baseline weight**, which can be changed there
   (§2.3), and its latest weight. The card turns orange when that weight is
   below 85% of the baseline and red at 80% or lower (§2.3). Each form, the
   subject's own project and the form being filled in carry the project's
   badge, the picture the database drew for the project when it was created
   (`lab.project_badge`); the page shows the stored picture and draws none.
   The page opens the form you used last, or the only one.
2. **No form yet?** Pick a template under *Add a form from a template*. Pick
   the project (the subject's own is preselected) and the **version** of the
   template, then press *Add*. The version chosen for you is the one most of the
   project's subject forms on that template use (of two used by as many, the
   newer), and the newest when the project has none yet: a subject added during an
   experiment is asked what the others are asked. A form the subject has already is
   not added twice: it stays on its version, is brought back into use if it was
   retired, and the page says which version that is.
3. **The top of the form** shows what the template's designer chose: the
   project, the subject's species, sex, age at the session, latest weight
   on record and % of its baseline (§2.3), chosen variables, the previous
   entry, and so on.
   A subject with an endpoint event is flagged in red whatever the template
   says.
4. **Session date and time** starts at *now*, in your time zone. The
   **session label** follows it (`2026-11-14 09:30`) until you type your own.
   A label already used on this form is pointed out. Left as it is, the
   time saved is the minute the form was opened at, also in the hour the
   clocks pass twice when they go back. A time you type in that hour is
   asked about under the box (*01:30 happens twice on 2026-11-01 … the
   first 01:30, UTC-04:00 (EDT) / the second 01:30, UTC-05:00 (EST)*), and
   the entry is saved once you have chosen: the page never picks one for
   you. A time you type in the hour the clocks leave out when they go
   forward is refused under the box (*02:30 does not happen on 2026-03-08:
   the clocks go forward and skip it. Change the time.*), and the entry is
   not saved until you change it: the page never moves it to a time that
   exists. A time before 1990 or from 2200 on (in UTC; a year mistyped, as a
   rule) is refused under the box too, in a correction as well.
5. Fill in the fields. Required fields are marked `*`. A field can show
   the previous entry's value under it. Mistakes are shown when you leave
   the field: a number must be written plainly, see §5. A **date and time**
   field follows the session time's two rules: a time that happens twice
   on its date is asked about under the field, the first or the second,
   and one that does not happen on its date is refused there. Fields sit
   side by side in columns, in the template's order, left to right and then
   down; Tab follows the same order (§3, *Layout*).
6. Choose **tags** if the session needs any (§2.2): click the box and pick
   from the list, or type part of a tag and press Enter. Only existing
   tags can be chosen. The form's own tags are already there.
7. Write a **note** if you want one. It can be changed later.
8. **Save** (Ctrl+S). The entry goes to the database. If the server cannot
   be reached, the page keeps it (§7) and says so. The Save button stays
   at the bottom of the window while the form is longer than the window.
   From the press until the answer, the form cannot be changed; pressing
   twice makes one entry. Saving a form with nothing in it (no value, no
   note, no tag) is asked about first. You need not wait: go on to the next
   animal, and what became of the entry is said with its subject's name. An
   entry the database refuses stays in the form, if it is still open, and on
   the *Unsent* tab, with the reason.

**Leaving a form.** While a form holds something you typed or chose that is
not saved, whatever would take it off the screen asks first: another subject
or the same one again, another subject form, *Retire*, *Use vN* or *Version…* of
its form, *Correct* on an entry, *Clear*, *Cancel correction*, *Withdraw* of the
entry being corrected, signing out, and signing in as another login after
the sign-in ended. **Stay on the form** (Esc, or Enter) keeps all of it;
**Discard it** goes on. An untouched form, a saved one, and one whose entry is
on the *Unsent* tab are left without a question. Changing the tab asks
nothing, since the form stays as it is; closing or reloading the page is
asked about by the browser. A template being built is asked about in the
same way (§3).

**After you sign out, or once your sign-in has ended,** nothing you read is
left on the page: no tab is shown, and what they and an open dialog held is
taken out of it. After a sign-in that ended, the same login finds it again,
with what was typed and not saved, in a dialog too; another login starts from
an empty page.

Under the form, **Entries on this form** lists the entries, newest first:
the newest 500 at most. When there are more, the heading says *the newest
500; there are more*, and a line under it says that the older ones, which
are in the database and in the CSV, cannot be changed from this list.
Each row shows the session time and label, the value of every field, the tags,
the note and who entered it. The columns are the fields of all the versions the
listed entries were made on, in the CSV's order (§6), with their units; two
fields with the same label also show their variable's name. A value is shown as
stored, a choice's with the label it had in the entry's own version. Three things
that look alike are told apart:

| In the list | Means |
|---|---|
| *not on v1* | the entry was made on version 1, which did not have the field: nobody was asked |
| an empty cell | the version had the field, and it was left blank |
| a value marked *added later* | the version did not have the field, and a correction filled it in afterwards (below) |

A list of many fields scrolls sideways in its own frame; the session time and the
actions stay in view.
Each row has these actions:

- **Correct** loads the entry back into the form. Saving it records a
  correction: the old version stays in the database, and the new one
  replaces it in the list and the CSV. A correction keeps the form version
  the entry was made on, and shows that version's fields. Under them, **Fields added
  since version N** has the fields that later versions of the template added:
  fill one in when you know the value for that session. It is held to its rules in
  the newest version that has it, none is required, and it is stored on the entry,
  which stays on its version; the list and the plot mark it as added later, and the
  CSV has it in the field's column. Clearing it in a later correction takes it off
  again. A weight filled in so is not a body weight for the card (§2.3), which goes
  by the entry's version. A value it leaves unchanged is kept even when its
  variable has been retired since; a changed one of a retired variable is
  refused. The session time and a date-and-time field that you leave as
  shown are sent back exactly as stored (seconds, offset and all); only one
  you change is taken from the box, to the minute, in your time zone.
  A correction holds the whole note and tag list, so when someone has
  changed either since you were shown the entry, nothing is written and the
  page shows both, as they are now and as in your correction. **Save,
  keeping the note as now** (or *the tags*) saves your values and leaves
  theirs, **Save with my note** saves yours, and **Decide later** leaves the
  correction on the Unsent tab, marked refused, with *See what changed and
  decide…*. While a correction is being saved, a change of the same entry's
  note or tags waits for it, and is then refused: the entry has been
  corrected, so the change belongs on the correction. An entry that someone
  has withdrawn since you were shown it takes no correction, or it would be
  back: nothing is written, and the correction stays on the *Unsent* tab,
  marked refused, with that reason and what was typed. If the session should
  stand after all, enter it as a new entry.
- **Note** (or Ctrl+E on a row that has focus) changes the note without a
  correction. **history** lists every earlier note, who wrote it and when.
  A change replaces the note you were shown, and only that one: when
  someone has changed the note since (you wrote yours while the server
  could not be reached, and it is sent hours later), nothing is written and
  the page shows both notes, *The note now* and *Yours*. **Replace it with
  mine** writes yours over the one shown, **Keep the note as it is now**
  discards yours, and **Decide later** leaves yours on the Unsent tab,
  marked refused and never sent by itself, with *See both notes and
  decide…*. A second change of a note whose first change still waits in
  this browser takes the first one's place.
- **Tags** changes the entry's tags without a correction (§2.2).
- **Withdraw** removes an entry made in error, for example entered twice or
  on the wrong animal. It asks for the reason. The entry leaves the list and
  the CSV, and stays in the database with the reason. To change a value,
  use Correct instead.

Keyboard: Ctrl+S save (or publish, in the builder), Ctrl+K subject search,
Ctrl+E change the note of the focused entry, Alt+P the plot, F1 help on the
wiki, Alt+1/2/3/4 the
four tabs, Ctrl+O import a downloaded file of unsent entries (§7.3), Esc
close, and Ctrl+? to list them all. While a dialog is open the shortcuts of the
page behind it do nothing, and the list opens over the dialog, which is there
again, with what you typed, once the list is closed.

Help: **Help** in the header (every view, the sign-in too) and in the title row
of every dialog, and links beside what people get stuck on, open a page of the
lab's wiki in a new tab; F1 opens the dialog's, else the view's. The links are
`server.py --help-url` plus `<Page>#<heading>`: by default the wiki on GitHub;
another `https://` address or a relative path for a copy; `--help-url ""` hides
every link and F1 does nothing (a lab without internet access). The page learns
it from `api/session` and keeps it for a page opened while the server is down,
where the links still are links but cannot be followed without that network.
A link carries its topic and nothing of the data. `forms.js`'s `HELP_TOPICS`
is held equal to `wiki/help-topics.json` by `tests/check_wiki.py`.

### 2.1 Plotting a field over sessions

Between the form and its entries, **Plot over sessions** (Alt+P) draws one
field of the form over the subject's sessions. It shows what the database
holds, so it is redrawn after every save, correction and withdrawal, and it
needs the server.

- **Field** lists every field the template has had, in any version. A
  number field is drawn as a line. A choice or a yes/no is drawn as dots on
  a scale of its options, those of the newest version first, then those only
  earlier versions had. A value that has had more than one label has them all on
  its line, each with its versions, and the note under the plot says so; pointing
  at a dot gives the label the entry's own version had. A field that was a choice
  in one version and is a text now is still drawn: what was typed as text gets a
  line of its own, or, when there are more than six such texts, one line *other
  text*. Other text, dates and times are listed but cannot be chosen. Two fields
  with the same label (a field stored under another variable since) also show the
  variable's name. The page remembers the field per template.
- **The horizontal axis is the session number**: the place of an entry
  among the subject's entries on this form, by session time (and not in the
  order they were typed in). Every entry counts as a session, whether or
  not it has a value for the field. A corrected entry is drawn with its
  current value; a withdrawn entry is not counted.
- A session without a value is a **gap**: the line is not drawn across it.
  Pointing at it says when the entry's version did not have the field; pointing at
  a value says when it was filled in later.
- **Compare with** (number fields only):
  - *All subjects* draws every other subject that has the template, thin
    and grey, behind this one. Each is on its own session numbers, so
    session 5 is every subject's fifth entry.
  - *Mean of subjects* draws the mean at each session number, over the
    subjects that have a value there, this subject included. The row **n**
    under the axis says how many that is: it falls as subjects run out of
    sessions, and the mean of one subject is that subject's value.
  - Both compare within the form's project. *Other projects too*, shown
    when the template is used in more than one project, takes the subjects
    of every project. A subject that has the template in two projects is
    then two series, and the legend counts both ("3 subject forms of 2
    subjects").
- **Reading values.** Move the pointer over the plot: a line marks the
  nearest session, and a box gives this subject's value with the session's
  time and label, the mean with its n, and the other subject nearest the
  pointer, whose line is highlighted. With the plot focused, ← → Home End
  do the same from the keyboard. **Values**, under the plot, lists every
  number drawn as a table.
- Values are shown exactly as stored (`1350.50`). The mean is computed by
  the server in exact decimal arithmetic and rounded, half away from zero,
  to two more decimals than the values have; it is written with all of
  them (`1337.7500`).
- Clicking the card's title folds the plot away; the page remembers that
  too, and reads nothing for a folded plot.

One plot reads at most 20 000 entries. A template with more in the chosen
scope is refused with a message, never drawn in part, because a mean over
part of the subjects would be a wrong number.

### 2.2 Tags

An entry can carry tags, the lab's ordinary tags
([tagging.md](tagging.md)), so that sessions can be found and filtered by
them from MATLAB, the dashboards and SQL, and in the CSV.

- **The form's own tags** are chosen when the template is designed (§3) and
  are put on every entry made on it, for example `perceptual_learning` on a
  perceptual-learning form. In the form they are shown outlined and cannot
  be taken off.
- **Tags chosen for the entry** mark what was particular to that session:
  `hardware_issue`, `excellent_performance`. Click the *Tags* box to list
  the tags, type to narrow the list, and choose with ↑ ↓ Enter or a click.
  A chosen tag is taken off again with its ×.
- **Only existing tags can be chosen while filling in.** Text that matches
  no tag adds nothing, and the page says so. A new tag is made where forms
  are designed: under *Templates → Tags*, or as a tag of a template (§3).
  The database holds to the same rule, so no client can make a tag by
  sending an entry.
- **Tags follow the lab's tag rules.** A tag is lower case and has no
  spaces: `baseline_training`, not `baseline training`. It may be in a
  namespace, written before a colon: `topic:tonotopy`. A namespace sets
  what its tags may do: some allow one tag per entry (`qc:pass` or
  `qc:fail`, where choosing one replaces the other), some cannot be taken
  off once set, some take their registered values only, and only
  namespaces whose tags apply to events are offered. Where a tag is typed
  (the tag list, a template), text that does not fit is refused with the
  reason and never rewritten; when spaces are the only fault, the page
  offers the spelling with `_` for you to choose.
- **Afterwards.** *Tags* on an entry's row changes its tags without a
  correction; every add and remove is kept in the tag log with who made it.
  The change replaces the tags you were shown, and only those: when someone
  has changed them since, nothing is written, and the dialog shows *The tags
  now* above your choice. **Replace them with mine** saves your choice (change
  it first if you like), **Keep the tags as they are now** (or Esc) saves
  nothing.
  *Correct* loads the entry's tags back into the form: the correction gets
  the tags it is saved with, and the form's own. A tag that has been
  retired since stays on the entries that have it, is not put on new ones,
  and is not carried into a correction.
- **In the list and the CSV.** *Entries on this form* shows each entry's
  tags, and the CSV has them in its `Tags` column (§6).

Tags travel with the entry, so an entry saved while the server cannot be
reached keeps the tags chosen for it (§7). If the page could not list the
tags at all, the entry is sent without a choice and gets the form's own.

### 2.3 Baseline weight

A subject's **baseline weight** is the weight its later weights are
compared with: the *% of baseline* at the top of a form, the flag in
the app's husbandry grid, and what a rig reads through the clients' subject
cache. It is the subject variable `baseline weight`
([variables.md](variables.md)), not a field of any form, so it is the same
for every form and project of the subject.

- The subject's card shows the current baseline, when it was set and by
  whom. **Change…** (**Set…** when there is none) opens a dialog with the
  current value, the latest recorded weight, and every value the baseline
  has had, newest first, each with who set it, when, and its note.
- Type the new baseline and, if you want, a note saying why (`re-established
  after water restriction ended`), and press **Set baseline** or Enter. The
  value follows the number rule of §5 (`68.40` is kept as `68.40`; `1e3`,
  `070`, `70,5` are refused with the reason) and must be more than 0. It is
  in the variable's units, shown beside the box: *(g)* (the first value ever
  set defines the variable in grams), or *(no units: taken as g)* for a
  variable defined without units.
- The new value applies from the moment it is saved. Nothing earlier
  changes: the old values stay in the log, entries already made are not
  touched, and the CSV files, which hold entries only, are not rewritten.
  The top of the form being filled in is updated at once, without losing
  what has been typed.
- The change is checked against the value the dialog showed. If someone set
  or cleared the baseline in the meantime (here, from MATLAB or in SQL),
  nothing is saved, and the dialog shows the value as it now is, to be set
  again if still needed. The same check makes pressing *Set baseline* a
  second time after a lost reply harmless.
- Setting a baseline needs the server; it does not go through the outbox
  (§7). A baseline cannot be cleared here (use `unsetVariable` in MATLAB,
  or `lab.fn_unset_variable`). A variable that is retired, holds text, or
  does not apply to subjects cannot be set here; the dialog says which.

**The weight against the baseline.** Under the baseline the card shows the
subject's latest weight, when and where it was recorded, and its % of the
current baseline. The card turns **orange** while that weight is **below
85%** of the baseline and **red** at **80% or lower**; a label beside the
percentage says the same in words.

- *Latest* is the newest by session time (then event id) of:
  - the weights on record: every husbandry weight (`weight_g`, from MATLAB's
    husbandry grid or a rig) and every value of the field a template marks
    as the **body weight** (§3) in an active entry (corrected and withdrawn
    entries do not count, nor does an entry with that field empty);
  - entries of the subject waiting in this browser's outbox (§7), shown as
    *not sent yet*;
  - the value being typed in the open form's body-weight field, shown as
    *being entered (not saved)*, as soon as it is a value the form would
    save and its session time is not before the latest on record. A
    correction's value replaces the entry it corrects. Clearing the box, or
    leaving the form, goes back to the latest on record.
- **An entry whose weight is not compared is said.** Only the field a version
  marks is a body weight. When the subject's newest entry is on a version without
  such a field, while an earlier version of that template had one, and it is later
  than the latest weight, the card says so under the weight, and so do the top of
  the form and the dashboard (*Needs attention*, the subject's page): a weight
  typed there does not colour anything, and the percentage shown is of an older
  one. An unmarked field is never taken for a body weight.
- The comparison uses the baseline as it is now, as the top of the form
  does: a weight recorded before the baseline was changed is compared with
  the new one.
- It is exact: the weight and the baseline are compared as the decimal text
  stored, never through floating point. 59.5 g against 70 g is exactly 85%
  and stays uncoloured; 56 g is exactly 80% and is red. The percentage is
  shown to one decimal, rounded half away from zero, with more decimals when
  one would put it on the wrong side of 80 or 85 (84.96%, never 85.0% beside
  *below 85%*).
- Weights and baselines are compared only in `g`; a weight or baseline in
  `kg` is not converted. A baseline without units is taken as grams, as the clients'
  husbandry grid and subject cache take it, and the page says so:
  the card with *(the baseline has no units: taken as g)* after the
  percentage, the top of the form with *(no units: taken as g)* after the
  baseline. A baseline in other units, a baseline whose variable holds text
  (the app's grid takes only a number), or none leaves the card uncoloured,
  and the line says why (*not compared: …*).
- The MATLAB app's daily husbandry grid (CarasLabDB-app) colours a typed
  weight by the same rule, with the same colours and percentage.
  It takes a baseline in `g` or without units, as the page does, never in
  kg.

### 2.4 The colony

The **Colony** tab (Alt+4; the address `#colony` opens it, which is where the
dashboard's Colony tab links to) lists and changes the breeding colony and
the IACUC protocols (`database-design.md` §3.11): the protocols with their
approved number per species, which protocol each subject is on, the breeder
pairs and their litters. It needs the server: nothing about the colony is
kept in the browser, and a change is written at once, as the member's own
login, or not at all (no outbox).

**During the transition from the master log** (`master-log-sync.md`; the database
says so, `lab.colony_entry`) the tab shows what was copied from the Sheet, with a
notice at its top: *Colony records are entered in the master log until cut-over*.
It offers *Approved numbers…* and none of the other buttons below, to anyone, and
`#colony/add-litter` opens the tab without the dialog. A page that was read
before the transition began still shows the buttons. What it sends is refused with
the database's reason, whatever else has changed since, and nothing is written;
the tab is then read again.

- **Protocols.** *Add protocol…* and *Edit…* write `lab.protocol` (code,
  title, description, approved and expiry dates). Once an animal is
  assigned, a protocol's code never changes, so the page never edits it.
  *Approved numbers…* sets how many animals of a species the protocol is
  approved for (`lab.protocol_species_limit`), as the approval letter says;
  a number is never removed (members may delete nothing), and a species no
  longer allowed is set to 0. The number and the note shown are the chosen
  species' own, blank when it has none. Choosing another species keeps what you
  typed for the first and says so (*Typed and not saved yet*). *Save* writes the
  species shown; while something typed for another is not saved, the dialog stays
  open and shows it next. Whether a protocol has expired is the
  database's answer (`lab.fn_protocol_expired`: in force through its expiry
  date, by the lab's calendar), and the counts per species are
  `lab.protocol_usage`'s. The page computes neither.
- **Animals on protocols.** Each subject's protocol now: its latest
  assignment that is not withdrawn (`lab.protocol_assignment_current`);
  *Full assignment log* shows the earlier and withdrawn ones too. *Assign a
  protocol…* and *Move…* write through `lab.fn_assign_protocol`. An
  empty date is stored as not recorded, never made up. The database refuses
  the protocol the subject is on now, and a date earlier than the current
  assignment's. *Withdraw…* (`lab.fn_withdraw_protocol_assignment`) is for
  an assignment entered in error and needs the reason. It stays in the log,
  marked, and the one before it is current again. Moving an animal is a new
  assignment, not a withdrawal.
- **Adding a litter.** *Add litter…*, on the Litters card or on a pair's row,
  opens one dialog for the litter and, if wanted, its pups. The dashboard's
  *Add litter →* links (Colony tab, a pair's dialog) open the same dialog:
  the address is `#colony/add-litter`, or `#colony/add-litter/<pair code>`
  for a pair. The dialog shows the pair's dam and sire and suggests the
  litter's number (one more than the pair's highest; none when a litter of
  the pair has no number recorded) and its id (one more than the highest
  of the ids written like that of the litter entered last). Both are suggestions, in fields to be changed where the
  breeding record says otherwise, with what they follow from beside them.
  *Pups to register now* takes how many, and each pup's sex and birth weight
  in its row. The subject ids are assigned, not typed: the database's next
  ones (`lab.fn_next_pup_ids`), `SUBJ-ID-` and at least four digits, counting
  on from the highest number in use, however it is written (`SUBJ-ID-597`
  counts; a gap is never filled; `SUBJ-ID-10000` follows `SUBJ-ID-9999`). They
  are listed before
  anything is written; when another subject took one meanwhile, nothing is
  written, the rows get the next free ids and the dialog asks to look at
  them. The litter and its pups are written together or not at all. *Add pups…* on a litter's row registers pups later, for instance at
  weaning.
- **What a registered pup is** (`lab.fn_add_litter_pups`,
  `database-design.md` §3.11): a subject and its birth event, born on the
  litter's date, of the pair's dam and sire. The species is the parents'
  unless one is chosen; the project has to be chosen. A litter with no date
  of birth is refused. The litter's own
  pup count is not changed.
- **Breeder pairs and litters.** *Add pair…*, *Add litter…* and *Edit…*
  write `lab.breeder_pair` and `lab.litter`; a pair is retired by giving it a
  retirement date. A litter's pups are the count the breeding record gives
  (never the animals filed under it). Its planned wean date is a plan, not
  a wean (that is a husbandry event). *Births filed* counts the active birth
  events naming the litter.
- **A change names the record as the page read it.** Every editable column
  travels as the text PostgreSQL prints for it, and a change sends back what
  the page showed. When the record is no longer so (someone changed it
  since), nothing is written: the dialog says so, and the page reads the
  colony again. Only the columns that differ are written, so a form saved
  unchanged writes nothing. `lab.row_history` keeps every earlier version,
  with the login that changed it.
- Text is taken as typed. A field left empty is not recorded (NULL). A date
  is `YYYY-MM-DD` and a count is plain digits; anything else is refused,
  never rewritten.

The MATLAB app (CarasLabDB-app) shows and changes the same records.

### 2.5 Locked projects

*Projects…* beside the subject box lists the projects and locks or unlocks one
(`lab.fn_lock_project`, `lab.fn_unlock_project`; the rule and what it holds are in
`database-design.md` §3.2). Any member may do either, with an optional note.

- A padlock beside a project's name, on the subject's card, its forms and in the
  list, says that it is locked, and its tooltip by whom, when and why. A project
  without one is not locked; the page says nothing about it.
- The database decides, not the page: an entry, a correction, a withdrawal, a
  note, tags, a baseline weight or a subject form in a locked project is refused
  (`CLB13`), nothing is written, and the page shows the database's message. An
  entry refused for it stays on *Unsent* and can be sent once the lock is
  removed.
- The form being filled in says at its top that its project is locked, or the
  subject's own project (which holds the entry too). What is typed in it is kept.
- An unlock names the lock that the page showed. When it is another by now
  (someone unlocked the project and it was locked again), nothing is done and the
  list is read again.
- It needs the server; nothing of it goes into the outbox.

## 3. Building a template

*Templates → New template* (or *Edit*, or *Copy*). *Close*, signing out, and
signing in as another login after the sign-in ended ask first when the template
has changes that are not published: **Stay on the template** (Esc) keeps them,
**Discard it** goes on. Nothing is asked when nothing was changed, nor when you
change the tab: the template stays as it is. Closing or reloading the page is
asked about by the browser.

- **Name**: lower-case words, such as `post-op check`. It never changes.
  **Label**: what people see. **Description**: optional.
- **Top of the form**: an ordered list of *info items* and *variables*.
  - Info items: project, project members, species, sex, strain, genotype,
    date of birth, age at the session, source, subject notes, subject tags,
    latest weight with % of baseline, endpoint status, last surgery, and the
    previous entry on this form.
  - Variables: any variable, shown from one of three places. `on the subject`
    and `on the project` show its current value there (for example a
    subject's `baseline weight`). `in the previous entry` shows the value of
    one of this form's fields in the subject's last entry on this form.
- **Tags on every entry**: the tags every entry made on the template is
  given (§2.2). Choose existing tags, or type a new one; a new tag joins
  the lab's tags when the template is published. A version keeps its tags:
  entries made on an older version have that version's.
- **Sections** hold **fields**. Each field that takes a value has these
  settings:

  | Setting | Meaning |
  |---|---|
  | Widget | how it is entered (table below) |
  | Variable | the name the value is stored under (§4) |
  | Label | what the person filling in sees (default: the variable's label) |
  | Units | number fields only; fixed for the variable once it has a value |
  | Min / Max | number fields only, written as plain numbers |
  | Options | choice fields: one per line, `value` or `value \| label` |
  | Help | a line of help under the field |
  | Required | the entry cannot be saved without it |
  | Show the previous entry's value | under the field, while filling in |
  | Body weight (compared with the baseline) | number and whole-number fields in `g` (never `kg`): this field is the subject's weight, which colours the subject's card (§2.3). One field of a template at most; ticking one unticks the others |

  *+ Instruction* adds instructions, and a *Heading* widget adds a heading.
  Neither stores anything.

  **Markdown.** An instruction is read as Markdown; a heading and a field's
  help are one line each, so only the first four rows below apply to them.
  Labels, units, options and section titles are plain text.

  | Typed | Shown |
  |---|---|
  | `**bold**` `*italic*` `~~struck~~` (also `__bold__`, `_italic_`) | emphasis |
  | `` `code` `` | as typed, in a fixed-width font |
  | `[text](https://...)`, or the address alone | a link; it opens in a new tab, and pointing at it shows the address |
  | `\*` `\_` `` \` `` `\[` `\~` `\<`, and `\#` `\-` `\>` `1\.` at the start of a line | the character itself |
  | `# heading` (one to six `#`; two sizes) | a heading |
  | `- item` or `* item`, `1. item`; indented for a list in a list | a list |
  | `> text` | a quotation |
  | a line of three backticks before and after | lines of code |
  | `---` on a line of its own | a rule |

  It differs from other Markdown where that would change what was written:
  a line break is kept; a numbered list has the numbers typed (`1. 2. 4.`
  stays so; only a list with the same number on every item is counted up);
  and `> 80%`, `+ 5 mV`, `2*3*4`, `*.mat`, `probe_depth` and `\\nas\_raw` are
  shown as typed. Put anything else that must keep its marks in backticks.
  Tables, images and HTML are not read: they are shown as text. A link must
  begin with `https://` or `http://`; any other is shown as typed.

  The text is stored as typed, and only the page interprets it: the codebook
  (§6) has it with its marks. Versions published
  before this was added are read the same way.

| Widget | Entered as | Stored as |
|---|---|---|
| Number | text box (`12`, `-3`, `0.25`) | number, exactly as typed |
| Whole number | text box (`12`) | number |
| Text (one line), Text (several lines) | text box | text, as typed |
| Choice | buttons (up to 5 options) or a list | the option's value, as text |
| Yes / no | two buttons | `yes` or `no` |
| Date | date picker | `YYYY-MM-DD` |
| Time | time picker | `HH:MM` |
| Date and time | date and time picker | `YYYY-MM-DDTHH:MM±hh:mm`, with the offset of the time chosen (a time that happens twice on its date: of the one chosen, §2 step 5) |

**Layout.** The page arranges the fields itself; a template has no layout
setting. Each section's fields fill a grid of columns at least 220 pixels
wide (four across on a wide screen, one on a phone; the builder's preview
is narrower and usually shows two), in the template's order, row by row. A field is never moved
ahead of an earlier one to fill a gap, so the order you give is the order
people fill in. How wide a field is follows from its widget:

| Width | Widgets |
|---|---|
| one column | Number, Whole number, Date, Time, Date and time, Yes / no; a Choice shown as a list (more than 5 options) |
| two columns | Text (one line); a list whose longest option is more than 28 characters; a one-column field whose label (with units) is more than 32 characters |
| one, two or all columns | a Choice shown as buttons (up to 5 options): as many as its options' labels need |
| the whole row | Text (several lines), Heading, Instruction, and the note |

Where only one column fits, every field takes the whole row. The labels
and boxes of the fields in one row line up, whatever the length of their
labels. Put the fields that belong together next to each other in the
list, and start a new section where a new group begins.

**Checks** lists every problem as you build; the server checks too. When
there are none, **Publish** (Ctrl+S) stores version 1, or the next version
of an existing template, with the **version note** you wrote. Publishing defines
any new variables (§4).

- **Changes from vN.** For an existing template, *Checks* also lists what the draft
  changes of the version you opened: fields added, removed, stored under another
  variable or relabelled; type, units, required, limits, options, help; the
  body-weight mark; the tags; the order, the texts, the top of the form. The
  database makes the list (`lab.fn_form_changes`), and it is the same one a move of
  subjects and the list of versions show.
- **Two changes are asked about before publishing**, because they change what data
  already there mean, or take a warning away. *A value of a choice gets another
  label*: entries keep the value, so `2` would mean *deep* in the old ones and
  *mild* in the new. Give the new meaning a value of its own, or store the field
  under a new variable. (A value one version dropped and a later one uses again is
  found too.) *No field is the body weight any more*: a low weight entered on the
  new version is pointed out nowhere (§2.3). **Go back to the template** publishes
  nothing, **Publish it as it is** goes on.
- **Nothing changed.** Without a change in the definition no version is stored. The
  template's label and description are not part of a version: a change of them is
  saved, and the page says that only that was. A version note is kept with a new
  version only, and the page says when one was not kept.
- **Somebody else published meanwhile.** A publication names the version it was made
  from. When there is a newer one, or the label or description was changed, nothing
  is written, and the page shows what the newer version changed, by whom and with
  which note. **Go on from version N** keeps your draft and compares it with that
  version, so *Changes from vN* lists what it would undo: put back what should stay,
  then publish. **Open version N instead** drops the draft (it asks). **Decide
  later** (Esc) leaves everything as it is; publishing then asks again. The two are
  never merged for you.

**Tags (the list under the templates).** *Templates → Tags* lists the tags
that can be put on an entry, by namespace with what each namespace allows,
and adds a new one. This is where a tag that people will choose while
filling in is made, when no template needs it on every entry. Retiring a
tag and making a namespace are done from MATLAB or SQL
([tagging.md](tagging.md) §5, §10).

**Versions.** A subject form keeps its version until somebody moves it, and entries
already made keep the version they were made on. Publishing moves nobody. A
template is shared by all projects, so a version published for one project is
offered to every subject on the template.

- *One subject.* When a newer version exists, the subject's form shows *Use vN*;
  **Version…** offers every version, an earlier one too. The dialog lists what
  changes.
- *Several subjects.* **Versions** beside a template (shown by itself after a
  publication while subject forms are on older versions) lists the versions with
  their notes, authors, *Show* (the form as it was, to read) and *What changed*,
  and, under **Versions in use**, every subject form by project with its version,
  number of entries and last entry. Tick them (a project's box ticks all of its
  forms in use), choose any version and press **Move…**; the dialog lists what
  changes for them.
- A move names the version the page showed for each form. When somebody moved one
  of them since, none is moved, the page says which and reads the list again with
  your ticks kept. A move needs the server, is one transaction, touches no entry,
  and is kept in `lab.row_history` with the login that made it.
- A page that is shown again after a while looks whether the form on it was moved.
  An untouched form is drawn on the version in use; one being filled in stays as it
  is and says so.
- A version that stores a field under a retired variable cannot be used: every
  entry with the field would be refused (§4).

A template or a subject form that is no longer used can be **retired**: it leaves
the pickers, and nothing is deleted. A subject form used again is on the version
it had, which the page says.

### 3.1 Changing a form during a project

An example: a project follows twelve gerbils, `SUBJ-ID-0123` to `SUBJ-ID-0134`, on
a *Daily check*. After two weeks you want the pupil size too, and a finer scale of
sedation.

1. **Decide for each field: the same measurement, or a new one?** The same one
   keeps its variable. A new one, in another unit or with another meaning, gets a
   new variable, and then has its own column.

   | You change | Values already recorded | The CSV and the plot |
   |---|---|---|
   | A label, the help, the order | stay | nothing: the column is named by the variable |
   | The variable of a field | stay under the old variable | two columns, two fields of the plot |
   | The units or the type | cannot be changed for a variable in use; store the field under a new one (`pupil size um`) | two columns |
   | A field is added | earlier entries were not asked; a correction can fill it in (§2) | a new column, empty for them |
   | A field is removed | stay | the column stays |
   | An option is added | stay | the same column |
   | An option is removed | stay; a correction of such an entry stays valid on its version | the same column |
   | An existing value gets another label | stay, and one value has two meanings: avoid it, use a new value | one column; the codebook says which meaning belongs to which version |
   | Required, minimum, maximum | stay; an old entry is judged by its own version | nothing |
   | The body-weight mark goes | stay | weights entered from now on are not compared with the baseline |
   | The tags on every entry | stay as they are | later entries have the new ones |

2. **Does another project use the template and should not follow?** Then *Copy* it
   and change the copy. Otherwise that project's subjects are offered the new
   version as well.
3. **Have everybody save, and check that *Unsent* is empty** on the computers where
   data are entered.
4. **Edit, read *Changes from v1*, write the version note, publish.** Here: a new
   number field *Pupil size*, in mm; for sedation `4 | very deep` as a new value,
   not a new label for `3`.
5. **Move the subjects, all or some, between two sessions.** The page shows them
   after publishing: *12 subject forms still use an older version*. Tick the
   project, *Move…*, *Move*. Subjects of a control group can stay on version 1.
6. **Reading mixed data.** The CSV's `Form version` says what each row was asked,
   and the codebook beside it (§6) what every version's fields and values meant. In
   the list, *not on v1* is a field that was not asked, an empty cell one left
   blank.
7. **Old entries.** You wrote down the pupil size of `SUBJ-ID-0123` on paper last
   week: *Correct* that entry and fill it in under *Fields added since version 1*.
   The entry stays on version 1. A correction never changes an entry's version, and
   cannot fill in a field that no version of the template has.
8. **An entry refused after the move.** Somebody had the form open, or was offline,
   when you moved the subject. Their entry is not stored; they choose between going
   on with it on version 2 and saving it as version 1 (§7).
9. **Undoing it.** Move the subjects back to version 1, or publish version 1's fields
   again as version 3. Entries made meanwhile stay on version 2.

## 4. Fields are variables

Every field is stored under a **variable**: a named value with a fixed type
and fixed units ([variables.md](variables.md)).

- Typing a variable name that already exists reuses it. The builder shows
  its type and units, whether the name was picked from the list or typed, and they
  must match the field: a number widget for a
  number variable, the same units. When they do not, *Checks* names the remedy, a
  new variable (such as `pupil size um`). An empty *Units* box is no change: the
  field then shows the variable's units.
- Once a version is published, the type and units of its fields' variables
  can no longer change, even before any entry has a value (the database
  refuses the edit): the version says "a number, in g", and so must every
  value stored under it. An entry on a field whose variable no longer holds
  what the field says is refused, and `lab.fn_check_integrity()` reports
  one stored before (`observation_invalid`).
- A variable cannot be **retired** while a subject form in use is on a version with
  a field stored under it: every entry with that field would be refused. The
  database refuses the retirement, from whichever client, and names the template
  and how many subject forms use it. Publish a version without the field and move
  the subjects first. For the same reason no subject form comes onto a version with
  a retired variable. `lab.fn_check_integrity()` reports a form in that state
  (`form_variable_retired`).
- A new name defines a new variable when the template is published. It
  holds numbers for number widgets and text for the others, in the field's
  units, and applies to events.
- Two templates that use the same variable fill the same column of the CSV,
  and their values can be compared. Use the same variable only for the same
  measurement in the same units.
- `entry note` is reserved for the note.

## 5. Values are kept exactly as typed

Each value travels from the page to the database as the text that was
typed, and is stored as that text. A number is stored as the decimal you
wrote, never converted to a floating-point number. So that this is possible
without changing what you typed, a number must be written in the one way
PostgreSQL gives back unchanged:

| Accepted | Refused, with the reason | Why |
|---|---|---|
| `12`, `-3`, `0.25`, `1350.50`, `0.000100` | `1e3`, `.5`, `+1`, `007`, `-0`, `1,5`, ` 12` | each refused form would come back written differently from how you typed it |

Trailing zeros are kept: `1350.50` is stored, shown and exported as
`1350.50`. Other rules:

- A value must be one of a choice's options.
- A whole number has no decimal point.
- A number must lie within the field's min and max.
- A date or time must exist, and a date and time carries its UTC offset.
  Both lie from 1990 up to, not including, 2200, like every date in the
  database: a date as written, a date and time by its instant in UTC
  (`1989-12-31T19:00-05:00` is 1990 in UTC and is taken,
  `2199-12-31T19:00-05:00` is 2200 and is not). A year typed as `0026` is
  refused, never completed.
  A date and time typed in the hour the clocks leave out when they go
  forward does not exist, in your time zone, and is refused, never moved.
- One-line text has no line breaks.
- A blank value is no value; a required field must have one.
- Text, a choice option, the note and the session label may not start
  with `=`, `@`, a tab or a carriage return, nor with `+` or `-` unless the
  whole text is a plain number as above (`-3` and `-0.25` are fine; `+1`,
  `-x` and `-` are not). A spreadsheet that opens the CSV would run such
  text as a formula. It is refused, not altered (`lab.fn_formula_problem`
  is the rule).
- A number with more digits than PostgreSQL's `numeric` holds (131072
  before the point, 16383 after) is refused like any other bad number.

The page checks these as you type. The database checks them again
(`lab.fn_observation_problems`), so no client can store a value that breaks
them.

## 6. The CSV files

The server keeps one file per subject per project:

```
<CSV root>/<project name>/<subject id>.csv
```

| Columns | |
|---|---|
| `Entry ID` | the id of the entry's first version; it stays the same through corrections |
| `Event ID` | the current version's event id |
| `Subject`, `Project` | |
| `Form`, `Form version` | the template and the version the entry was made on |
| `Session label`, `Session time` | the time with its UTC offset, in the server's CSV time zone (`--csv-time-zone`; without it, the zone the database gives the login that writes the file: its `ALTER DATABASE` or `ALTER ROLE` setting, else the PostgreSQL server's `timezone`) |
| `Recorded at`, `Entered by`, `Login` | when the current version was recorded, by whom, under which login |
| `Corrected` | `yes` when the entry has been corrected |
| `Note` | the current note |
| `Tags` | the entry's current tags, as they are shown (a tag without a namespace bare), separated by `; `, in the order of the stored tags (a tag without a namespace is stored as `tag:<value>`) |
| one column per variable | `name` or `name (units)`: form by form in the order the subject's forms were added, and within a form in the order the fields first appear across its versions, up to the one in use (a field added in version 2 comes after version 1's); a variable on two forms is one column. A field only a later version has is a column once an entry was given a value for it |

There is one row per entry, ordered by session time. A cell is empty when
the entry has no value for that variable, including a field its form
version did not have. A value in the column of a field the row's `Form version` did
not have was filled in afterwards, by a correction (§2). Values are exactly the text stored. The file is UTF-8
with a byte-order mark, so Excel reads it as UTF-8, and has CRLF line
endings.

**The file is rewritten from the database after every change**: an entry, a
correction, a note, a change of tags, a withdrawal, a move of the subject's form to
another version (which changes the columns). It shows the current state; the
database keeps the history. The save does not wait for it: the server answers
once the database has the change, and one background writer then rewrites the
file, usually within a second (later when the CSV folder is slow). When the server starts, the writer looks at every
file once, so one that still waited when the server was stopped is written. A file is written to a temporary file in the
same folder and then moved into place, so a reader never sees half a file.

- **Open in Excel?** On Windows, Excel locks an open CSV. The entry is saved
  in the database anyway, and the server retries every minute until the file
  is closed. While it cannot write a file (or the file has waited for more
  than a minute), the page says so, with the reason, on that subject's forms
  and at the next save.
- **The writer's login.** The server reads the database for the files as the
  login in its `PG*` settings (`lab_forms` in the deployment). Without one
  that can connect it writes no file; entries are saved all the same.
- **Edited by hand?** The server remembers the SHA-256 of every file it
  wrote (`_manifest.json`). A file that differs is renamed
  `<subject>.edited-<UTC time>.csv`, never overwritten, before the new one
  is written. Copy a file before editing it.
- **Project renamed?** The old file moves to `_moved/<UTC time>/`.
- **Names that are not valid file names** are made valid: characters Windows
  forbids, control characters and every character outside printable ASCII
  (`é`, a no-break space) become `_`, reserved names such as `CON` get a
  leading `_`, and long names are cut. The file names stay in the lab's set
  of name characters; the subject id inside the file is as stored. A name that had to change gets `~` and 8 hex digits of
  its hash added, so two names never share a file.
- **Rebuild everything** (for example after corrections made from MATLAB):
  `python web/forms/server.py --csv-root <root> --rebuild-csv` regenerates
  every file and leaves an up-to-date file untouched. The deployment runs it
  nightly, with `--status-dir <folder>`: it then leaves
  `forms_csv_rebuild.json` there when it finishes, whatever the outcome
  (format `caraslabdb-task-status/1`: when it ran, its exit code, a one-line
  summary of the files written, unchanged, renamed aside and locked, and
  `stale_after_hours`, 26 unless `--status-stale-hours` says otherwise), for
  monitoring to read. It may run while the server does: both take the lock on
  `_manifest.lock` in the CSV root from reading a subject's entries to
  writing its file, so neither writes an older reading over a newer one, nor
  the manifest from two readings of it.

**The codebook.** Beside the subjects' files, each project's folder has
`_codebook.csv`: what every column and every value meant, in each version of the
forms the project's subjects have. One row per field of a version, and for a choice
or a yes/no one per option:

| Columns | |
|---|---|
| `Form`, `Form label`, `Form version` | join `Form` and `Form version` with a subject's file |
| `Published`, `Published by`, `Version note` | when (in the CSV time zone), by whom, and what the note says |
| `Field`, `Column`, `Variable` | the field's place in the form, the heading its values have in the subjects' files, and its variable |
| `Label`, `Type`, `Units` | as the version showed them; the type is the widget (§9.1) |
| `Value`, `Value label` | an option's stored value and its label in that version |
| `Required`, `Minimum`, `Maximum`, `Body weight`, `Help` | the field's settings |

It is written, guarded against edits and rebuilt like the other files, and
rewritten when a version is published, a label changes, or a form is added to a
subject or moved. The subjects' files get no column for any of this. A label, a
help text or a note that a spreadsheet would run as a formula gets one `'` in front
here (it is no value of an entry).

A CSV file is a copy for analysis, not a record. It is not registered as an
artifact, because it is rewritten. MATLAB reads it with `readtable(file,
"VariableNamingRule", "preserve")`, which keeps the column names.

## 7. When the server cannot be reached

Every entry is first put in an **outbox** in the browser (IndexedDB), and
then sent. It leaves the outbox only once the server has confirmed it is in
the database:

- If the server cannot be reached, or the reply is lost, the entry stays in
  the outbox. The page says so, and resends it every 15 seconds to 2
  minutes, when the network comes back, when the page is shown again, and
  on *Send now*.
- Sending again is safe. The page gives the entry its id before the first
  send, and the database recognises an entry it already has (§9). **The id
  belongs to the form as it was drawn**, not to a press of Save: every save of
  that form is sent under it, and a form drawn again (after a save, *Clear*,
  *Correct*, another subject) has a new one. So the same form saved twice is
  one entry. A send
  with no answer after three minutes is given up like one that could not
  reach the server, and sent again later.
- **An entry the server fails on is set aside.** When the server answers one
  entry with an error of its own (`500`), the entry stays in the outbox, marked
  *set aside* on the Unsent tab with what the server said and when, and the
  entries after it are sent. It is tried again after a minute or more, after
  the others, and by *Send now*. Changes of the same entry keep their order: a
  correction or a note of an entry set aside waits for it, and the tab says so.
  When the server cannot be reached, or says that it is busy (`502`, `503`,
  `504`, or no answer), everything waits, in order.
- An entry the server refuses (a value, a tag, a
  correction of something changed since) was not stored. It stays in the
  outbox, *refused*, with the reason and what was typed, and is never sent
  again by itself. While its form is still open, correct it there and save
  again: it takes the refused one's place, under the same id. Once the form
  is gone, type it again from the *Unsent* tab and discard it there. Only a
  refused entry is ever changed under its id; one that may have been stored
  (no answer came) is sent again exactly as it was, and its form is cleared.
- **An entry made on another version than the subject's form uses now** is refused
  too: the form was moved after the person opened it. Saving it again as it is
  would be refused again, so the page asks, on the form while it is open and in the
  item's row on the *Unsent* tab, and shows what differs between the two versions:
  - **Continue on version N** opens the form of the version in use, as a new entry,
    filled in with every value whose variable is still a field there and that is
    still valid; the session time, label, note and chosen tags go along. What has no
    place is listed with the reason, and *Add them to the note* puts it into the
    note. The person checks and saves. The refused entry stays on the *Unsent* tab
    until the new one is in the database, or until it is discarded there.
  - **Save as version M**, the version it was filled in on, stores it as it was
    typed, on that version. It is said in what is sent (`keep_form_version`), and
    the database takes only a version that this subject form has used, which
    `lab.row_history` proves.

  Nothing is stored on either version without that choice. Both need the server;
  while it cannot be reached they are shown and wait.
- An entry is sent only while its author is signed in. Entries of another
  login wait for that login. A browser has one sign-in for all its tabs:
  when someone signs in in another tab, a tab still showing the earlier
  login sends nothing more. Its next save is refused by the server, the tab
  shows the sign-in again, and the entry waits in the outbox until its
  author signs in again.
- The **Unsent** tab lists what is waiting. *Download (JSON)* and *Download
  (CSV)* save a copy; a JSON copy can be imported again (§7.3). *Discard*
  never takes out an item while it is being sent (from any tab): it waits
  for that send. If the send failed, the item is discarded; if it reached
  the database, the entry is recorded, and the page says so instead (withdraw
  it from the entry list if it should not stand).
- The page warns before you close it while anything is unsent, or while the
  form, or a template being built, holds something not saved.
- Note changes go through the outbox too. Withdrawing an entry and setting
  a baseline weight (§2.3) need the server.

The outbox lives in that browser on that computer. Clearing the browser's
site data deletes it. In a private window, the page warns that nothing
survives closing it.

### 7.1 Opening the page while the server is down

Once the page has been opened while the server could be reached, it opens
at its usual address while the server cannot be. The browser keeps a copy
of it (a *service worker*, `forms-sw.js`; it needs HTTPS, or `localhost`,
which is how the page is served). The *Unsent* tab says whether this
browser keeps the copy.

- The copy is the page itself (`forms.html`, `forms.js`, `forms.css`) and
  nothing else: never an answer of the server's API, so nothing that
  carries data or a sign-in.
- The page is taken from the server whenever it answers, and from the copy
  only when it does not (within 5 seconds, or with the proxy's error).
- The copy is refreshed when the server answers: the browser asks for the
  page's worker at each visit, and when the page has changed it keeps a new
  copy, complete and checked against the hashes the server gives, and
  deletes the old one. A page opened from an older copy then offers a
  reload.

### 7.2 Entering data while the server cannot be reached

The page keeps, in this browser, what it read while the server could be
reached: the subjects and forms opened here (when a subject is opened, its
other forms are read too), the tags, and the browser's sign-in as the
server last stated it. While the server cannot be reached, a banner says
so, and says what the page is using: *Offline … New entries are kept in
this browser, as `<login>`, until `<time>` … Using templates and subjects as
of `<time>`, as read in this browser.* The subject's card and the form say
the same.

- **Only the login that was signed in, and only until its sign-in ends.**
  Every answer of the server states the browser's sign-in and how long it
  has left. While the server cannot be reached, the page lets new entries
  (and note changes) into the outbox only for that login, and only until
  that sign-in ends as the server last stated it: 30 minutes after the last
  request that reached the server, or 12 hours after signing in, whichever
  comes first (the server's `--idle-minutes` and `--max-hours`). After that
  the page refuses a new entry and keeps what was typed in the form; signing
  in again needs the server. If another login has signed in in this browser
  since (in another tab), the page refuses too.
- Entries made then are sent the usual way: when the server answers and
  their author is signed in (at once when the server still holds the
  sign-in, as after a network outage; otherwise after signing in again).
- The page checks for the server every 15 seconds to a minute, when the
  network comes back, when the page is shown again, and on *Send now*.
- **What needs the server:** signing in, listing the entries (and so
  correcting, withdrawing, changing tags), the plot, the baseline weight,
  adding a form to a subject, and the Templates tab. A subject or form never
  opened in this browser cannot be used offline, and the subject search
  lists only the subjects opened here.
- **An entry names the version of the template it was made on.** When it
  arrives after the subject's form has moved to another version, it is
  refused (`409`), nothing is stored, and it stays in *Unsent* until its author has
  chosen to go on with it on the version in use or to save it on the one it was
  filled in on (§7).
- **Signing out** deletes what the page kept for offline use. When the
  server cannot be reached, the sign-out is completed with it the next time
  it answers, and until then the page does not use the browser's sign-in.

### 7.3 Importing a downloaded file

*Unsent → Import (JSON)…* (Ctrl+O) reads a file made by *Download (JSON)*
(format `caraslab-forms-outbox/1`), in this browser or another, for example
to move unsent entries from a computer whose browser cannot reach the server.

- **Every item is checked** to have exactly the shape of an outbox item:
  its keys, the ids, the times as the page writes them, values as text,
  and a summary that agrees with what it sends. An item that does not is
  refused, with the reason; a file of another format adds nothing.
- An item whose id is in the outbox already is **unchanged** when its
  content is the same, and **refused** when it differs: it is never written
  over.
- The page says how many were added, unchanged and refused, and why each
  was refused.
- **What is added is held, never sent automatically** (not even by *Send
  now*), because anyone can make such a file. Its author, signed in with the
  server, uses *Check and send*: each entry is shown with its subject form
  as the database describes it now (subject, form, project) beside what the
  file says, and with its values, note and tags. One whose subject is not
  the file's or whose subject form does not exist stays held; discard it, or
  enter it again by hand. One filled in on another version than the subject form
  uses now has the two choices of §7: *Continue on version N*, or *Save as version
  M*, ticked to send it with the others. *Send*
  then sends the others, the usual way. Imported items of another login
  wait for that login to sign in here.

## 8. Security

- **Each member signs in with their own database login.** The server
  connects as that login and keeps the connection, in memory, for that
  browser session. The server keeps no copy of the password and writes it
  nowhere, but the database client library (libpq) keeps it inside the open
  connection, in the server process's memory, until the session ends. The
  database's own privileges (`lab_rw`) decide what a member may do. There is
  no shared writing login. Logins that are not in `lab_rw`, and superusers,
  cannot sign in.
- The session cookie is `HttpOnly`, `SameSite=Strict` and, when deployed,
  `Secure` with the `__Host-` prefix. A session ends at sign-out, after 30
  minutes without a request, after 12 hours, when its connection is lost,
  or when the browser signs in again (in any tab, as any login): the new
  sign-in replaces the browser's cookie, so the session the cookie named is
  ended and its connection closed (once a request of it that is still
  running has finished). A sign-in that fails leaves it alone.
  Before each request the server also asks the database, on the session's
  connection, whether the login may still sign in and is still in `lab_rw`:
  once the administrator has disabled it (`ALTER ROLE ... NOLOGIN`), let its
  password expire or taken it out of `lab_rw`, the member's next request is
  answered `401` (`signed_out`) with nothing done, and the session is ended. The
  page signs out and says why; what is unsent stays in the browser, for that
  login.
  A statement that fails on a working connection (a timeout, a deadlock)
  does not end it: the request is answered `503`, to be tried again.
  Repeated wrong passwords for one login are slowed down: after 5 failures,
  each within 30 seconds of the one before, sign-ins for that login are
  refused until 30 seconds have passed since the last; then the count
  starts again, so an occasional wrong password (anyone's) never keeps a
  member out.
  A connection that the database closes without a reason during a sign-in is
  tried once more (on Windows the reason for a refused login can be lost), and
  counts as one attempt.
- Every request that changes something must carry `X-CarasLab-Forms: 1` and
  come from the page's own origin. It also names the login the page shows
  (`X-CarasLab-Login`; for an entry from the outbox, its author's). A
  browser has one cookie for all its tabs, so after a sign-in in another tab
  it may be another login's session; a request that names another login than
  its session's is answered `401` (`signed_out`), and nothing is done.
- The page loads nothing from elsewhere and runs no inline script, under a
  strict Content-Security-Policy. Everything a person typed, including a
  template's labels, is put on the page as text, never as HTML.
- Run the server on 127.0.0.1 behind the HTTPS proxy. The sign-in password
  crosses the network only inside HTTPS.

**Offline use (§7.1, §7.2) is no wider than a signed-in tab left open.**

- *The page's copy* (the service worker) is a script of the page's own
  origin, under its own folder (`/forms/`), allowed by the page's
  Content-Security-Policy (`worker-src 'self'`) and under it itself. It
  keeps only the page's three files, each checked against the SHA-256 the
  server gave, and of each only the headers that describe it (its type, its
  Content-Security-Policy and the other security headers, its date): never a
  header that could carry credentials, and never the page without its
  Content-Security-Policy. It answers no other request, so no answer of
  `api/` -- the data, the session -- is ever kept by it.
- *What the page keeps for offline use* (IndexedDB) is what the member read
  while signed in (subjects, forms, tags) and the server's last statement of
  the browser's sign-in: its login and until when. Never the password: the
  page holds it only for the sign-in request, and the server writes it
  nowhere. An explicit sign-out deletes all of it.
- *The window.* While the server cannot be reached, a new entry is let into
  the outbox only for the login of the browser's sign-in as the server last
  stated it, and only until that sign-in ends as stated (the idle limit from
  the last request that reached the server, or the maximum from signing in).
  A tab left open could do the same: until the server ends its session, its
  next request would be accepted. The statement is shared by the browser's
  tabs, so a sign-in as another login in another tab ends the window for the
  first login. A page opened offline after the window has ended is not
  signed in.
- *Nothing reaches the database without the author's own session.* An
  entry made offline is sent, like any other, only on a session of its
  author's login, naming that login (`X-CarasLab-Login`), and the database
  checks it again. Someone at the computer during the window can add
  entries to the outbox under the login signed in there, as they could at a
  signed-in tab; they are recorded only while that login is signed in, and
  can be corrected or withdrawn like any other entry.
- *The clock.* The window is measured on the computer's clock, from when
  the request that got the statement was sent (never later than the
  server's own end). Setting the computer's clock back would lengthen it;
  it would still not let an entry reach the database without the author's
  session.
- *Imported files* (§7.3) are untrusted. Every item is checked; nothing is
  written over; and what is added is never sent until its author, signed in
  with the server, has looked at it beside the database's own description
  of its subject form, and sends it.

## 9. Reference

### 9.1 Template definition (format 1)

```json
{"format": 1,
 "header": [{"item": "species"}, {"item": "latest_weight"},
            {"variable": "baseline weight", "source": "subject", "label": "Baseline"},
            {"variable": "probe depth", "source": "previous_entry"}],
 "sections": [{"title": "Recording",
               "fields": [{"widget": "number", "variable": "probe depth", "label": "Probe depth",
                           "units": "um", "required": true, "min": "0", "max": "6000",
                           "help": "Below the pia", "show_previous": true},
                          {"widget": "number", "variable": "weight", "units": "g",
                           "body_weight": true},
                          {"widget": "choice", "variable": "hemisphere",
                           "options": [{"value": "L", "label": "Left"}, {"value": "R", "label": "Right"}]},
                          {"widget": "instruction", "text": "Check the headcap before connecting."}]}],
 "tags": ["tag:perceptual_learning", "topic:tonotopy"]}
```

- `header` items are `{"item": ...}` or `{"variable", "source", "label"?}`.
  Source is `subject`, `project` or `previous_entry`.
- Field keys are `widget`, `variable`, `label`, `units`, `required`, `min`,
  `max`, `options`, `help`, `show_previous`, `body_weight`, and `text`
  (headings and instructions only). `text` and `help` are Markdown (§3),
  stored as typed.
- `body_weight: true` marks the field that is the subject's body weight
  (§2.3): a `number` or `integer` field with `units` `g` (never `kg`), one field
  of a definition at most. It applies to the entries made on that version.
- `min` and `max` are strings, so they keep their exact digits.
- `tags` (optional) are the tags every entry made on the version is given.
  Each is written as the database spells it (`tag:perceptual_learning` for
  a tag without a namespace), must be one an event can be given, and none
  may be listed twice or share a single-valued namespace with another.
- Unknown keys are refused. `lab.fn_form_definition_problems(definition,
  strict)` lists every problem.

### 9.2 SQL

| Function / view | Does |
|---|---|
| `lab.fn_publish_form(name, definition, p_label, p_description, p_note, p_by, p_expect_version)` | defines the fields' variables, registers the template's tags, creates the template on first use, appends a version unless the definition is unchanged; returns `(version_number, is_new, label_changed, description_changed)`. `p_expect_version` is the version the definition was made from (0: a new template): `CLB12`, nothing written, when another was published since |
| `lab.fn_form_changes(form, from_version, definition)` | what a definition changes of a version, one row per difference with a sentence (`message`), `asks` for what is confirmed before publishing |
| `lab.fn_form_fields(definition)`, `lab.fn_form_later_fields(form, version)` | a definition's fields with the labels and units shown; the fields later versions have and this one has not |
| `lab.fn_add_subject_form(subject_id, form_name, project_id, form_version)` | returns the subject form for (subject, project, template), creating it if needed; an existing one stays on its version |
| `lab.fn_record_observation(event_id, subject_form_id, occurred_at, session_label, values, note, p_supersedes, p_session_id, p_attributes, p_recorded_by, p_tags, p_form_version, p_added_values)` | records an entry or its correction in one transaction, with the form's tags and the chosen ones (`p_tags`, existing tags only); returns `inserted` or `existing`. `p_form_version` puts a new entry on another version its subject form has used; `p_added_values` is a correction's values for later fields |
| `lab.fn_set_entry_note(event_id, note)` | changes an entry's note (not a withdrawn one's); returns `set`, `unset` or `unchanged` |
| `lab.fn_set_entry_tags(event_id, tags)` | sets the tags an entry has besides its form's own: adds the chosen ones it lacks, removes the others (not on a withdrawn entry); returns `changed` or `unchanged` |
| `lab.fn_retract('event', event_id, reason)` | withdraws an entry |
| `lab.fn_next_pup_ids(p_count)` | the next `p_count` (1 to 1000) subject ids of pups, as `(ordinal, subject_id)`; it reserves nothing |
| `lab.fn_set_variable('subject', subject_id, 'baseline weight', p_number => value, p_note => note)` | sets a subject's baseline weight (§2.3); `p_units => 'g'` only when the variable is not defined yet |
| `lab.observation_active` | active entries with `field_values` (values as stored text), `note` and `tags` (current tags, as stored); the plot reads it too |
| `lab.fn_subject_project_columns(subject_id, project_id)` | a subject's CSV columns for a project |
| `lab.fn_form_definition_problems(definition, strict)`, `lab.fn_observation_problems(form, version, values)`, `lab.fn_added_value_problems(form, version, values)`, `lab.fn_formula_problem(text)` | the checks, for clients to run first (`fn_formula_problem` is the spreadsheet-formula rule, NULL when a text is fine) |
| `lab.fn_tag_problem(kind, tag)` | what stops a tag from being put on that kind of entity, or `NULL` |
| `lab.fn_entry_tag_problems(form, version, tags, current)`, `lab.fn_form_tags(form, version)` | the checks of an entry's chosen tags; the tags a version puts on every entry |

`values` is `{"variable": "text as typed"}`. A JSON number is refused.

**Tags of an entry.** A new entry is given the tags of its form version
(`definition.tags`; a tag retired since is left out) and `p_tags`, all
through `lab.fn_tag`, so each row of the tag log says who and when, and the
form's rows say which form put them there. `p_tags` must be tags that
exist: unlike `lab.fn_tag`, an entry registers nothing, also not in a
namespace with an open vocabulary. Two tags of a single-valued namespace
(two chosen ones, or one beside the form's own) are refused, never one
replacing the other. A correction carries its entry's current tags; with
`p_tags` it is then set to those and the form's
(`lab.fn_set_entry_tags`), without it they stay as carried.
`lab.fn_set_entry_tags` never removes a tag of the entry's form, refuses
to remove a tag of an immutable namespace, and takes the current version
of an entry only. A tag that cannot be put on or taken off is `CLB02` with
field `tags`.

`lab.fn_record_observation` stores a SHA-256 digest of the entry in
`event.attributes.client_digest`, computed over the subject form, time,
label, session, predecessor, note and non-blank values, over `p_form_version` and
the added values when they are given, and over the
chosen tags when `p_tags` is given (canonical and in order, so their
spelling and order do not matter; a call without `p_tags` has the digest
it would have had before entries carried tags):

- An existing event with the same id and digest is `existing`, and nothing
  is written. This is checked before anything else.
- The same id with anything else is SQLSTATE `CLB01`.
- Value problems are `CLB02`, with `[{field, problem}]` as JSON in `DETAIL`.
  A session time that is not finite, or not from 1990 up to 2200, is one too
  (field `occurred_at`, reported alone).
  So is a value of a date or a date and time field outside the same range
  (field: its variable; §5). A correction holds every value of its entry, so
  it is refused as well while it leaves such a value, stored another way than
  through a form, as it was.
- A new entry is on its subject form's version. `p_form_version` puts it on another
  only when the subject form has used it (its row, or an earlier one in
  `lab.row_history`); any other version is refused, and a correction takes none but
  its entry's.
- `p_added_values` (`{"variable": "text as typed"}`, `null` to clear one) is for a
  correction. A variable that is not a field of a later version of the template is
  `CLB02`, as is a value its field there does not take. One that is not named stays
  as the entry has it.
- Correcting an entry that was already corrected is `CLB03`.
- Correcting an entry that was withdrawn is `CLB10` (`entry <id> has been
  withdrawn, so …`), and so is a change of its note or tags. The correction
  would be active, and the entry back. (Other events are different: one
  retracted is restored by superseding it, `database-design.md` §4.3.) The
  rule holds for every way a correction is written: `lab.fn_supersede_event`
  and a plain `INSERT` are refused with the same code and message. Of a
  withdrawal and a correction made at the same time, the second is refused.

`lab.fn_check_integrity()` reports `observation_invalid` when a stored entry
breaks its version's rules, for example after a value is unset from MATLAB. A value
for a field the entry's version lacks is not judged.

### 9.3 HTTP

The page uses these JSON endpoints, under the page's own path.

| Method | Endpoints |
|---|---|
| `GET` | `api/session`, `api/forms`, `api/form?name=&version=`, `api/form/changes?name=&from=&to=`, `api/form/usage?name=`, `api/variables?q=`, `api/tags`, `api/tag/check?tag=`, `api/subjects?q=`, `api/projects`, `api/subject?subject=`, `api/context?subject_form=`, `api/entries?subject_form=`, `api/series?subject_form=&variable=&compare=`, `api/note-history?event_id=`, `api/baseline?subject=`, `api/colony` |
| `POST` | `api/login`, `api/logout`, `api/form/validate`, `api/form/publish`, `api/form/retire`, `api/tag/register`, `api/subject-form/add`, `api/subject-form/update`, `api/subject-form/move`, `api/entry/check`, `api/entry/submit`, `api/entry/note`, `api/entry/tags`, `api/entry/withdraw`, `api/baseline`, `api/project/lock`, `api/colony/save`, `api/colony/pups`, `api/colony/limit`, `api/colony/assign`, `api/colony/withdraw` |

Every `POST` but `api/login` and `api/logout` names, in `X-CarasLab-Login`
(percent-encoded), the login the page shows; when that is not the
session's login it is answered `401` with `signed_out`, nothing done and the
session left as it is (§8). A request of a session whose login may no longer sign in is
`401` with `signed_out` too, and ends the session (§8). The answers carry the database's own messages
for refusals: `409` for `CLB01`, `CLB03`, `CLB10`, `CLB11`, `CLB12` and `CLB13`, `422` for `CLB02` with its
`problems`. A statement that fails on a working connection (a statement or
lock timeout, a deadlock) is `503` with its SQLSTATE as `code` and without
`signed_out`: nothing was changed, and the request may be sent again. A lost
connection is `503` with `signed_out`. Any other failure is a fixed
message, with the cause in the server's log.

**The browser's session, in every answer.** Every JSON answer carries
`X-CarasLab-Session-Login` (percent-encoded) and
`X-CarasLab-Session-Expires-In` (whole seconds) when the browser's cookie
names a live session (the one a sign-in has just begun included), and
neither when it names none (after a sign-out, an expiry, a restart of the
server). They state the cookie's session whatever login a request names, so
a page whose login is not the one stated knows that another login has
signed in since. *Expires-In* is how long until the server ends the session
if nothing uses it: the earlier of `--idle-minutes` after its last request
and `--max-hours` after its sign-in. A request that is not an API call does
not count as a use. `api/session` and `api/login` also give `idle_minutes`,
`max_hours` and `expires_in`. The page keeps the last statement, timed from
when its request was sent (§7.2).

The page's copy for offline use is `forms-sw.js`, served from the page's
folder with `Cache-Control: no-cache` and the page's security headers; the
server writes into it the SHA-256 of `forms.html`, `forms.js` and
`forms.css` as it serves them, and a version derived from those and from the
worker's own text.

`api/entry/submit` takes `occurred_at` as a date and time with its UTC
offset (`2026-11-14T14:30:00.000Z`, `2026-11-14T09:30-05:00`, at most six
decimals of a second); anything else, a date alone included, is `400`.
It takes `form_version` (optional, a whole number): the version of the
template the page showed. A new entry (not a correction, and not yet in the
database) whose subject form uses another version is `409` with `code`
`form_version_changed` and the current `form_version`, and nothing is
stored; the subject form's row is locked (`FOR SHARE`) from the check to the
insert. A resend of an entry the database has is answered as always.
A correction (`supersedes`) also says what it was made from:
`expect_note_value_id`, the entry's `note_value_id` as `api/entries` gave it
(`null` when it gave none, but always present), and, when it has `tags`,
`expect_tags`, the entry's `tags` as given (without `tags` a correction keeps
the tags its entry has). When the entry's newest note row or its tags are
others by then, the answer is `409` with `code` `entry_changed`, `changed`
(`note`, `tags` or both), `note_now` (as `api/entry/note` gives it) and
`tags_now`, and nothing is written. The comparison is made in the
correction's transaction, after `lab.fn_record_observation` has read what it
carries, so no change that the correction would undo goes unseen. A
correction the database has already is `existing` whatever changed since, and
one of an entry corrected since is `CLB03`, of one withdrawn since `CLB10`.
The page keeps the refused correction in the outbox with both (`conflict`) until its author decides (§2).
Two members concern versions (§3.1, §7). `keep_form_version: true`, for a new entry
that names its `form_version`, stores it on that version although the subject form
uses another. `added`, for a correction, is `{"variable": "text as typed"}` for
fields later versions have and the entry's has not; `null` clears one, and one not
named stays.

**Changing a form.** `api/form/publish` takes `expect_version`, always: the version
the draft was made from, 0 for a new template; and, when the person changed them,
`label` and `description` with what the page showed (`expect_label`,
`expect_description`). When the template has another version, label or description by
then, nothing is written: `409` with `code` `form_changed`, `changed`, the template
as it is (`now`) and what the newer version changed (`changes`). The answer of a
publication says `is_new`, `label_changed`, `description_changed` and
`on_older_versions`, how many subject forms in use are on earlier versions.
`api/form/validate` with `name` and `base_version` also gives the draft's `changes`.
`api/subject-form/update` with a `form_version` takes `expect_form_version`, and
`api/subject-form/move` a `form_name`, a `form_version` and `subject_forms`, a list of
`{subject_form_id, expect_form_version}`: compared under the rows' locks, all moved or
none, `409` with `code` `version_changed` and the forms that are elsewhere (`now`).
`api/subject-form/add` answers the `form_version` the subject form has, and whether it
was there already (`existing`) and retired (`was_retired`).

`csv`, in the answers of `api/entry/submit`, `api/entry/note`,
`api/entry/tags` and `api/entry/withdraw`, is `status` and `message`:
`queued` (the subject's file is rewritten next; nothing to report),
`pending` or `conflict` (it is queued too, but before this change it could
not be written, for the reason in `message`: locked, or a folder that does
not answer; a name that differs from another's only in letter case),
`unchanged` (nothing changed) or `disabled` (`--no-csv`). `api/context`
gives `csv` as `pending` or `conflict` with its `message`, or `null`.

`api/entries` lists the newest `limit` (500) active entries of a subject
form, newest first, and `more` is `true` when there are older ones it does
not list. `columns` are the fields to list them with (§2), each with the `title` to
show, and `versions` says for each of their versions which variables it has and how it
labelled its options. A point of `api/series` has the entry's `form_version`, whether
that version has the field (`asked`) and the `label` it gave the value; an option that
has had more than one label has them all in `labels`, each with its `versions`.

Tags (§2.2): `api/tags` lists the tags that can be put on an entry, retired
ones marked, each with its namespace's `mutability` and `cardinality`, and
the namespaces. `api/tag/check` gives a text's canonical `tag`, its
`display`, the `problem` with it (or `null`) and whether it `is_registered`;
it writes nothing. `api/tag/register` makes a new tag
(`lab.fn_register_tag`) and is what the tag list on the Templates tab
calls. `api/entry/submit` takes `tags`, a list of texts, optionally;
`api/entry/tags` takes `event_id`, `tags` and `expect_tags`, the entry's
`tags` as `api/entries` gave them (a list, always present), and answers
`outcome` and `csv`. When the entry has other tags by then, it answers `409`
with `code` `entry_changed`, `changed` (`["tags"]`) and `tags_now`, and writes
nothing, with two exceptions, as for a note: the entry has the tags sent
already (`outcome` `unchanged`), and it has been corrected or withdrawn
since, which is refused with the database's reason. The comparison and
`lab.fn_set_entry_tags` run in one transaction under the entry's lock, which
that function takes, and the lock every write of a tag of the event takes,
from whichever client, so no change of the tags comes between them. Neither
makes a tag.

`api/series` is the plot's read (§2.1), and writes nothing. `compare` is
`none` (the default: the subject form's own entries), `project` (every
subject form on the same template in its project) or `all` (in every
project). It answers:

- `variable`: the field, with its `kind` (`number` or `category`), units
  and, for a choice, its options;
- `series`: one per subject form, each with `subject_id`, `project`,
  `is_self` and its `points`: `session_no`, `occurred_at`, `session_label`
  and `value`, the stored text or `null` when the entry has none;
- with `compare`, `mean`: `[{session_no, n, mean}]`, the mean as text, with
  `mean_places`, `mean_series` and `mean_subjects` (the subject forms, and
  the subjects, that have a value).

`session_no` is numbered by the database, over `lab.observation_active`,
by session time and then entry id, as the CSV orders its rows. A field
that is neither a number nor a choice, and `compare` on a choice, are
`422`. The fields a template offers the plot are in `api/context`
(`plot.fields`).

`api/baseline?subject=` is the subject's baseline weight (§2.3), and
`api/subject` carries the same object as `baseline`:

- `variable`: the definition of `baseline weight`, or `null` before it is
  defined; `units`: its units (`g` before it is defined);
- `current`: `value` (the text stored), `units`, `value_type` (`number` or
  `text`: the page compares only a number), `set_at`, `set_by`,
  `set_login`, `note` and `value_id`, or `null` when there is no current
  value (the header's `subject_variables` in `api/context` carry
  `value_type` too);
- `history`: every row of the log for the subject, newest first, with `op`
  `set` or `unset`; `latest_value_id`: the id of the newest, or `null`;
- `problem`: why the page cannot set it (retired, holds text, does not
  apply to subjects), or `null`.

`api/subject` and `api/context` also carry `latest_weight`, the subject's
latest weight on record (§2.3), or `null`: `source` (`husbandry` or
`form`), `event_id`, `occurred_at`, `value` (the text stored), `units`
(`g` for a husbandry weight, else the variable's units) and, for a form,
`form_name`, `form_label`, `session_label` and `variable`. The page
compares it with the baseline; the server does no arithmetic on it.

`api/projects`, `api/subject`, its `subject_forms` and the `subject_form` of
`api/context` carry `project_lock`: the lock in force (`lock_id`, `locked_at`,
`locked_by` as a name, `locked_login`, `note`) or `null`. `POST api/project/lock`
takes `project_id`, `locked` (true to lock, false to unlock), `note` (optional)
and, to unlock, `expect_lock_id`, the `lock_id` that was shown: another one now is
`409` with `code` `lock_changed`, nothing done. It answers with `projects`, as
`api/projects`. A write in a locked project is `409` with `code` `CLB13`.

`POST api/baseline` takes `subject_id`, `value` (text), `note` (optional)
and `expect_value_id`: the `latest_value_id` the page showed, `null` when it
showed none, but always present. It answers `422` for a value that is not a
plain decimal (§5) or not more than 0, `409` with `baseline` as it now is
when the newest row is another one (nothing is written), and otherwise
`outcome` `set`, the new row's `value_id` and `baseline`. The comparison and
the write hold the lock `lab.fn_variable_value_policy` takes for that
subject and variable, so no writer, from any client, comes between them.

`POST api/entry/note` takes `event_id`, `note` (text, or `null` to clear
it) and `expect_value_id`: the entry's `note_value_id` as `api/entries` gave
it (the id of the newest row of the entry's note: a text, a clearing, or the
row a correction carried), `null` when it gave none, but always present.
When the newest row is another one by then, it answers `409` with
`note_now` (`value_id`, `note` or `null`, `set_at`, `set_by`, `set_login`)
and writes nothing, with two exceptions: the note is already the text sent
(`outcome` `unchanged`: the same change sent again), and the entry has been
corrected or withdrawn since, which is refused as before with the
database's reason. Otherwise `outcome` (`set`, `unset` or `unchanged`),
`csv` and the new `note_value_id`. The comparison and
`lab.fn_set_entry_note` run in one transaction under the two locks that
function takes (the entry's, then the note's), so no change of the note
comes between them. The page keeps a change answered `409` in the outbox,
refused, with `note_now` (`conflict`), until its author decides (§2).

`api/colony` is the colony (§2.4): `entered_in` (`lab.colony_entry`: `database`,
or `master_log` during the transition, when every `POST` below but
`api/colony/limit` is `409` with `code` `CLB11`, nothing written), `pairs`, `litters` (each with `births`),
`protocols` (each with `is_expired`), `limits`, `usage`
(`lab.protocol_usage`), `assignments` (`lab.protocol_assignment_history`,
with the subject's `is_endpointed`), `species`, `people` and `projects`
(the active ones) for the pickers, `next_pup_ids`, the ids the next pups get
(`lab.fn_next_pup_ids`; 50, as many as may be registered at once), and
`pup_id_highest`, the number they follow (0 for none). Dates, counts and ids of the editable columns are the text
PostgreSQL prints. `POST api/colony/save` takes `kind` (`pair`, `litter` or
`protocol`), `mode` (`add` or `update`), `key` (the pair code, litter id or
protocol code), `values` (column to text, or `null` for not recorded; only
the record's own columns) and, for an update, `expect`: every editable column
as the page read it. It answers `409` with `row` as it now is when the record
is not so (nothing written), `404` for a key that matches nothing, and
otherwise `outcome` (`added`, `updated` with `changed`, or `unchanged`) and
`row`. A litter being added may carry `pups`: `project_id`, `species_code`
(or `null`: the parents') and `pups`, a list of `subject_id`, `sex` and
`birth_weight_g`, all text; litter and pups are one transaction, and the
answer's `pups` lists each `subject_id` with its birth's `event_id`. The
ids must be the first of `next_pup_ids`, in order: otherwise the
answer is `409` with `pup_id_highest` and `next_pup_ids` as they now are, or, when they are pups of
that litter already (a request sent twice), a `409` that names them and has
neither; nothing is written either way. `POST
api/colony/pups` takes the same with `litter_id`, for a litter already
recorded. `POST api/colony/limit` takes `protocol_code`, `species_code`,
`approved_n` (plain digits), `note` and `expect` (the row as shown,
`{approved_n, note}`, or `null` when there was none; `409` otherwise).
`POST api/colony/assign` takes `subject_id`, `protocol_code`, `assigned_on`
(`YYYY-MM-DD` or `null`) and `note`, and answers `assignment_id`;
`POST api/colony/withdraw` takes `assignment_id` and `reason` and answers
`withdrawal_id`. The person recorded is the signed-in member's.

## 10. Running it

```bash
# a scratch database with the schema and grants, and a member login
createdb lab_dev
psql -d lab_dev -f design_docs/schema.sql -f design_docs/grants.sql
psql -d lab_dev -c "CREATE ROLE dev_member LOGIN PASSWORD 'devpass' IN ROLE lab_rw"
psql -d lab_dev -c "INSERT INTO lab.person (full_name, db_login) VALUES ('Dev Member', 'dev_member')"

PGDATABASE=lab_dev python web/forms/server.py --csv-root /tmp/forms-csv --insecure-cookie
# open http://127.0.0.1:8779/ and sign in as dev_member
```

`--insecure-cookie` drops the cookie's `Secure` flag so that it works over
plain `http://localhost`. Never use it behind the proxy. The end-to-end
checks that CI runs, the first of the server through its API, the second of
the page in a headless browser (it needs Playwright; each on a database of
its own):

```bash
PGDATABASE=lab_forms python tests/check_forms_server.py
PGDATABASE=lab_formspage python tests/check_forms_page.py
```

For how to run the second, and for the checklist of what it leaves to a
person, see [testing-locally.md](testing-locally.md) §4.1.

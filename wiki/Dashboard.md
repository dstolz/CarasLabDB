# The dashboard

The dashboard shows everything in the database and changes nothing, so you
cannot break anything here. It is at the top address of the lab's server.

**Help** beside the search box (`F1`) opens the page of this wiki for the tab
or page shown, and many headings and every quick look have a Help link of their
own.

The data are read when the page opens. **↻ Refresh** (`r`) reads them again. The
header says *Live database* and the time of the data. (A page that says
*Synthetic sample data* is the demo: none of its animals are real.)

## Find an animal or a project

Type part of the id or name in **Go to a subject or project…** (`g`) and press
`Enter`. That opens its page: [Project and subject pages](Project-and-Subject-Pages).

## The tabs

| Tab | Shows |
|---|---|
| **Overview** | What needs attention, one line on [the backups](Backups-and-Restores#the-backups-page) (`b`), the projects, links to the lab's other pages, what was recorded lately, System status, Integrity, Tags, and folded at the end **Summary figures** (`s`) |
| **Projects** | A table, or a tree down to the files (**Table** / **Tree**). A padlock marks a [locked project](Locked-Projects) |
| **Subjects** | Every animal with its latest weight, sessions and status |
| **Sessions** | Recording sessions, with their folders |
| **Event log** | Every event: births, surgeries, recordings, weights, form entries and the rest |
| **Artifacts** | Every registered file, its state and its latest check |
| **Variables** | Every named value the lab uses, with its units |
| **Colony** | [Protocols, assignments, pairs and litters](#the-colony-tab) |

Click a column heading to sort. Click a row for a quick look; click an animal's
or project's name for its page. `1` to `8` switch tabs and `/` goes to the tab's
search box.

## Filters

The filters at the top (species, subject, event type, dates, tags) apply to the
tabs of data rows. The Variables and Colony tabs, *Needs attention* and *System
status* are always about the whole lab. **Reset filters** (`f`) clears them: do
this first when something seems to be missing.

- **Active only** hides corrected and withdrawn records. Untick it to see the
  history.
- **Tags** takes one line: `stage:raw -qc:fail topic:*` means has `stage:raw`,
  has not `qc:fail`, has any `topic`.

The address in the browser holds the tab, the filters and the open record. Copy
it to a notebook or a message and it opens the same view.

## The quick look dialogs

A row opens a dialog with the record: a project, subject, session, event, file,
variable, protocol or breeder pair. **🔗 Link** (`c`) copies a link to it. In a
project's or subject's dialog, `o` opens its page.

- An event's dialog says when it happened and when it was recorded, by whom and
  under which login, and links the version that replaced it.
- A file's dialog has its *lineage*: *Upstream (inputs)* are the files it was made
  from, *Downstream (derived)* the files made from it.
- A variable's dialog lists its current values, with **CSV** to download them.
- *Record not found*: the link names a record this database does not have.

What the words mean: [Glossary](Glossary).

## The Colony tab

The IACUC protocols with their approved numbers, which animal is on which, the
breeder pairs and the litters. Tick **Full assignment log** for earlier and
withdrawn assignments. Click a protocol or pair for its details.

**Edit on the forms page →** and **Add litter →** go to the forms page, where the
records are changed: [The colony and protocols](Colony-and-Protocols).

## When the dashboard does not load

*Could not load data* means that the server could not read the database. Press
**Retry**. If it stays, tell the administrator and give them the line in red.
If only the charts in Summary figures are missing, your computer has no internet
access; everything else works.

More: [web/live/README.md](https://github.com/dstolz/CarasLabDB/blob/master/web/live/README.md).

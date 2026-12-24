# Needs attention and System status

Both are on the dashboard's Overview and are about the whole lab, whatever the
filters. `a` goes to **Needs attention** from anywhere on the dashboard.

## Needs attention

A list in four parts: weight, system, protocols, integrity. The card's edge is red
when something should be acted on, orange when it should be looked at, and green
when there is nothing.

## Weight

Live animals whose latest weight is at or below 80% of their baseline, lowest
first. Animals below 85% are folded under them. *Not judged* lists animals
without a weight, or whose weight cannot be compared, with the reason. The rule
is the forms page's: [What the colours mean](Baseline-Weight#what-the-colours-mean).

Animals whose newest entry is on a version of a form without a body-weight field
are listed too: a weight on that entry is not judged. Look at the entry, and mark
the field in a [new version](Form-Templates#change-a-form-during-a-project).

An animal stays listed until a newer weight, a new baseline or its endpoint is
recorded.

## Protocols

- A protocol that has expired, or expires within 60 days, with live animals on it.
- More animals of a species than approved, or no approved number recorded.

Whoever looks after the lab's protocols settles these:
[Colony and protocols](Colony-and-Protocols#protocols).

## Integrity findings

Records that contradict each other, and files that are missing or changed. Tell
the administrator if one is about your animal or your files; **list** and
**examples** show which. The administrator's page:
[The integrity report](Integrity-Report).

## System status

The tasks the server runs by itself.

| State | Meaning |
|---|---|
| *ok* | It ran in time and ended well |
| *failed* | Its last run ended with a problem; the summary says which |
| *overdue* | It ended well, but too long ago |
| *not reporting* | It left no readable result: not set up, or it could not write one |
| *off* | Switched off |
| *running* | A search is under way |
| *no search yet* | A listed NAS directory has not been searched so far |
| *warnings* | The integrity check found something to look at, and no error |

A failed task does not touch what you entered. What it can mean for you:

| Task | For a lab member | For the administrator |
|---|---|---|
| Database backup, Backup check, Backup check second copy, Restore drill, Base backup, WAL archive check, WAL archiving | Nothing to do | Act today: [Backups and restores](Backups-and-Restores). [The Backups page](Backups-and-Restores#the-backups-page) (`b`) shows what each reported |
| Forms CSV rebuild | A CSV file may lack a change made outside the forms page | [Scheduled tasks](Scheduled-Tasks) |
| NAS search run, NAS search monitor, and each directory | New recordings may not be registered yet | [Files on the NAS](Files-on-the-NAS#the-search) |
| File verification | A file is missing or changed; it may be yours | [Files on the NAS](Files-on-the-NAS#verification) |
| Integrity report | See above | [The integrity report](Integrity-Report) |
| Schema drift check | Nothing to do | [Scheduled tasks](Scheduled-Tasks#what-each-task-does) |
| Master log sync | Recent changes in the Google Sheet may not be here yet | [Reading a report](Master-Log-Sync#reading-a-report) |

If something stays red for more than a day, ask the administrator whether they
have seen it.

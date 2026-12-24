# Backups and restores

There are two kinds, and the lab uses both.

| Kind | Brings back | Procedure |
|---|---|---|
| Daily backup | The database as it was that night, on any server | [§4.1](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#41-backups) |
| Continuous archive with weekly base backups | The database at any moment, up to the last archived segment (a few minutes before a disk is lost, as the guide sets it) | [§4.5](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#45-continuous-archiving-and-base-backups-point-in-time-recovery) |

The files on the NAS are not in either. They are backed up as the NAS is.

## The Backups page

The dashboard has a page about the backups: press `b`, or follow **Backup
status →** on the Overview. The one line there, *Backups*, says what is in
order: when the last backup was taken and read back, when the second copy was
checked, when a restore was last tested, and that the changes since are being
archived. When something is not in order, the line names it.

The page shows, for each backup task, its state and what it reported:

| Section | Shows |
|---|---|
| *What was reported* | Each task's latest run: the set written and its size, the rows it holds, where the copy went, what the restore test compared |
| *Backup sets kept* | The nightly sets the server holds, and how long they are kept |
| *Point-in-time recovery* | The base backups, and how far back the archive reaches |
| *What these backups do not hold* | The files on the NAS, an entry still waiting in a browser, and what was entered after the moment restored to |
| *The tasks, as written* | The same lines as under *System status* |

A lab member has nothing to do here. An *ok* on every line means that what you
entered is in last night's backup and in the archive since. The states are
those of [System status](Needs-Attention-and-System-Status#system-status).

## Is the backup good

*Database backup*, *Backup check*, *Backup check, second copy* and *Restore
drill* are *ok* on the dashboard. The checks compare the newest backup with the
checksum written when it was taken and read it to its end, so *ok* means
unchanged and readable, not only present. The restore drill goes further: once
a week it restores the newest backup into a database of its own and compares
every table with what the backup said it held.

The backup folders hold password hashes and the server's private key. Only the
service account and administrators may read them.

## A copy the server cannot change

Everything the server writes, it can also spoil: a mistake, or a program that
encrypts what it reaches, would take the backups with the database. One copy
has to be out of the server's reach: snapshots of the share, or a folder on
another computer that pulls the backups. How:
[§4.1](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#41-backups).

The backup also refuses to throw old backups away when the database has fewer
records than the night before, which should never happen: the older backups
then stay until somebody has looked.

## Restore drills

A backup nobody has restored is a hope. The weekly drill shows that the backup
can be restored; it does not show that a person can do it. After setting up,
and every few months, restore one by hand into a new database and read the
report:
[§5](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#5-restore-runbook). The tool never overwrites a
database, so a drill cannot harm the real one.

## When something went wrong

| What happened | Follow |
|---|---|
| The database is damaged, or gone, and last night's state will do | [§5, Restore runbook](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#5-restore-runbook) |
| A mistake at a known time, or a lost disk | [§5.1, Point-in-time recovery](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#51-point-in-time-recovery) |
| The whole server is gone | [§5.2](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#52-the-server-is-gone) |
| One wrong entry or file record | No restore. [Correct or withdraw it](Correcting-and-Withdrawing) |

What was entered after the moment you go back to has to be entered again.

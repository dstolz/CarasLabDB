# Backups and restores

There are two kinds, and the lab uses both.

| Kind | Brings back | Procedure |
|---|---|---|
| Daily backup | The database as it was that night, on any server | [§4.1](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#41-backups) |
| Continuous archive with weekly base backups | The database at any moment, up to the last archived segment (a few minutes before a disk is lost, as the guide sets it) | [§4.5](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#45-continuous-archiving-and-base-backups-point-in-time-recovery) |

The files on the NAS are not in either. They are backed up as the NAS is.

## Is the backup good

*Database backup* and *Backup check* are *ok* on the dashboard. The check reads
the newest backup to its end, so *ok* means readable, not only present. Also look
from time to time whether the copy on another machine arrives.

The backup folders hold password hashes and the server's private key. Only the
service account and administrators may read them.

## Restore drills

A backup nobody has restored is a hope. After setting up, and every few months,
restore one into a new database and read the report:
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

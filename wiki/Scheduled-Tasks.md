# Scheduled tasks and the status check

## What each task does

| Task on the dashboard | How often | If it fails | Procedure |
|---|---|---|---|
| Database backup | daily | Yesterday's work exists once only | [§4.1](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#41-backups) |
| Backup check | daily | The newest backup is too old, changed, or cannot be read | [§4.1](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#41-backups) |
| Backup check, second copy | daily | The copy on other storage is too old, changed, or cannot be read | [§4.1](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#41-backups) |
| Restore drill | weekly | The newest backup did not restore to what it said it held | [§5](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#5-restore-runbook) |
| Base backup (point-in-time recovery) | weekly | Recovery to a moment starts from an older base | [§4.5](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#45-continuous-archiving-and-base-backups-point-in-time-recovery) |
| WAL archive check | every hour | The hours since the last backup may not be recoverable | [§4.5](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#45-continuous-archiving-and-base-backups-point-in-time-recovery) |
| File verification | weekly | A file is missing or changed, or could not be read | [§4.2](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#42-file-verification) |
| Integrity report | daily | Records contradict each other | [§4.3](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#43-integrity-report) |
| NAS search run | every 15 minutes | New recordings are not registered | [§4.4](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#44-searching-the-nas-for-new-files) |
| NAS search monitor | daily | A search failed in the last day, or a directory has not been searched in time | [§4.4](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#44-searching-the-nas-for-new-files) |
| Forms CSV rebuild | daily | CSV files may lack changes made outside the forms page | [§3.6](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#36-the-forms-server) |
| Schema drift check | daily | The database's structure or rights are not the repository's | [§4.7](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#47-schema-drift-check) |
| Master log sync | daily, during the transition only | See [its report](Master-Log-Sync#reading-a-report) | [§4.9](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#49-the-master-log-sync-during-the-transition) |

The times, and how to register them:
[§4](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#4-scheduled-jobs).

## When a task fails

1. Read its line under *System status* on the dashboard. The summary is the
   task's own. For a backup task, [the Backups page](Backups-and-Restores#the-backups-page)
   shows more.
2. Open its log on the server for the details; the section above says where it is.
3. Fix the cause and run the task once by hand. The dashboard reads the results
   every 5 minutes.

*overdue* and *not reporting* usually mean that the task did not run at all: look
in Task Scheduler.

## The status check

Task Scheduler tells nobody. `task_status.py check` does: it reads every task's
result once a day and, given an address, sends an e-mail when one is not ok. Once
a week it sends its report although nothing is wrong, so that a week without
that e-mail says the check itself has stopped. Run it on a second
computer, since a server that is off cannot report itself. A task the lab does
not run has to be left out of its list, and of the dashboard's:
[§4.8](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#48-somebody-is-told-when-a-job-fails).

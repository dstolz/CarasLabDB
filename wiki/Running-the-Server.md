# Running the server

For the person who owns the lab's database or looks after its computer. Each
page here is short and links to the section of the repository's documents that
holds the procedure. Follow the document, not this wiki, when you type commands.

## Which document to follow

| You want to | Read |
|---|---|
| install the server the lab uses (Windows 11) | [deployment-windows.md](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md) |
| install it on Linux, or on a Synology NAS | [deployment-linux.md](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-linux.md), [deployment-synology.md](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-synology.md) |
| tell IT what is needed | [deployment-requirements.md](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-requirements.md), and [For IT](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#9-for-it-mecm-managed-windows-11) |
| go live | [LAUNCH.md](https://github.com/dstolz/CarasLabDB/blob/master/LAUNCH.md), the checklist |
| try everything on your own computer first | [testing-locally.md](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/testing-locally.md) |
| understand the data model | [overview.md](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/overview.md), then [database-design.md](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/database-design.md) |
| upgrade the database's structure | [Upgrade runbook](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#6-upgrade-runbook-schema-migrations) |
| rename an animal | [Renaming a subject](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#7-renaming-a-subject-who-may-run-labfn_rename_subject) |
| see how large it will grow | [performance-estimates.md](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/performance-estimates.md) |

## What runs on the server

- PostgreSQL, with the database.
- The dashboard, which only reads: [§3](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#3-the-live-dashboard).
- The forms page, where each member signs in as themselves:
  [§3.6](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#36-the-forms-server).
- The [scheduled tasks](Scheduled-Tasks).

Members reach the two pages through the web server (IIS), which adds HTTPS.

## A weekly look

The daily status check tells you when a task fails. It cannot see everything, so
once a week:

1. Open the dashboard and the forms page from another computer: neither reports
   that it is down.
2. Read *Needs attention* on the dashboard's Overview.
3. Read the warnings of the [integrity report](Integrity-Report).
4. Look at the [held files](Files-on-the-NAS#held-files).

Every few months, do a [restore drill](Backups-and-Restores#restore-drills).

The reason for each: [§4.8](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#48-somebody-is-told-when-a-job-fails).

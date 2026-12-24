# CarasLabDB

The Caras Lab database records what happened in the lab: births, surgeries,
recordings, behavior sessions, weights, form entries, analyses. Each of these
is an event, and events are never edited or deleted: a mistake is corrected by
a new version, and the old one is kept. Files stay on the lab's network storage;
the database knows where each one is, its checksum and which event made it.
Everyone signs in with a login of their own, so every record says who made it.
You enter session data in the browser on the forms page, look at everything on
the dashboard, and use the MATLAB app or a script for the rest.

This wiki is a guide. The repository's own documents are the authority; where
the two differ, the repository is right
([`design_docs/overview.md`](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/overview.md) is the place to start,
[`design_docs/forms.md`](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/forms.md) the full description of the forms page).

## Choose your track

### I enter and look at data

You fill in a form after a session, look after the colony's records, or want to
know what the database holds about an animal. You need a browser and your
database login.

1. [Signing in and out](Signing-In)
2. [Entering a session](Entering-a-Session)
3. [Unsent entries and working offline](Unsent-Entries)
4. [Correcting and withdrawing an entry](Correcting-and-Withdrawing)
5. [Plotting a field over sessions](Plot-Over-Sessions)
6. [Baseline weight and the coloured card](Baseline-Weight)
7. [The colony and protocols](Colony-and-Protocols)
8. [Locked projects](Locked-Projects)
9. [Building a form template](Form-Templates)
10. [The CSV files](CSV-Files)
11. [The dashboard](Dashboard)
12. [Needs attention and System status](Needs-Attention-and-System-Status)
13. [Project and subject pages](Project-and-Subject-Pages)
14. [Server activity](Server-Activity)
15. [The master log during the transition](Master-Log-for-Members)
16. [Asking an AI agent](Asking-an-AI-Agent)
17. [Messages and what to do](Messages-and-What-to-Do)
18. [Keyboard shortcuts](Keyboard-Shortcuts)
19. [Glossary](Glossary)

### I run the server

You own the lab's database or administer its computer. You need to know which
document holds each procedure, what runs by itself, and what waits for you.

1. [Running the server](Running-the-Server)
2. [Lab members and logins](Members-and-Logins)
3. [Scheduled tasks and the status check](Scheduled-Tasks)
4. [Backups and restores](Backups-and-Restores)
5. [Files on the NAS](Files-on-the-NAS)
6. [The integrity report](Integrity-Report)
7. [The master log sync](Master-Log-Sync)

## Related wikis

| Repository | What it is | Wiki |
|---|---|---|
| CarasLabDB (this one) | The server: the database, the forms page, the dashboard, the tools that run on the server | this wiki |
| [CarasLabDB-client](https://github.com/dstolz/CarasLabDB-client) | The client that lab programs and scripts use, from MATLAB, Python and R: setting up a computer, the status light, records that wait | [CarasLabDB-client wiki](https://github.com/dstolz/CarasLabDB-client/wiki) |
| [CarasLabDB-app](https://github.com/dstolz/CarasLabDB-app) | The MATLAB desktop app for browsing and entering data | [CarasLabDB-app wiki](https://github.com/dstolz/CarasLabDB-app/wiki) |

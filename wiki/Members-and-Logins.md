# Lab members and logins

Everyone has a login of their own. The database stamps it on every record, so a
shared login makes the records' authorship worthless. The procedures are in
[deployment-windows.md §1.4](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#14-logins-lab-members-and-services-onboarding-offboarding).

## Add a lab member

Two steps, as the database administrator: create a login in the group `lab_rw`,
and a person whose `db_login` names it. Without the second, records have the login
but no name. Then give the member the addresses of the forms page and the
dashboard, and for the lab's programs
[Setting up a computer](https://github.com/dstolz/CarasLabDB-client/wiki/Setting-Up-a-Computer)
in the client's wiki.

To check: the member signs in on the forms page, and the header shows their name
with the login in brackets.

## Remove a lab member

Disable the login and mark the person inactive. Never drop the login: its name is
in everything the member recorded. It can be enabled again.

## Passwords

The forms page has no way to change a password. The administrator sets a new
one, or the member changes it with `psql`. Service accounts have their passwords
in a password file on the server:
[§3.2](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#32-credentials-for-the-service-account).

## Give a member one more right

- To rename animals: [§7](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#7-renaming-a-subject-who-may-run-labfn_rename_subject).
- To manage the list of NAS directories: [nas-import.md §3.3](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/nas-import.md#33-who-may-change-the-list).

Who is who among the logins, services included:
[§0.1](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#01-who-is-who).

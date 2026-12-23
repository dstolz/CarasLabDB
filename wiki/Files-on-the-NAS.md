# Files on the NAS

The data files stay on the NAS. The database holds each one's place, size and
checksum. Two tasks keep the two in step, and neither writes to the NAS.

## The search

A scheduled search looks for new files in the directories the administrator has
listed, and registers a recording once it has been seen unchanged long enough (a
day, unless set otherwise). So a new recording is not in the database at once,
and that is not a fault.

A second task checks the search once a day. It fails when a search of a
directory failed or could not reach it since about a day ago, also if a later
one went well, and when a directory has not been searched in time.
[What it says](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/nas-import.md#102-check)

- See the list on the dashboard under *System status*, *NAS search*, or in the
  MATLAB app with **Scan directories…**.
- Each directory is in one of three modes: `off`, `report` (looks and reports,
  registers nothing) and `register`. A new one starts in `report`. Read its
  report before switching it: what is registered cannot be taken back.
  [The three modes](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/nas-import.md#41-the-three-modes)
- Adding a directory: [§4](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/nas-import.md#4-the-list-of-directories). Setting up
  the search: [§3](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/nas-import.md#3-setting-up).

## Held files

The search never guesses. What it is unsure of is *held*, with a reason, until a
person resolves it. Nothing is lost: the file stays where it is.

| Common reason | What it means | Who does what |
|---|---|---|
| `unknown_subject` | The folder is not the id of an animal in the database | Add the animal (during the transition, in the [master log](Master-Log-for-Members)), or correct the folder's name |
| `unrecognised_name`, `unrecognised_folder` | The name is not one the search knows | The person who recorded it: rename it |
| `path_not_storable` | The name has a character the database does not take, such as `é` or `:` | The person who recorded it: rename it |
| `not_acquisition_output` | An extra file in a recording's folder | Nothing: the recording itself is registered |
| `would_correct`, `content_changed`, `late_recording` | Something registered earlier would have to change | The administrator: a reviewed plan |

Most holds end by themselves at the next search once the cause is gone.
Every reason and its remedy: [§7](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/nas-import.md#7-what-is-held-and-why). The
reviewed plan (`scan`, read it, `apply`):
[§10.3](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/nas-import.md#103-scan-and-apply). Reports:
[§9](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/nas-import.md#9-reading-the-results).

## Verification

A weekly task reads the registered files again and compares checksums.

| Result | Meaning | What to do |
|---|---|---|
| *ok* | There, with the same bytes | Nothing |
| *missing* | Not at its place | Find out whether it was moved, and record that in the MATLAB app |
| *mismatch* | Other bytes under the same name | Do not use it. Find who changed it; restore the original if there is one |
| *unverified* | Not checked yet | Wait for the next runs |

The dashboard's *Integrity* card counts them; click a number to list the files.
Reading everything takes several weekly runs. A file the task could not open is
only in its log: [§4.2](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#42-file-verification).

**Move or rename registered files only through the MATLAB app**, which records
the new place (a script can do the same through the client). A file moved by hand becomes *missing*.

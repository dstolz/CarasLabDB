# The CSV files

For every animal in every project, the server keeps one CSV file with all its
form entries. The administrator tells you where the folder is; inside it is a
folder per project with a file per animal, such as `SUBJ-ID-0123.csv`.

## What is in a file

One row per entry, in order of session time, and one column per field of any of
the animal's forms in that project. The first columns say which entry, form,
version, session, person and login it is, whether it was corrected, the note and
the tags. An empty cell means that the entry has no value there.

Values are exactly what was typed. Withdrawn entries are not in the file, and a
corrected one shows its current values.

## Use it safely

- **Do not edit the file, and do not keep it open.** It is rewritten after every
  change, usually within a second. Copy it first, then work on the copy.
- Open in Excel, a file is locked. Your entries are saved anyway, and the file
  is written once it is closed. The page says so when a file is waiting.
- A file somebody edited is not overwritten: it is renamed with `.edited-` and
  the time in its name, and a fresh one is written.
- The database is the record. If a file and the page disagree, the page is right.

Columns, names and rebuilding: [forms.md §6](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/forms.md#6-the-csv-files). A whole
project in one file: [Export a project](Project-and-Subject-Pages#export-a-project).

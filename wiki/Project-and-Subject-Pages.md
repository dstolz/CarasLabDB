# Project and subject pages

Every project and every animal has a page with all of its data in sections. Open
one with **Go to a subject or project…** (`g`), or by clicking its name. *On this
page* jumps to a section. The browser's Back button returns to where you were.
Of the filters only **Active only** applies here.

## The subject page

The top shows the animal, its projects, tags and key numbers. A coloured line
warns when its weight is low. Below:

- *Details*: the record, and its variables with every earlier value.
- *Protocols*: which protocol it is on and has been on.
- *Weight*: its weights, with the baseline as a line.
- *Variables over time*: [the plot](#variables-over-time).
- *Form entries*: one table per form, with every field.
- *Sessions*, *Events*, *Files*.

**Enter data →** opens the forms page.

## The project page

The project's own animals and all their data, and also animals of other projects
that have a form in this one, marked *via* the form. Sections: a weight alert
when there is one, *Subjects*, *Variables over time*, *Subject variables*, *Forms
in use*, *Sessions*, *Events*, *Files*, *About the project*. A padlock beside the
name means that the project is [locked](Locked-Projects); the line below says who
locked it, when and why.

## Variables over time

Draws one variable over an animal's sessions, events, form entries or files.
`p` goes to it.

- Choose the **Variable** and the horizontal axis: the number in time order, or
  **Date**.
- Every row counts, and one without a value is a gap.
- Two variables with the same label show their name too.
- On an animal's page, **All subjects** and **Mean of subjects** compare numbers
  with other animals of its project, and **Other projects too** with all.
- On a project's page every animal is drawn; **Highlight** picks one out.
- `←` and `→` read the values when the plot has the focus. **Values** lists
  them.

The mean is exact, and **n** says how many animals it is of. A plot with too many
rows is refused rather than drawn in part.

## Export a project

**Export data…** on a project's page or dialog, or **Export a project…** on the
Projects tab, opens *Export project data*. Everything is chosen at first; take
away what you do not want:

- **From** and **To**: days in your own time zone, both included. A session counts
  by its start, an event by when it happened, a file by the event that made it.
- **Subjects**, **Event types**, **File roles**, **Variables**: tick what you want.
  **All** and **None** act on the lines shown, so type in *Find…* first.
- **Tag filter**: for example `-qc:fail`, on the kind of record beside it.
- **Include corrected and withdrawn rows**: they are marked in the column `state`.
  Untick it, or leave them out when you count.
- **Tables**: which ones the file has.

The line at the bottom says how much is left. Then choose a format:

| Format | Gives |
|---|---|
| **Excel workbook (.xlsx)** | One sheet per table |
| **CSV files (.zip)** | One CSV per table, for MATLAB, R or Python |
| **One CSV file (.csv)** | All tables under each other |
| **PDF report** | A report to read. Choose *Save as PDF* in the print window |

The first table, *About*, says what was chosen and what the columns mean. Things
to know:

- Values are as stored. In Excel a measurement is therefore text, so that `70.10`
  stays `70.10`: convert the column to numbers before you calculate.
- Times are in UTC; the column beside them that ends in `_local` has your time.
- For a [locked](Locked-Projects) project, the export says who locked it, when and
  why. The lock columns of the project's table are empty when it is not locked.
- The PDF has no ids, checksums or logins. Take Excel or CSV for those.
- In a CSV a text that a spreadsheet would run as a formula gets one `'` in front.
- An event or file that names no animal belongs to no project and is not in it.

For an animal's form entries as one table, use its [CSV file](CSV-Files).

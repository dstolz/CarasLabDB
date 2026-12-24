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

On a project's page or dialog, *Export all data* has three buttons: **CSV** (one
file, with the tables under each other), **Excel** (one sheet per table) and
**PDF** (a page to print, or to save as PDF from the browser).

The export holds the history too: corrected and withdrawn rows are in it, with
their state in a column of their own. Leave those out when you count.

For an animal's form entries as one table, use its
[CSV file](CSV-Files). Values are as stored. In the CSV a text that a
spreadsheet would run as a formula gets one `'` in front.

# Plotting a field over sessions

Between the form and its entries, **Plot over sessions** (`Alt+P`) draws one
field over the animal's sessions. It reads the database, so it needs the server.

## Read the plot

- Choose the **Field**. Numbers are drawn as a line, choices and yes/no as dots.
  Texts, dates and times cannot be plotted, except a text that was a choice in an
  earlier version. Two fields with the same label show their variable's name.
- When a code of a choice has had two labels, its line shows both with their
  versions, and pointing at a dot says what it meant for that entry.
- The horizontal axis is the session number: the first, second, third entry on
  this form by session time, whatever the order they were typed in.
- A session without a value is a gap. The line is not drawn across it. Pointing
  at it says when the entry's version did not have the field, and pointing at a
  value when it was filled in later.
- Corrected entries show their current value; withdrawn ones are left out.
- Point at the plot to read a session, or use `←` `→` `Home` `End` when the plot
  has the focus. **Values** under it lists every number drawn.

## Compare with other subjects

For a number field, **All subjects** draws the other animals on the same
template in grey, and **Mean of subjects** the mean at each session number, with
**n**, the number of animals in it. Watch n: it falls as animals run out of
sessions. **Other projects too** appears when the template is used in more than
one project.

A plot of more than 20 000 entries is refused rather than drawn in part.

To plot other things than form fields, or whole projects, use
[Variables over time](Project-and-Subject-Pages#variables-over-time) on the
dashboard. More: [forms.md §2.1](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/forms.md#21-plotting-a-field-over-sessions).

# Correcting and withdrawing an entry

Under the form, **Entries on this form** lists the animal's entries on it,
newest first. The list shows the first four fields of the form, the tags and the
note; press **Correct** to see all values. It lists the newest 500 at most.

Nothing is ever erased: every version, note and reason stays in the database.

| You want to | Press |
|---|---|
| change a value, the session time or the label | **Correct** |
| change only the note | **Note** |
| change only the tags | **Tags** |
| see earlier notes | **history** |
| remove an entry made by mistake | **Withdraw** |

All of these need the server, except changing a note, which is kept and sent
later like an entry.

## Correct an entry

**Correct** puts the entry back into the form. Change what is wrong and press
**Save correction (Ctrl+S)**. The new version replaces the old one in the list
and in the CSV file, and the list marks it *corrected*. **Cancel correction**
leaves the entry as it was.

A correction keeps the version of the form the entry was made on, also when the
animal has moved to a newer one.

## Change the note or the tags

**Note** (`Ctrl+E` on a row) and **Tags** change only that, without a new version
of the entry. Tags that belong to the form itself stay.

## Withdraw an entry

Use **Withdraw** for an entry that should not exist: made twice, or on the wrong
animal. Give the reason. The entry leaves the list and the CSV file.

A withdrawn entry does not come back. If it should stand after all, enter the
session again. To change a value, correct the entry instead.

## When somebody changed it too

If another person changed the same note or tags after your page read them,
nothing of yours is written and the page shows both.

- For a note: **Replace it with mine** or **Keep the note as it is now**.
- For tags: **Replace them with mine** or **Keep the tags as they are now**.
- For a correction: save your values and keep the other person's note or tags,
  or save with yours.
- **Decide later** leaves your change on the Unsent tab, marked refused.

An entry that was corrected or withdrawn meanwhile takes no change from you: the
list is read again, and you start from what it shows.

More: [forms.md §2](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/forms.md#2-filling-in-a-form).

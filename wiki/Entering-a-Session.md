# Entering a session

On **Enter data** you fill in one form for one session of one animal. **Help**
at the top of the page (`F1`) opens the page of this wiki for what is on the
screen.

## Choose the subject

Click the **Subject** box (`Ctrl+K`), type part of the id, such as `0123`, and
choose the animal with the arrow keys and `Enter`. Its card shows the species,
sex and project, its baseline and latest weight, and its forms.

*No subject matches.* means that the animal is not in the database yet. The
[Colony page](Colony-and-Protocols#pups) says how pups get in, and the
[master log page](Master-Log-for-Members) what happens during the transition.

A red line *This subject has an endpoint event* means the animal's life has
ended in the records: check that you have the right one.

## Choose or add a form

The page opens the form you used last for this animal, or its only one. For
another, press **Fill in** on its card.

To give the animal a form it does not have, choose it under
**Add a form from a template…**, check the project (the animal's own is chosen
already) and the version (the one most of the project uses), and press **Add**. If no template fits, somebody builds one:
[Form templates](Form-Templates).

- **Retire** puts a form away for this animal; **Use again** brings it back.
  Its entries stay.
- **Use v2** (or another number) appears when the template has a newer version,
  and **Version…** lets you choose any:
  [Versions and subjects](Form-Templates#versions-and-subjects).

## Session time and label

**Session date and time** starts at now. Change it if you are entering an
earlier session. **Session label** follows the time until you type your own.

Twice a year the clocks change. A time that happens twice that night is asked
about, and one that is skipped is refused; the page never chooses for you.

## Fields

Required fields have a `*`. Values are kept exactly as you type them, so numbers
have to be written plainly:

| Accepted | Refused |
|---|---|
| `12`, `-3`, `0.25`, `52.40` | `1e3`, `.5`, `+1`, `007`, `1,5` |

A text, a note or a label cannot start with `=` or `@`, or with `+` or `-`
unless it is a plain number, because a spreadsheet would run it as a formula.
The reason is shown beside the field; nothing you type is changed for you. All
rules: [forms.md §5](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/forms.md#5-values-are-kept-exactly-as-typed).

## Tags on an entry

Tags mark what was particular about a session, for example `hardware_issue`.
Click the **Tags** box and choose from the list. The outlined tags are the
form's own and stay. You can only choose tags that exist; a new one is added on
the Templates tab ([Tags for entries](Form-Templates#tags-for-entries)).

## Note

One free text per entry. You can change it later without correcting the entry.

## Save the entry

Press **Save (Ctrl+S)**. *Saved.* means the entry is in the database. You need not
wait for the answer: go on to the next animal, and the page says what became of
the entry, with the animal's name.

- *Kept in this browser*: the server did not answer. The entry is safe and is
  sent later: [Unsent entries](Unsent-Entries).
- *Not saved*: the database refused it and says why. Correct the form and save
  again. If the animal's form was moved to another version while you typed, you
  choose which one to save it on:
  [An entry made on another version](Unsent-Entries#an-entry-made-on-another-version).

Pressing Save twice makes one entry. Saving a form with nothing in it is asked
about first. **Clear** empties the form.

## Leave a form

If you typed something and go elsewhere (another animal, another form, signing
out), the page asks *Discard what you typed?* **Stay on the form** keeps it,
**Discard it** goes on. Changing the tab at the top asks nothing: the form
stays as it is.

Next: [correct or withdraw an entry](Correcting-and-Withdrawing). The full
description: [forms.md §2](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/forms.md#2-filling-in-a-form).

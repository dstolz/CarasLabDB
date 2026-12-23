# Building a form template

A template is a form's design. The **Templates** tab lists them and needs the
server. Any lab member can build one.

## Build a template

Press **New template**, or **Copy** on one that is close to what you need.

1. Give it a name (lower-case words, such as `daily check`; it never changes) and
   a label, which is what people see.
2. *Top of the form* is what the person sees first: species, age, latest weight,
   the previous entry. Add with **+ Info item** and **+ Variable**.
3. Add fields with **+ Field** and group them with **+ Section**.
   **+ Instruction** adds text to read.
4. For each field choose how it is entered (number, text, choice, yes/no, date…)
   and the variable it is stored under. Order is the order people fill in.
5. *Checks* lists what is still wrong. *Preview* shows the form.

**Choosing the variable matters.** Type a few letters to see the ones that
exist. Use an existing one for the same measurement in the same units, so that
values can be compared across forms; use a new name for anything else. Once
published, a variable's units and kind cannot change; for another unit, use a new
variable. A variable that a form in use has a field for cannot be retired.

Tick **Body weight (compared with the baseline)** on the one field that is the
animal's weight, in `g`: it colours the animal's card.

## Format text and add links

Instructions, headings and help texts take Markdown. *Preview* shows the result.

- `**bold**`, `*italic*`, and `` `code` `` for text that must stay as typed.
- `[weighing SOP](https://example.org/sop)` is a link; an address alone becomes
  one too. Links start with `https://` or `http://` and open in a new tab.
- In an instruction also `# heading`, `- item` and `1. item`, one to a line.

Tables and images are not supported.
All the rules: [forms.md §3](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/forms.md#3-building-a-template).

## Publish a version

**Publish (Ctrl+S)** stores version 1, or the next version of a template you
opened with **Edit**. A published version never changes. Write in *Version note*
what you changed.

While you edit, *Checks* lists what differs from the version you opened, under
*Changes from v1* (that version's number). Read it before you publish. Two
changes are asked about first, because they change what older data mean or take a
warning away: a code of a choice that gets another label, and a form whose
**Body weight (compared with the baseline)** field goes. **Go back to the
template** publishes nothing; **Publish it as it is** goes on.

Publishing without a change in the fields stores no version. A changed label or
description is saved all the same, and a version note is then not kept.

*The template was changed meanwhile*: somebody else published after you opened
the template. Nothing was published and your draft is still there. The dialog
shows what the other version changed. **Go on from version 2** (the newest
number) keeps your draft and compares it with that version, so that you can put
back what should stay; **Open version 2 instead** drops your draft.

If you changed a template and go elsewhere before publishing (another template,
closing it, signing out, reloading), the page asks *Discard what you typed?*
**Stay on the template** keeps it, **Discard it** goes on. Changing the tab at
the top asks nothing: the template stays as it is.

## Versions and subjects

Publishing does not move anyone. Each animal's form keeps its version until you
move it, and entries keep the version they were made on. A template is shared by
all projects: another project's animals are offered the new version too.

- One animal: on its card, **Use v2** (the newest number) or **Version…** (any
  version, an earlier one too). The dialog shows what changes for the next
  entries.
- Several animals: [Who is on which version](#who-is-on-which-version).
- An animal added later: next to **Add** you choose the version. The one most of
  the project's animals use is chosen already.

**Versions** beside a template lists its versions with their notes. **Show**
opens the form as it was, and **What changed** the difference from the one before.

## Who is on which version

After publishing, and under **Versions** at any time, *Versions in use* lists
every animal with this form, by project, with its version and its entries.

1. Tick the animals. A project's box ticks all of its forms in use.
2. Choose the version, an earlier one if you want to go back.
3. Press **Move…**, read what changes, and confirm with **Move**.

All ticked animals are moved, or none: if somebody moved one of them meanwhile,
the page says which, reads the list again and keeps your ticks. A move changes no
entry.

## Change a form during a project

1. Decide whether it is the same measurement. If it is, keep the
   variable. If it has another unit, or means something else, use a new variable.

   | You change | Earlier values | CSV file and plot |
   |---|---|---|
   | a label | stay | the same column and field |
   | the variable of a field | stay under the old name | two columns, two fields |
   | a new field | the earlier entries were not asked | a new column, empty for them |
   | a removed field | stay | the column stays |
   | an option added or removed | stay | the same column |
   | the label of an existing code | stay, and now read differently | one column with two meanings: use a new code |
   | required, minimum, maximum | stay | nothing |
   | the body-weight mark removed | stay | weights are no longer compared with the baseline |
   | the tags on every entry | stay as they are | later entries have the new ones |

2. If another project uses the template and should not follow, press **Copy**
   and change the copy.
3. Ask everybody to save, and to check that **Unsent** shows zero.
4. Edit, read the changes, write the version note, publish.
5. Move the animals between two sessions, not during one.
6. Go on. In the list, *not on v1* means that the entry's version did not have
   the field; an empty cell means that it was left blank.
7. You know a new field's value for an old session?
   [Fields added since](Correcting-and-Withdrawing#fields-added-since).
8. An entry was refused after the move?
   [An entry made on another version](Unsent-Entries#an-entry-made-on-another-version).
9. To undo it, move the animals back, or publish the old fields again. Entries
   made meanwhile keep their version.

## Tags for entries

*Tags on every entry* in the builder puts tags on each entry made on the
template. The *Tags* card under the list of templates adds a tag that people can
choose while filling in: type it and press **Add tag**. Tags are lower case,
without spaces, such as `baseline_training`. Retiring a tag is done outside this
page ([tagging.md](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/tagging.md#3-namespaces-and-policy-flags)).

## Retire a template

**Retire** takes a template off the list people choose from; **Use again** brings
it back. Nothing is deleted.

More: [forms.md §3](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/forms.md#3-building-a-template).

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
   **+ Instruction** adds a paragraph to read.
4. For each field choose how it is entered (number, text, choice, yes/no, date…)
   and the variable it is stored under. Order is the order people fill in.
5. *Checks* lists what is still wrong. *Preview* shows the form.

**Choosing the variable matters.** Type a few letters to see the ones that
exist. Use an existing one for the same measurement in the same units, so that
values can be compared across forms; use a new name for anything else. Once
published, a variable's units and kind cannot change.

Tick **Body weight (compared with the baseline)** on the one field that is the
animal's weight, in `g`: it colours the animal's card.

## Publish a version

**Publish (Ctrl+S)** stores version 1, or the next version of a template you
opened with **Edit**. A published version never changes. Publishing without a
change stores nothing. Write in *Version note* what you changed.

If you changed a template and go elsewhere before publishing (another template,
closing it, signing out, reloading), the page asks *Discard what you typed?*
**Stay on the template** keeps it, **Discard it** goes on. Changing the tab at
the top asks nothing: the template stays as it is.

## Versions and subjects

Publishing does not move anyone. Each animal's form keeps the version it was
added with, and entries keep the version they were made on.

On the animal's card, **Use v2** (the newest number) makes new entries for that
animal, on that form, use the newest version. You do this animal by animal. A
form added to an animal after publishing starts on the newest version. Adding one
the animal already has brings that one back, on the version it was on.

- A field you removed stays in the entries that have it, and in the CSV file as
  a column. A field you added is empty in the earlier entries.
- An entry made offline on the old version, and sent after the animal was moved,
  is refused. Enter it again on the current version.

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

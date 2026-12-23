# The master log during the transition

The lab has kept its colony in a Google Sheet, the master log. In the end the
database is the only place. Until the lab's owner announces the change-over,
the Sheet is copied into the database once a day.

## Where to enter what

| Until the change-over | Enter it in |
|---|---|
| Animals, litters, breeder pairs, deaths, protocols, experiments, and their notes | **the Google Sheet only** |
| Sessions, weights, form entries, tags, files | the database only (forms page, app, the rig's programs) |
| Approved numbers of animals per protocol | the database: the Sheet has no place for them |

So leave the **Colony** tab of the forms page for looking things up. It does not
stop you from changing a litter there, but the database then differs from the
Sheet, and somebody has to settle it by hand.

## What to expect

- A change in the Sheet is in the database after the next daily copy, not at
  once. A new animal can only get form entries after that.
- A date must be a real date with its year. A mistyped litter id shows up as an
  error in the animal's date of birth: correct the litter id, not the date.
- Never reuse or renumber an id, and do not move or rename columns: the copy
  stops rather than guess.
- Clearing a cell or deleting a row in the Sheet removes nothing from the
  database. Tell the administrator about an animal or a death entered by
  mistake.

## After the change-over

The Sheet can only be viewed, and colony facts are entered on the
[Colony tab](Colony-and-Protocols) or in the app.

For the owner: [The master log sync](Master-Log-Sync). The full rules:
[master-log-sync.md](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/master-log-sync.md).

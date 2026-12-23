# The colony and protocols

The **Colony** tab of the forms page (`Alt+4`) lists and changes the IACUC
protocols, which animal is on which, the breeder pairs and the litters. The
dashboard's Colony tab shows the same records and changes nothing.

> **While the lab still keeps its master log in the Google Sheet, colony facts
> are entered there and not here.** The tab then says so at its top, "Colony
> records are entered in the master log until cut-over; this page shows what was
> copied from it. Approved numbers are entered here.", and offers only
> **Reload** and **Approved numbers…**; the database refuses any other colony
> change with the same reason, whichever program sends it. See
> [The master log during the transition](Master-Log-for-Members).

It needs the server: a change is written at once, under your login, or not at
all. Dates are chosen or written `YYYY-MM-DD`. A field left empty means *not
recorded*; never make up a date.

## Protocols

**Add protocol…** and **Edit…** hold the code, title, description and dates. The
expiry date is the last day the protocol is in force. A code cannot be changed
later. *expired* is worked out by the database, by the lab's calendar.

## Approved numbers

**Approved numbers…** on a protocol's row sets how many animals of a species the
approval letter allows. A number is never removed; one no longer allowed is set
to 0. *over by 2* means that two animals more than approved have been assigned.

## Animals on protocols

- **Assign a protocol…** puts an animal on a protocol.
- **Move…**, on an animal's row, puts it on another. The earlier assignment stays in the history.
- **Withdraw…** is only for an assignment entered in error. Give the reason; the
  assignment before it counts again.
- **Full assignment log** shows earlier and withdrawn assignments too.

The database refuses the protocol an animal is on already, and a date before the
current assignment's.

## Breeder pairs

**Add pair…** needs a pair code; the dam and sire are subjects. To retire a pair,
press **Edit…** and give it a date in *Retired on*.

## Litters

**Add litter…**, on the Litters card or on a pair's row, opens the litter with a
suggested id and number. They are suggestions: change them if the breeding
record says otherwise. The number of pups is what the breeding record counts, and
the wean date is the planned one, not a wean that happened.

## Pups

Register pups with the litter (*How many to register*) or later with
**Add pups…** on its row, for example at weaning. Each pup becomes a subject
with its birth, on the litter's date and of the pair's dam and sire.

- Ids are assigned, not typed: the next ones after the highest `SUBJ-ID-` number
  in use. They are shown before you save.
- If somebody took those ids meanwhile, nothing is written and the rows get the
  next free ones. Look at them and save again.
- Choose the pups' project. A litter without a date of birth cannot have pups
  registered: edit the litter first.

## When a record changed meanwhile

If somebody changed the record after your page read it, nothing is written and
the page reads the colony again. Close the dialog, open the record anew, and
make your change on what it says now.

More: [forms.md §2.4](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/forms.md#24-the-colony).

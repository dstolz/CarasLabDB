# Baseline weight and the coloured card

## Set the baseline weight

An animal's card on **Enter data** shows its baseline weight. **Set…** (or
**Change…**) opens a dialog with the current value, the latest weight and every
earlier baseline. Type the new one in grams, add a note saying why, and press
**Set baseline**.

- It counts from now on and for every form and project of the animal. Earlier
  baselines and entries are not changed.
- If somebody else set it while your dialog was open, nothing is saved and the
  dialog shows the new value. Decide again.
- It needs the server. It cannot be cleared on this page.

## What the colours mean

The card compares the animal's latest weight with its current baseline.

| Card | Latest weight |
|---|---|
| no colour | 85% of the baseline or more, or not compared |
| orange | below 85% |
| red | 80% or lower |

The latest weight is the newest by session time, from the husbandry records or
from a form's body-weight field. While you type a weight, the card already
shows it as *Weight being entered (not saved)*. The comparison is exact: 80%
exactly is red, 85% exactly is not coloured.

If the newest entry was made on a version of a form that no longer has a
body-weight field, the card says so: the weight it shows is an older one, and a
weight on that entry is not compared.

*not compared:* gives the reason: no baseline is set, or one of the two is not in
grams. A baseline without units is taken as grams, and the card says so.

A red or orange card is information, not a procedure. What to do for the animal
is in your protocol. Red animals are also listed on the dashboard:
[Needs attention](Needs-Attention-and-System-Status#weight).

More: [forms.md §2.3](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/forms.md#23-baseline-weight).

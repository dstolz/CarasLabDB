# The master log sync

For the owner, during the transition. Once a day `sync_master_log.py` copies the
colony from the Google Sheet into the database, one way. It never writes to the
Sheet, never deletes anything, and never overwrites a value somebody else
entered. What to tell the members:
[The master log during the transition](Master-Log-for-Members).

What it copies, column by column, the lists of viruses and rigs among it, is in
[§7](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/master-log-sync.md#7-how-each-column-is-taken).

## Before the first run

1. Settle the [open decisions](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/master-log-sync.md#9-open-decisions-of-the-owners):
   some are hard to change once values are stored.
2. Make the Sheet ready: [§2](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/master-log-sync.md#2-what-the-sheet-must-look-like).
   The id columns must be typed values, not formulas.
3. Set up the access and the login: [§3](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/master-log-sync.md#3-setting-it-up).
4. Run `check` by hand: it writes nothing, and when it cannot read the Sheet it
   says what is wrong and what to do:
   [§3.6](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/master-log-sync.md#36-first-connection).
5. Run it on a restored copy of the database first:
   [§3.3](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/master-log-sync.md#33-the-first-run).

## Reading a report

| Heading | What to do |
|---|---|
| `refused` | Correct the cell in the Sheet |
| `held` | Correct the Sheet, or decide |
| `reported` | The two differ and the tool may not choose: make them agree |
| `waits` | Nothing: it comes in when what it needs does |
| `added`, `changed`, `note` | Nothing |

The task shows *failed* every day until the last item is settled. That is
intended. When nothing at all was written, the report says what about the Sheet
stopped it. Meanings: [§4](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/master-log-sync.md#4-reading-a-report); how each kind
of difference is treated: [§5](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/master-log-sync.md#5-what-a-sync-does-with-a-difference).

The snapshots and reports hold people's names and every note of the log. They
stay on the server. Snapshots not read for 90 days are removed by the tool.

## The cut-over

The day the Sheet stops being the lab's record. In short: settle every item, make
the Sheet view-only, sync once more, compare the two cell by cell, sign it off,
remove the task, and tell everyone that the colony is entered in the database
from now on. Follow [§8](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/master-log-sync.md#8-the-cut-over) step by step.

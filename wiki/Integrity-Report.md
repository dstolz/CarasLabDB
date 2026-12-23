# The integrity report

Once a day the server looks for records that contradict each other. An *error*
has to be dealt with and makes the task fail. A *warning* asks somebody to look,
and does not.

## Where to read it

- On the dashboard, the *Integrity* card on the Overview: open a line for
  examples. *Needs attention* lists the same checks.
- On the server, in the task's log:
  [deployment-windows.md §4.3](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/deployment-windows.md#43-integrity-report).

## The findings you will meet

| Check | What to do |
|---|---|
| `artifact_verification_failed` | A file is missing or changed: [Verification](Files-on-the-NAS#verification) |
| `subject_protocol_expired` | A live animal is on an expired protocol: [assign it another](Colony-and-Protocols#animals-on-protocols), or record its endpoint |
| `protocol_limit_exceeded` | More animals than approved: check the assignments and the approved number. As a warning: no number is recorded, so [enter it](Colony-and-Protocols#approved-numbers) |
| `artifact_never_verified` | Files not checked yet. It goes away with the weekly runs |
| `birth_parents_disagree_with_litter` | A birth and its litter's pair name different parents: decide which is right |
| `observation_invalid` | A form entry was changed outside the forms page: [correct it](Correcting-and-Withdrawing#correct-an-entry) |
| `form_variable_retired` | A form in use stores a field under a variable that has been retired, so entries with that field are refused: bring the variable back into use, or [publish a version without the field](Form-Templates#versions-and-subjects) and move the subjects to it |

All checks, with their meaning:
[database-design.md §4.2](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/database-design.md#42-integrity-report).

A finding is never repaired by deleting something. Records are corrected or
withdrawn, and the history stays.

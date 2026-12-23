"""The parts of ``tools/sync_master_log.py`` (design_docs/master-log-sync.md).

=============  ==========================================================================
``google``     the one read of the spreadsheet: a service account's token, one GET
``snapshot``   what was read, saved before anything is judged, and its cells
``log``        what the tabs must look like, the exact conversions, the preconditions
``database``   every statement the tool sends
``engine``     what a sync adds, changes, holds and reports (``sync`` and ``check``)
``verify``     the reconciliation, cell by cell in both directions
``report``     the CSV and text reports
=============  ==========================================================================

``snapshot``, ``log`` and ``report`` need the standard library only; ``google``
needs ``cryptography`` (imported when the live Sheet is read), ``database``
psycopg.
"""

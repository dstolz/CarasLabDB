"""Read tools for the breeding colony: breeder pairs and their litters.

Only the per-tool docstrings reach the calling LLM, so the envelope and
None-filter notes are repeated in each one rather than stated once here.
"""

from .. import db
from . import READ_ONLY, OptText


def register(app):
    @app.tool(annotations=READ_ONLY)
    def get_breeder_pairs(
        pair_code: OptText = None,
        subject_id: OptText = None,
        limit: int = db.DEFAULT_LIMIT,
    ) -> dict:
        """List the colony's breeder pairs (lab.breeder_pair), ordered by pair_code.

        Each row: pair_code (the lab's code for the pair, e.g. "A" .. "FF"),
        dam_subject_id and sire_subject_id (the breeders, which are subjects
        -- see get_subjects; either may be null when it is not recorded),
        arrived_on, retired_on (dates; null when not recorded), notes,
        created_at, created_by (the person named as creator), created_login
        (the database login that added it). The pairs are records the lab
        edits in place: a pair's dam or sire is the one recorded now.

        subject_id keeps the pairs whose dam OR sire is that subject
        ("which pair is BF-3 in?"); pair_code is matched exactly, case
        included. A filter left out (or null) is not applied -- it never
        means "IS NULL". The litters of a pair: get_litters(pair_code=...).

        Returns {"row_count", "limit", "truncated", "rows"}; `truncated` true
        means more rows matched than were returned (raise `limit`, max 1000).
        """
        clauses, params = [], []
        if subject_id is not None:
            clauses.append("(dam_subject_id = %s OR sire_subject_id = %s)")
            params.extend([subject_id, subject_id])
        if pair_code is not None:
            clauses.append("pair_code = %s")
            params.append(pair_code)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        sql = (f"SELECT * FROM lab.breeder_pair{where} "
               f"ORDER BY {db.DEFAULT_ORDER_BY['lab.breeder_pair']}")
        return db.fetch_limited(sql, params, limit=limit)

    @app.tool(annotations=READ_ONLY)
    def get_litters(
        litter_id: OptText = None,
        pair_code: OptText = None,
        limit: int = db.DEFAULT_LIMIT,
    ) -> dict:
        """List litters (lab.litter), ordered by pair_code, litter_number, litter_id.

        Each row: litter_id (e.g. "LITTER-ID-7"), pair_code (see
        get_breeder_pairs), litter_number (the pair's 1st, 2nd, ... litter),
        born_on, n_pups, scheduled_wean_on, claimed_by (a person_id),
        notes, created_at, created_by (the person named as creator),
        created_login (the database login that added it). Rows with no
        pair_code or litter_number sort after the others.

        n_pups is the pup count the breeding record gives, kept as the
        record has it: it can be smaller than the number of animals whose
        birth event names the litter, and it is not derived from them.
        scheduled_wean_on is the date the record plans for weaning, not a
        wean that happened. An animal's litter is in its birth event:
        get_event_detail on the birth (detail litter_id).

        litter_id and pair_code are matched exactly, case included. A filter
        left out (or null) is not applied -- it never means "IS NULL".

        Returns {"row_count", "limit", "truncated", "rows"}; `truncated` true
        means more rows matched than were returned (raise `limit`, max 1000).
        """
        return db.select_from("lab.litter", {"litter_id": litter_id, "pair_code": pair_code},
                              limit=limit)

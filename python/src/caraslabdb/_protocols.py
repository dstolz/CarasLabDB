"""The breeding colony and the IACUC protocols: pairs, litters, protocols and the protocol log."""

from __future__ import annotations

from typing import Any

from . import _values as V
from ._errors import CarasLabDBError
from ._rows import Rows


def _attributes(value: Any) -> Any:
    """attributes= of an assignment: None, a dict, or JsonText (sent as written)."""
    if not V.is_provided(value):
        return None
    if isinstance(value, (dict, V.JsonText)):
        return value
    raise V.invalid("attributes must be a dict or JsonText (a JSON object), "
                    f"not a {type(value).__name__}.")


class Protocols:
    """Mixin: lab.breeder_pair, lab.litter, lab.protocol and lab.protocol_assignment."""

    def get_breeder_pairs(self, *, pair_code: str | None = None,
                          subject_id: str | None = None) -> Rows:
        """The breeder pairs (lab.breeder_pair), ordered by pair_code.

        subject_id keeps the pairs whose dam or sire that subject is. A
        filter left out (None) is not applied.
        """
        where = []
        subject_id = V.as_text(subject_id, "subject_id")
        if subject_id is not None:
            where.append(("(dam_subject_id = %s OR sire_subject_id = %s)", [subject_id, subject_id]))
        return self._select_from("breeder_pair", {"pair_code": V.as_text(pair_code, "pair_code")},
                                 order_by="pair_code", where=where)

    def get_litters(self, *, litter_id: str | None = None, pair_code: str | None = None) -> Rows:
        """The litters (lab.litter), ordered by pair_code, litter_number, litter_id.

        n_pups is the count the breeding record gives, which can be fewer
        than the animals filed under the litter; scheduled_wean_on is the
        date the record plans, not a wean that happened.
        """
        return self._select_from(
            "litter", {"litter_id": V.as_text(litter_id, "litter_id"),
                       "pair_code": V.as_text(pair_code, "pair_code")},
            order_by="pair_code, litter_number, litter_id")

    def get_protocols(self, *, code: str | None = None) -> Rows:
        """The IACUC protocols (lab.protocol), ordered by code.

        Each row has is_expired as well, the database's answer at its now()
        (lab.fn_protocol_expired: in force through expires_on, by the
        calendar date in America/New_York; None when expires_on is not
        recorded). The approved numbers per species are in get_protocol_usage.
        """
        clause, params = self._where({"code": V.as_text(code, "code")})
        return self._fetch(
            f"SELECT p.*, {self._t('fn_protocol_expired')}(p.expires_on) AS is_expired "
            f"FROM {self._t('protocol')} p{clause} ORDER BY p.code", params)

    def assign_protocol(self, subject_id: str, protocol_code: str, *, assigned_on: Any = None,
                        note: str | None = None, attributes: Any = None,
                        assigned_by: str | None = None) -> int:
        """Put a subject on an IACUC protocol; returns the assignment_id.

        Appends a row to the protocol log through lab.fn_assign_protocol.
        The subject's protocol now is its latest assignment that has not
        been withdrawn; the earlier ones stay as its history.

        assigned_on is the date the animal went onto the protocol, as the
        record says (a date, or text written YYYY-MM-DD); leave it out when
        the record gives none, and it is stored as not recorded (NULL),
        never as a date made up. attributes (a dict or JsonText) says where
        the row came from. assigned_by defaults to the current person.

        The database refuses an unknown subject or protocol, the protocol
        the subject is on now (to correct that assignment, withdraw it and
        assign again), and a date earlier than the current assignment's.
        It does not refuse a protocol that has expired or that would go over
        its approved number: check_integrity reports those.
        """
        subject_id = V.as_text(subject_id, "subject_id")
        protocol_code = V.as_text(protocol_code, "protocol_code")
        if subject_id is None or protocol_code is None:
            raise V.invalid("subject_id and protocol_code are required.")
        attributes_placeholder, attributes_params = V.bind(_attributes(attributes), "attributes")
        return self._fetch(
            f"SELECT {self._t('fn_assign_protocol')}(%s, %s, %s::date, %s, "
            f"{attributes_placeholder}, %s::uuid) AS assignment_id",
            [subject_id, protocol_code, V.as_date(assigned_on, "assigned_on"),
             V.as_text(note, "note"), *attributes_params,
             self._by(assigned_by, "assigned_by")])[0]["assignment_id"]

    def withdraw_protocol_assignment(self, assignment_id: int, reason: str, *,
                                     withdrawn_by: str | None = None) -> int:
        """Withdraw a protocol assignment entered in error; returns the withdrawal_id.

        Writes a lab.protocol_assignment_withdrawal row through
        lab.fn_withdraw_protocol_assignment. The assignment stays in the log
        (get_protocol_assignments(current_only=False) shows it with
        is_withdrawn), but it is no longer the subject's protocol now and no
        longer counted against the protocol's approved number; withdrawing a
        subject's latest assignment makes the one before it current again.
        reason is required. An assignment is withdrawn once, for good: to
        put the subject back on the protocol, assign it again.
        withdrawn_by defaults to the current person.
        """
        if not isinstance(reason, str) or not reason.strip():
            raise CarasLabDBError(
                "reasonRequired",
                "A reason is required to withdraw a protocol assignment: say why it was "
                "entered in error.")
        assignment_id = V.as_integer(assignment_id, "assignment_id")
        if assignment_id is None:
            raise V.invalid("assignment_id is required.")
        return self._fetch(
            f"SELECT {self._t('fn_withdraw_protocol_assignment')}(%s::bigint, %s, %s::uuid) "
            "AS withdrawal_id",
            [assignment_id, reason, self._by(withdrawn_by, "withdrawn_by")])[0]["withdrawal_id"]

    def get_protocol_assignments(self, *, subject_id: str | None = None,
                                 protocol_code: str | None = None,
                                 current_only: bool = True) -> Rows:
        """Which protocol each subject is on, or the whole protocol log.

        With current_only=True (the default) reads
        lab.protocol_assignment_current: one row per subject, its protocol
        now (its latest assignment, in the order the database took them,
        that has not been withdrawn). protocol_code then gives the subjects
        on that protocol now. With current_only=False reads
        lab.protocol_assignment_history: every assignment, withdrawn ones
        included, with is_withdrawn, is_current and the withdrawal (reason,
        who, when). assigned_on is None where the record gives no date.
        Ordered by subject_id, assignment_id.
        """
        table = ("protocol_assignment_current" if V.flag_or(current_only, True)
                 else "protocol_assignment_history")
        return self._select_from(
            table, {"subject_id": V.as_text(subject_id, "subject_id"),
                    "protocol_code": V.as_text(protocol_code, "protocol_code")},
            order_by="subject_id, assignment_id")

    def get_protocol_usage(self, *, protocol_code: str | None = None,
                           species_code: str | None = None) -> Rows:
        """How each protocol is used, per species (lab.protocol_usage).

        One row per (protocol, species) with an approved number or an
        animal assigned: approved_n (None when none is recorded for the
        species), n_ever_assigned (distinct subjects ever assigned and not
        withdrawn: what the approved number counts), n_current_alive (on it
        now and not endpointed), n_remaining (approved_n - n_ever_assigned,
        below 0 when over) and limit_note. Subjects with no species recorded
        are a row with species_code None, which a species_code filter does
        not match. Ordered by protocol_code, species_code (None last).
        """
        return self._select_from(
            "protocol_usage", {"protocol_code": V.as_text(protocol_code, "protocol_code"),
                               "species_code": V.as_text(species_code, "species_code")},
            order_by="protocol_code, species_code")

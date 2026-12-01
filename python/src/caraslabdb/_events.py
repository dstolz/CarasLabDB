"""Events: the append-only log, its corrections, retraction and the integrity report."""

from __future__ import annotations

import datetime
import decimal
import json
import math
import numbers
from typing import Any, Iterable, Mapping, Sequence

from . import _values as V
from ._errors import CarasLabDBError, warn
from ._reference import _set
from ._rows import Rows

_OUTPUT_COLUMNS = ("artifact_id", "storage_root_id", "relative_path", "checksum",
                   "checksum_algo", "size_bytes", "role", "format", "subject_id",
                   "session_id", "attributes")


def _only_keys(mapping: Mapping, allowed: Sequence[str], what: str) -> None:
    """Refuse a key that is not one of ALLOWED: keys become column names."""
    bad = [str(k) for k in mapping if k not in allowed]
    if bad:
        raise V.invalid(f"{what} cannot set {', '.join(bad)} (allowed: {', '.join(allowed)}).")


def _add_json_member(attributes: Any, name: str, value: Any, as_array: bool) -> Any:
    """A jsonb object value with member NAME = VALUE added.

    ATTRIBUTES is None (none yet), a dict or JsonText. A dict gains a key;
    JSON text is edited, the rest kept as written. A member that is there
    already is an error: only record_event sets it.
    """
    if attributes is None:
        attributes = {}
    if isinstance(attributes, Mapping):
        if name in attributes:
            raise V.invalid(f"attributes cannot set {name}: record_event sets it.")
        out = dict(attributes)
        out[name] = list(value) if as_array else value
        return out
    if isinstance(attributes, V.JsonText):
        return attributes.with_member(name, value, array=as_array)
    raise V.invalid(
        f"attributes must be a dict or JsonText, not a {type(attributes).__name__}.")


class Events:
    """Mixin: events and what hangs off them."""

    # ------------------------------------------------------------------
    # Private: the one write path of every event
    # ------------------------------------------------------------------
    def _event_base(self, event_type: str, *, occurred_at: Any, event_id: Any = None,
                    subject_id: Any = None, session_id: Any = None, notes: Any = None,
                    attributes: Any = None, recorded_by: Any = None, recorded_at: Any = None,
                    supersedes: Any = None) -> dict:
        """The lab.event insert mapping shared by all event types."""
        base: dict = {"event_type": event_type}
        _set(base, "event_id", V.check_uuid(event_id, "event_id"))
        base["occurred_at"] = V.zoned(occurred_at, "occurred_at")
        _set(base, "subject_id", V.as_text(subject_id, "subject_id"))
        _set(base, "session_id", V.check_uuid(session_id, "session_id"))
        _set(base, "notes", V.as_text(notes, "notes"))
        _set(base, "attributes", attributes)
        _set(base, "supersedes", V.check_uuid(supersedes, "supersedes"))
        _set(base, "recorded_by", self._by(recorded_by, "recorded_by"))
        _set(base, "recorded_at", V.as_time(recorded_at, "recorded_at"))
        return base

    def _insert_event(self, base: dict, table: str, detail: dict, *,
                      carry_inputs: bool = True) -> str:
        """Insert the base event and its detail row in one transaction.

        When BASE sets supersedes the new event is a correction, and it
        takes over the superseded event's provenance in the same
        transaction: its event_input edges are copied (unless carry_inputs
        is False), every active artifact it produced is superseded by a row
        produced by the new event and filed under the new event's subject
        and session, and its current tags, and each re-pointed artifact's,
        are copied onto the new rows. A correction can therefore never
        commit an event whose edges, files or tags are only half carried.
        """
        with self._transaction():
            inputs: list[dict] = []
            artifacts: list[dict] = []
            old = base.get("supersedes")
            if V.is_provided(old):
                if V.flag_or(carry_inputs, True):
                    inputs = self._rows_as_text("event_input", "r.event_id = %s::uuid", [old],
                                                "artifact_id")
                    for edge in inputs:
                        del edge["event_id"]
                artifacts = [self._artifact_successor(row) for row in self._rows_as_text(
                    "artifact_active", "r.produced_by_event_id = %s::uuid", [old],
                    "artifact_id")]
            return self._insert_event_rows(base, table, detail, inputs, artifacts)

    def _insert_event_rows(self, base: dict, table: str, detail: dict,
                           inputs: Iterable[dict], artifacts: Iterable[dict]) -> str:
        """The writes of _insert_event. Run only inside a transaction."""
        event_id = self._insert_returning("event", base, "event_id")
        detail = dict(detail)
        detail["event_id"] = event_id
        detail.setdefault("event_type", base["event_type"])
        self._insert(table, detail)
        for edge in inputs:
            edge = dict(edge)
            edge["event_id"] = event_id
            self._insert("event_input", edge)
        if V.is_provided(base.get("supersedes")):
            self._carry_tags("event", base["supersedes"], event_id)
        artifacts = list(artifacts)
        if not artifacts:
            return event_id
        # The files follow the corrected event. The new event's subject and
        # session are read back as stored, i.e. after the database has
        # derived the subject from the session, and each re-pointed file is
        # filed under them; where the event names none the file keeps its
        # own. A correction that moves an event to another animal or session
        # thus moves its files too.
        stored = self._rows_as_text("event", "r.event_id = %s::uuid", [event_id], "event_id")
        for artifact in artifacts:
            artifact = dict(artifact)
            artifact["produced_by_event_id"] = event_id
            if stored:
                for column in ("subject_id", "session_id"):
                    if stored[0].get(column) is not None:
                        artifact[column] = stored[0][column]
            self._insert_artifact(artifact)
        return event_id

    def _carry_tags(self, kind: str, old_id: str, new_id: str) -> None:
        """Copy the current tags of a superseded event / artifact to its successor.

        A correction is a new row, so without this it would start with no
        tags and drop out of every tag filter the original matched. One
        INSERT ... SELECT writes an 'add' row per current tag of OLD_ID,
        noted "carried forward from <OLD_ID>". Retired tags cannot be
        assigned and are skipped with a "retiredTagsNotCarried" warning;
        lab.fn_check_integrity() keeps reporting tag_not_carried_forward
        until someone re-tags the successor. Runs inside the transaction of
        the successor's insert.
        """
        pk = V.ENTITY_PK[kind]
        source = (f" FROM {self._t('tag_current')} c JOIN {self._t('tag')} t ON t.tag = c.tag "
                  f"WHERE c.entity_kind = %s AND c.{pk} = %s::uuid")
        retired = self._fetch(
            "SELECT c.tag" + source + " AND t.retired_at IS NOT NULL ORDER BY c.tag",
            [kind, old_id])
        if retired:
            warn("retiredTagsNotCarried",
                 f"{kind} {new_id} supersedes {old_id}, whose retired tag(s) "
                 f"{', '.join(retired.column('tag'))} were not carried forward (a retired tag "
                 "cannot be assigned); lab.fn_check_integrity() reports this as "
                 "tag_not_carried_forward.")
        self._exec(
            f"INSERT INTO {self._t('tag_assignment')} "
            f"(entity_kind, {pk}, tag, op, note, applied_by) "
            "SELECT %s::text, %s::uuid, c.tag, 'add', %s::text, %s::uuid"
            + source + " AND t.retired_at IS NULL ORDER BY c.tag",
            [kind, new_id, f"carried forward from {old_id}", self.current_person_id,
             kind, old_id])

    # ------------------------------------------------------------------
    # Event inserts, one per event type
    # ------------------------------------------------------------------
    def add_birth_event(self, *, occurred_at: Any, event_id: str | None = None,
                        subject_id: str | None = None, session_id: str | None = None,
                        notes: str | None = None, attributes: Any = None,
                        recorded_by: str | None = None, recorded_at: Any = None,
                        supersedes: str | None = None, carry_inputs: bool = True,
                        dam_subject_id: str | None = None, sire_subject_id: str | None = None,
                        litter_id: str | None = None, birth_weight_g: Any = None) -> str:
        """Insert a birth event (lab.event + lab.birth_event) in one transaction.

        Common to every add_*_event method: occurred_at (required, a
        datetime with its zone), event_id (a uuid the caller minted;
        default: generated by the database), subject_id, session_id, notes,
        attributes (a dict or JsonText), recorded_by (default: the current
        person), recorded_at, and supersedes.

        supersedes=old_event_id makes this event a correction of that one.
        It then takes over the old event's provenance in the same
        transaction, as supersede_event does: the input edges are copied
        (carry_inputs=False copies none), every active artifact the old
        event produced is re-pointed at this event and filed under its
        subject and session, and the current tags are carried forward.

        Returns the event_id.
        """
        base = self._event_base(
            "birth", occurred_at=occurred_at, event_id=event_id, subject_id=subject_id,
            session_id=session_id, notes=notes, attributes=attributes,
            recorded_by=recorded_by, recorded_at=recorded_at, supersedes=supersedes)
        detail: dict = {}
        _set(detail, "dam_subject_id", V.as_text(dam_subject_id, "dam_subject_id"))
        _set(detail, "sire_subject_id", V.as_text(sire_subject_id, "sire_subject_id"))
        _set(detail, "litter_id", V.as_text(litter_id, "litter_id"))
        _set(detail, "birth_weight_g", V.as_number(birth_weight_g, "birth_weight_g"))
        return self._insert_event(base, "birth_event", detail, carry_inputs=carry_inputs)

    def add_surgery_event(self, *, occurred_at: Any, event_id: str | None = None,
                          subject_id: str | None = None, session_id: str | None = None,
                          notes: str | None = None, attributes: Any = None,
                          recorded_by: str | None = None, recorded_at: Any = None,
                          supersedes: str | None = None, carry_inputs: bool = True,
                          procedure: str | None = None, surgeon_id: str | None = None,
                          anesthesia: str | None = None, target_region: str | None = None,
                          hemisphere: str | None = None, stereotax_ap_mm: Any = None,
                          stereotax_ml_mm: Any = None, stereotax_dv_mm: Any = None,
                          probe_id: str | None = None, outcome: str | None = None) -> str:
        """Insert a surgery event (lab.event + lab.surgery_event).

        hemisphere is "L", "R" or "bilateral". See add_birth_event for the
        arguments common to every event. Returns the event_id.
        """
        V.check_member(hemisphere, ("L", "R", "bilateral"), "hemisphere")
        base = self._event_base(
            "surgery", occurred_at=occurred_at, event_id=event_id, subject_id=subject_id,
            session_id=session_id, notes=notes, attributes=attributes,
            recorded_by=recorded_by, recorded_at=recorded_at, supersedes=supersedes)
        detail: dict = {}
        _set(detail, "procedure", V.as_text(procedure, "procedure"))
        _set(detail, "surgeon_id", V.check_uuid(surgeon_id, "surgeon_id"))
        _set(detail, "anesthesia", V.as_text(anesthesia, "anesthesia"))
        _set(detail, "target_region", V.as_text(target_region, "target_region"))
        _set(detail, "hemisphere", hemisphere)
        _set(detail, "stereotax_ap_mm", V.as_number(stereotax_ap_mm, "stereotax_ap_mm"))
        _set(detail, "stereotax_ml_mm", V.as_number(stereotax_ml_mm, "stereotax_ml_mm"))
        _set(detail, "stereotax_dv_mm", V.as_number(stereotax_dv_mm, "stereotax_dv_mm"))
        _set(detail, "probe_id", V.check_uuid(probe_id, "probe_id"))
        _set(detail, "outcome", V.as_text(outcome, "outcome"))
        return self._insert_event(base, "surgery_event", detail, carry_inputs=carry_inputs)

    def add_recording_event(self, *, occurred_at: Any, event_id: str | None = None,
                            subject_id: str | None = None, session_id: str | None = None,
                            notes: str | None = None, attributes: Any = None,
                            recorded_by: str | None = None, recorded_at: Any = None,
                            supersedes: str | None = None, carry_inputs: bool = True,
                            acquisition_system_code: str | None = None,
                            probe_id: str | None = None, modality: str | None = None,
                            sample_rate_hz: Any = None, n_channels: int | None = None,
                            duration_s: Any = None, stimulus_protocol: str | None = None,
                            hardware_config: Any = None) -> str:
        """Insert a recording event (lab.event + lab.recording_event).

        A recording event must reference a session: the database rejects
        the insert without session_id. modality is "ephys", "video",
        "behavior" or "multimodal"; hardware_config is a dict or JsonText.
        See add_birth_event for the arguments common to every event.
        Returns the event_id.
        """
        V.check_member(modality, ("ephys", "video", "behavior", "multimodal"), "modality")
        base = self._event_base(
            "recording", occurred_at=occurred_at, event_id=event_id, subject_id=subject_id,
            session_id=session_id, notes=notes, attributes=attributes,
            recorded_by=recorded_by, recorded_at=recorded_at, supersedes=supersedes)
        detail: dict = {}
        _set(detail, "acquisition_system_code",
             V.as_text(acquisition_system_code, "acquisition_system_code"))
        _set(detail, "probe_id", V.check_uuid(probe_id, "probe_id"))
        _set(detail, "modality", modality)
        _set(detail, "sample_rate_hz", V.as_number(sample_rate_hz, "sample_rate_hz"))
        _set(detail, "n_channels", V.as_integer(n_channels, "n_channels"))
        _set(detail, "duration_s", V.as_number(duration_s, "duration_s"))
        _set(detail, "stimulus_protocol", V.as_text(stimulus_protocol, "stimulus_protocol"))
        _set(detail, "hardware_config", hardware_config)
        return self._insert_event(base, "recording_event", detail, carry_inputs=carry_inputs)

    def add_behavior_event(self, *, occurred_at: Any, event_id: str | None = None,
                           subject_id: str | None = None, session_id: str | None = None,
                           notes: str | None = None, attributes: Any = None,
                           recorded_by: str | None = None, recorded_at: Any = None,
                           supersedes: str | None = None, carry_inputs: bool = True,
                           task: str | None = None, paradigm: str | None = None,
                           stage: str | None = None, trials_completed: int | None = None,
                           performance: Any = None, reward: str | None = None) -> str:
        """Insert a behavior / training event (lab.event + lab.behavior_event).

        See add_birth_event for the arguments common to every event.
        Returns the event_id.
        """
        base = self._event_base(
            "behavior", occurred_at=occurred_at, event_id=event_id, subject_id=subject_id,
            session_id=session_id, notes=notes, attributes=attributes,
            recorded_by=recorded_by, recorded_at=recorded_at, supersedes=supersedes)
        detail: dict = {}
        _set(detail, "task", V.as_text(task, "task"))
        _set(detail, "paradigm", V.as_text(paradigm, "paradigm"))
        _set(detail, "stage", V.as_text(stage, "stage"))
        _set(detail, "trials_completed", V.as_integer(trials_completed, "trials_completed"))
        _set(detail, "performance", V.as_number(performance, "performance"))
        _set(detail, "reward", V.as_text(reward, "reward"))
        return self._insert_event(base, "behavior_event", detail, carry_inputs=carry_inputs)

    def add_husbandry_event(self, *, occurred_at: Any, measure: str,
                            event_id: str | None = None, subject_id: str | None = None,
                            session_id: str | None = None, notes: str | None = None,
                            attributes: Any = None, recorded_by: str | None = None,
                            recorded_at: Any = None, supersedes: str | None = None,
                            carry_inputs: bool = True, weight_g: Any = None,
                            water_ml: Any = None, health_status: str | None = None) -> str:
        """Insert a husbandry / health event (lab.event + lab.husbandry_event).

        measure says what was measured ('weight', 'health_check',
        'water_restriction', ...) and is required. See add_birth_event for
        the arguments common to every event. Returns the event_id.
        """
        base = self._event_base(
            "husbandry", occurred_at=occurred_at, event_id=event_id, subject_id=subject_id,
            session_id=session_id, notes=notes, attributes=attributes,
            recorded_by=recorded_by, recorded_at=recorded_at, supersedes=supersedes)
        if not V.is_provided(measure):
            raise V.invalid("measure is required: what was measured.")
        detail = {"measure": V.as_text(measure, "measure")}
        _set(detail, "weight_g", V.as_number(weight_g, "weight_g"))
        _set(detail, "water_ml", V.as_number(water_ml, "water_ml"))
        _set(detail, "health_status", V.as_text(health_status, "health_status"))
        return self._insert_event(base, "husbandry_event", detail, carry_inputs=carry_inputs)

    def add_endpoint_event(self, *, occurred_at: Any, event_id: str | None = None,
                           subject_id: str | None = None, session_id: str | None = None,
                           notes: str | None = None, attributes: Any = None,
                           recorded_by: str | None = None, recorded_at: Any = None,
                           supersedes: str | None = None, carry_inputs: bool = True,
                           method: str | None = None, perfusion_fixative: str | None = None,
                           tissue_collected: bool | None = None,
                           disposition: str | None = None) -> str:
        """Insert an endpoint / euthanasia event (lab.event + lab.endpoint_event).

        See add_birth_event for the arguments common to every event.
        Returns the event_id.
        """
        base = self._event_base(
            "endpoint", occurred_at=occurred_at, event_id=event_id, subject_id=subject_id,
            session_id=session_id, notes=notes, attributes=attributes,
            recorded_by=recorded_by, recorded_at=recorded_at, supersedes=supersedes)
        detail: dict = {}
        _set(detail, "method", V.as_text(method, "method"))
        _set(detail, "perfusion_fixative", V.as_text(perfusion_fixative, "perfusion_fixative"))
        _set(detail, "tissue_collected", V.as_bool(tissue_collected, "tissue_collected"))
        _set(detail, "disposition", V.as_text(disposition, "disposition"))
        return self._insert_event(base, "endpoint_event", detail, carry_inputs=carry_inputs)

    def add_histology_event(self, *, occurred_at: Any, event_id: str | None = None,
                            subject_id: str | None = None, session_id: str | None = None,
                            notes: str | None = None, attributes: Any = None,
                            recorded_by: str | None = None, recorded_at: Any = None,
                            supersedes: str | None = None, carry_inputs: bool = True,
                            technique: str | None = None, target_region: str | None = None,
                            stain: str | None = None, microscope: str | None = None) -> str:
        """Insert a histology event (lab.event + lab.histology_event).

        See add_birth_event for the arguments common to every event.
        Returns the event_id.
        """
        base = self._event_base(
            "histology", occurred_at=occurred_at, event_id=event_id, subject_id=subject_id,
            session_id=session_id, notes=notes, attributes=attributes,
            recorded_by=recorded_by, recorded_at=recorded_at, supersedes=supersedes)
        detail: dict = {}
        _set(detail, "technique", V.as_text(technique, "technique"))
        _set(detail, "target_region", V.as_text(target_region, "target_region"))
        _set(detail, "stain", V.as_text(stain, "stain"))
        _set(detail, "microscope", V.as_text(microscope, "microscope"))
        return self._insert_event(base, "histology_event", detail, carry_inputs=carry_inputs)

    def add_analysis_event(self, *, occurred_at: Any, event_id: str | None = None,
                           subject_id: str | None = None, session_id: str | None = None,
                           notes: str | None = None, attributes: Any = None,
                           recorded_by: str | None = None, recorded_at: Any = None,
                           supersedes: str | None = None, carry_inputs: bool = True,
                           pipeline_id: str | None = None, pipeline_name: str | None = None,
                           code_version: str | None = None, parameters: Any = None,
                           environment: Any = None, started_at: Any = None,
                           finished_at: Any = None, status: str | None = None) -> str:
        """Insert an analysis run event (lab.event + lab.analysis_event).

        To wire inputs (which artifacts the run consumed) call
        add_event_input afterwards; to register outputs call add_artifact
        with produced_by_event_id set to the returned id. parameters and
        environment are a dict or JsonText; status is "running",
        "succeeded" or "failed". See add_birth_event for the arguments
        common to every event. Returns the event_id.
        """
        V.check_member(status, ("running", "succeeded", "failed"), "status")
        base = self._event_base(
            "analysis", occurred_at=occurred_at, event_id=event_id, subject_id=subject_id,
            session_id=session_id, notes=notes, attributes=attributes,
            recorded_by=recorded_by, recorded_at=recorded_at, supersedes=supersedes)
        detail: dict = {}
        _set(detail, "pipeline_id", V.check_uuid(pipeline_id, "pipeline_id"))
        _set(detail, "pipeline_name", V.as_text(pipeline_name, "pipeline_name"))
        _set(detail, "code_version", V.as_text(code_version, "code_version"))
        _set(detail, "parameters", parameters)
        _set(detail, "environment", environment)
        _set(detail, "started_at", V.as_time(started_at, "started_at"))
        _set(detail, "finished_at", V.as_time(finished_at, "finished_at"))
        _set(detail, "status", status)
        return self._insert_event(base, "analysis_event", detail, carry_inputs=carry_inputs)

    def add_husbandry_batch(self, rows: Any, *, occurred_at: Any = None,
                            measure: str = "weight", notes: str | None = None,
                            recorded_by: str | None = None) -> list:
        """Record one sheet of husbandry readings, one event per row, all or none.

            sheet = [{"subject_id": "G-0421", "weight_g": 71.9},
                     {"subject_id": "G-0422"},                      # not weighed
                     {"subject_id": "G-0423", "weight_g": 68.2}]
            ids = db.add_husbandry_batch(sheet, occurred_at=datetime.now().astimezone())

        ROWS is a list of dicts or a pandas DataFrame with subject_id and
        any of weight_g (grams, > 0), water_ml (millilitres, >= 0),
        health_status (text) and notes (text, stored on that row's event);
        None, NaN and blank text mean "no value", and other keys are
        ignored. One husbandry event is written for every row that has at
        least one of those four values; a row with none is skipped.

        Everything is validated before anything is written, and the events
        are inserted in one transaction, so a failure on any row -- a
        subject_id that does not exist, say -- leaves none of them behind.

        occurred_at is when the readings were taken, for every row (default:
        now); measure is stored on every event; notes is the note for rows
        that have none of their own. Returns the new event ids as a list
        with one element per row, None for a skipped row.
        """
        value_keys = ("weight_g", "water_ml", "health_status", "notes")
        if hasattr(rows, "to_dict") and hasattr(rows, "columns"):       # a DataFrame
            names = [str(c) for c in rows.columns]
            records = rows.to_dict("records")
        else:
            records = [dict(r) for r in rows]
            names = V.unique_in_order(k for r in records for k in r)
        if records or names:
            if "subject_id" not in names:
                raise V.invalid("rows need a subject_id.")
            if not any(k in names for k in value_keys):
                raise V.invalid("rows need at least one of " + ", ".join(value_keys) + ".")
        measure = V.as_text(measure, "measure")
        if measure is None or not measure.strip():
            raise V.invalid("measure must not be blank.")
        if occurred_at is None:
            occurred_at = datetime.datetime.now().astimezone()
        occurred_at = V.zoned(occurred_at, "occurred_at")

        def text(record: Mapping, key: str) -> str | None:
            value = V.plain(record.get(key))
            if not V.is_provided(value):
                return None
            if not isinstance(value, str):
                raise V.invalid(f"rows: {key} must hold text.")
            return value if value.strip() else None

        def refuse(bad: list[int], problem: str) -> None:
            if bad:
                listed = ", ".join(str(i + 1) for i in bad)
                raise V.invalid(f"Row(s) {listed} {problem}. Nothing was written.")

        def number(record: Mapping, key: str) -> tuple[Any, bool]:
            """(the value or None, whether it is a finite number)."""
            value = V.plain(record.get(key))
            if not V.is_provided(value):
                return None, True
            if isinstance(value, bool) or not isinstance(value, (numbers.Real, decimal.Decimal)):
                raise V.invalid(
                    f"rows: {key} must hold numbers (None or NaN where there is no value).")
            finite = (value.is_finite() if isinstance(value, decimal.Decimal)
                      else math.isfinite(value))
            return value, finite

        parsed = []
        no_subject, bad_weight, bad_water = [], [], []
        for index, record in enumerate(records):
            subject = text(record, "subject_id")
            weight, weight_finite = number(record, "weight_g")
            water, water_finite = number(record, "water_ml")
            health = text(record, "health_status")
            note = text(record, "notes")
            if weight is not None and not (weight_finite and weight > 0):
                bad_weight.append(index)
            if water is not None and not (water_finite and water >= 0):
                bad_water.append(index)
            has_value = any(v is not None for v in (weight, water, health, note))
            if has_value and subject is None:
                no_subject.append(index)
            parsed.append((has_value, subject, weight, water, health, note))
        refuse(no_subject, "have a value but no subject_id")
        refuse(bad_weight, "have a weight_g that is not a positive number")
        refuse(bad_water, "have a water_ml that is not zero or a positive number")

        ids: list = [None] * len(records)
        to_write = [i for i, row in enumerate(parsed) if row[0]]
        if not to_write:
            return ids
        by = self._by(recorded_by, "recorded_by")
        default_note = V.as_text(notes, "notes")
        with self._transaction():
            for index in to_write:
                _, subject, weight, water, health, note = parsed[index]
                base = {"event_type": "husbandry", "occurred_at": occurred_at,
                        "subject_id": subject}
                _set(base, "notes", note if note is not None else default_note)
                _set(base, "recorded_by", by)
                detail = {"measure": measure}
                _set(detail, "weight_g", weight)
                _set(detail, "water_ml", water)
                _set(detail, "health_status", health)
                ids[index] = self._insert_event_rows(base, "husbandry_event", detail, [], [])
        return ids

    # ------------------------------------------------------------------
    # Corrections
    # ------------------------------------------------------------------
    def supersede_event(self, old_event_id: str, *, occurred_at: Any = None,
                        notes: str | None = None, event_overrides: Mapping | None = None,
                        detail_overrides: Mapping | None = None,
                        carry_inputs: bool = True) -> str:
        """Correct an event by inserting a superseding copy; returns the new event_id.

            new = db.supersede_event(old)                               # exact re-log
            new = db.supersede_event(old, notes="corrected weight")
            new = db.supersede_event(old, detail_overrides={"weight_g": 71.9})
            new = db.supersede_event(old, event_overrides={"session_id": sid})
            new = db.supersede_event(old, detail_overrides={"water_ml": None})  # clear

        The schema is append-only: to "edit" an event a new event of the
        same type is inserted whose supersedes column points at the row it
        replaces, and the event_active view then hides the old row. The keys
        of event_overrides / detail_overrides are column names of lab.event
        / the detail table; a value of None sets the column to NULL. Every
        column not overridden is carried forward exactly as stored -- read
        as the text PostgreSQL prints for it and written back as that text,
        so numbers keep their digits and timestamps their instant and
        microseconds. recorded_by is the current person; recorded_at is
        regenerated and recorded_login is stamped by the database.

        In the same transaction the correction takes over the event's
        provenance: its event_input edges are copied (carry_inputs=False
        copies none: declare the right ones with add_event_input), every
        active artifact it produced is superseded by a copy produced by the
        new event and filed under its subject and session, and the current
        tags of the event and of each re-pointed artifact are copied
        (retired tags are skipped with a "retiredTagsNotCarried" warning).
        The current variables are copied by the database itself.
        """
        event_overrides = dict(event_overrides or {})
        detail_overrides = dict(detail_overrides or {})
        if "supersedes" in event_overrides:
            raise CarasLabDBError(
                "supersedesNotOverridable",
                "supersedes is set by this method and cannot be overridden.")
        old_id = V.check_uuid(old_event_id, "old_event_id")
        if old_id is None:
            raise V.invalid("old_event_id is required.")

        found = self._rows_as_text("event", "r.event_id = %s::uuid", [old_id], "event_id")
        if not found:
            raise CarasLabDBError("eventNotFound", f"No event with id {old_event_id}.")
        old_event = found[0]
        event_type = old_event["event_type"].text
        table = V.detail_table(event_type)
        found = self._rows_as_text(table, "r.event_id = %s::uuid", [old_id], "event_id")
        if not found:
            raise CarasLabDBError(
                "detailNotFound", f"No {event_type} detail row for event {old_event_id}.")
        old_detail = found[0]
        # Override keys become column names, so they must be columns the row has.
        _only_keys(event_overrides, tuple(old_event), "event_overrides")
        _only_keys(detail_overrides, tuple(old_detail), "detail_overrides")
        event_overrides = {k: V.column_value(k, v, "event_overrides")
                           for k, v in event_overrides.items()}
        detail_overrides = {k: V.column_value(k, v, "detail_overrides")
                            for k, v in detail_overrides.items()}

        # The new base event: every column carried forward except the ones
        # regenerated for the new row, then the overrides.
        base = {k: v for k, v in old_event.items()
                if k not in ("event_id", "recorded_at", "recorded_by", "recorded_login",
                             "supersedes")}
        if V.is_provided(occurred_at):
            base["occurred_at"] = V.zoned(occurred_at, "occurred_at")
        if V.is_provided(notes):
            base["notes"] = V.as_text(notes, "notes")
        _set(base, "recorded_by", self.current_person_id)
        base.update(event_overrides)
        base["supersedes"] = old_id           # always the row being replaced

        detail = {k: v for k, v in old_detail.items() if k not in ("event_id", "event_type")}
        detail.update(detail_overrides)
        return self._insert_event(base, table, detail, carry_inputs=carry_inputs)

    # ------------------------------------------------------------------
    # A record that is safe to send twice
    # ------------------------------------------------------------------
    def record_event(self, event_type: str, *, event_id: str, digest: str, occurred_at: Any,
                     subject_id: str | None = None, session_id: str | None = None,
                     notes: str | None = None, attributes: Any = None,
                     recorded_by: str | None = None, recorded_at: Any = None,
                     detail: Mapping | None = None, inputs: Sequence[Mapping] = (),
                     outputs: Sequence[Mapping] = (), missing_inputs: str = "error") -> dict:
        """Write an event, its input edges and its output files once, as one transaction.

            out = db.record_event(
                "analysis", event_id=eid, digest=d, occurred_at=t, session_id=sid,
                detail={"pipeline_name": "my_toolbox/signals", "code_version": "c677202",
                        "parameters": JsonText(options_json), "status": "succeeded"},
                inputs=[{"artifact_id": raw_id, "role": "raw"}],
                outputs=[{"artifact_id": aid, "storage_root_id": 1,
                          "relative_path": "G-0421/s1/s1_extract.mat",
                          "checksum": sha256_hex, "size_bytes": n, "role": "lfp"}])

        For a client that records work while the database may be out of
        reach: it mints the event's id (and its files' ids) itself and sends
        the record when it can, possibly more than once. In one transaction:
          1. An event with id event_id whose attributes.client_digest equals
             digest is this same record, sent before: nothing is written
             (outcome "existing"), and what that send left out is reported
             again: "skipped_inputs" lists the inputs the event still has no
             edge to, "skipped_replaces" the "replaces" rows still not
             recorded as replaced by the output (so a caller that lost the
             first answer can still add them). One with another digest is a
             different record under that id: CarasLabDBError "idConflict".
          2. An output file already registered with exactly those bytes at
             that path (storage root, relative path, checksum; the path
             compared as lab.fn_normalized_path writes it, so 'S1\\s1\\a.mat'
             is 'S1/s1/a.mat') is not registered again: the output keeps the
             file's active row, "unchanged" says so and the event lists it in
             attributes.unchanged_outputs. A file whose rows are all withdrawn
             (retracted, or corrected to describe another file) is refused
             (CarasLabDBError "fileWithdrawn").
          3. The event (attributes gain client_digest) and its detail row.
          4. Its input edges. An input artifact the database does not have
             is an error, or with missing_inputs="skip" it is left out and
             listed in "skipped_inputs", to be added later with
             add_event_input(..., if_exists="skip").
          5. The new output files, produced by this event. An output that
             names no subject or session is filed under the event's.
          6. What became of the files the outputs took the place of: an
             output whose "replaces" names the row of the bytes it overwrote
             at the same path records that row as 'replaced' by it; a file
             already registered (step 2) that had been recorded as gone is
             'restored'. Both as of detail.finished_at, else occurred_at.
        Any failure rolls the whole transaction back.

        event_type is "analysis", "recording", "behavior" or "husbandry";
        detail holds that type's detail columns (record_event_columns).
        digest is the caller's digest of what it records, 32 to 128
        hexadecimal digits. inputs are dicts with artifact_id and optionally
        role; outputs are dicts with storage_root_id, relative_path and
        checksum, and optionally artifact_id, checksum_algo, size_bytes,
        role, format, subject_id, session_id, attributes and replaces. Any
        other key is an error: keys become column names.

        Returns a dict: event_id, outcome ("inserted" or "existing"),
        output_ids (one per output: the row that now describes that file),
        unchanged (one bool per output), skipped_inputs, skipped_replaces.
        """
        columns = V.record_event_columns(event_type)
        V.check_member(missing_inputs, ("error", "skip"), "missing_inputs")
        event_id = V.check_uuid(event_id, "event_id")
        if event_id is None:
            raise V.invalid("event_id is required: the caller mints the event's id.")
        cleaned = digest.strip().lower() if isinstance(digest, str) else ""
        if not _is_digest(cleaned):
            raise V.invalid(f"digest must be 32 to 128 hexadecimal digits (got '{digest}').")

        detail = dict(detail or {})
        _only_keys(detail, columns, "detail")
        detail = {k: V.column_value(k, v, "detail") for k, v in detail.items()
                  if V.is_provided(V.plain(v))}
        if event_type == "analysis":
            V.check_member(detail.get("status"), ("running", "succeeded", "failed"),
                           "detail.status")

        edges = []
        for index, item in enumerate(inputs, start=1):
            _only_keys(item, ("artifact_id", "role"), "inputs")
            artifact_id = V.check_uuid(item.get("artifact_id"), "inputs.artifact_id")
            if artifact_id is None:
                raise V.invalid(f"inputs[{index}] has no artifact_id.")
            edge = {"artifact_id": artifact_id}
            _set(edge, "role", V.as_text(item.get("role"), "inputs.role"))
            edges.append(edge)
        if len({e["artifact_id"] for e in edges}) < len(edges):
            raise V.invalid("inputs names an artifact more than once.")

        files, replaces = [], []
        for index, item in enumerate(outputs, start=1):
            _only_keys(item, _OUTPUT_COLUMNS + ("replaces",), "outputs")
            row = {k: V.column_value(k, v, "outputs") for k, v in item.items()
                   if V.is_provided(V.plain(v))}
            for required in ("storage_root_id", "relative_path", "checksum"):
                if required not in row:
                    raise V.invalid(f"outputs[{index}] has no {required}.")
            if "artifact_id" in row:
                row["artifact_id"] = V.check_uuid(row["artifact_id"], "outputs.artifact_id")
            replaces.append(V.check_uuid(row.pop("replaces", None), "outputs.replaces"))
            V.check_member(row.get("checksum_algo"), ("sha256", "md5", "blake3"),
                           "outputs.checksum_algo")
            row["storage_root_id"] = V.as_integer(row["storage_root_id"],
                                                  "outputs.storage_root_id")
            row["relative_path"] = V.as_text(row["relative_path"], "outputs.relative_path")
            # As the database stores it (trg_artifact_normalize).
            row["checksum"] = V.as_text(row["checksum"], "outputs.checksum").strip().lower()
            files.append(row)
        places = [(f["storage_root_id"], f["relative_path"]) for f in files]
        if len(set(places)) < len(places):
            raise V.invalid("outputs names one file (root and path) more than once.")

        # The digest goes into the event's attributes, where step 1 of a
        # later send finds it.
        attributes = _add_json_member(attributes, "client_digest", cleaned, False)
        base = self._event_base(
            event_type, occurred_at=occurred_at, event_id=event_id, subject_id=subject_id,
            session_id=session_id, notes=notes, recorded_by=recorded_by,
            recorded_at=recorded_at)
        # Bound here, so a value that cannot be written fails before any statement.
        self._columns(detail)
        for row in files:
            self._columns(row)

        with self._transaction():
            return self._record_event_rows(event_type, base, detail, cleaned, attributes,
                                           edges, files, replaces, missing_inputs == "skip")

    def _record_event_rows(self, event_type: str, base: dict, detail: dict, digest: str,
                           attributes: Any, inputs: list[dict], outputs: list[dict],
                           replaces: list, skip_missing: bool) -> dict:
        """The writes of record_event. Run only inside a transaction."""
        event_id = base["event_id"]
        count = len(outputs)
        out = {"event_id": event_id, "outcome": "inserted", "output_ids": [None] * count,
               "unchanged": [False] * count, "skipped_inputs": [], "skipped_replaces": []}

        # 1. This record sent before, or another record under this id.
        found = self._fetch(
            "SELECT coalesce(attributes->>'client_digest', '') AS client_digest, "
            "coalesce(attributes->'unchanged_outputs', '[]'::jsonb)::text AS unchanged_outputs "
            f"FROM {self._t('event')} WHERE event_id = %s::uuid", [event_id])
        if found:
            stored = found[0]["client_digest"]
            if stored != digest:
                raise CarasLabDBError(
                    "idConflict",
                    f"Event {event_id} is in the database already as a different record "
                    f"(digest '{stored}', not {digest}). Nothing was written.")
            out["outcome"] = "existing"
            listed = json.loads(found[0]["unchanged_outputs"])
            for k, row in enumerate(outputs):
                out["output_ids"][k] = self._current_file_row(row)[0]
                out["unchanged"][k] = out["output_ids"][k] in listed
            # What the first send left out (missing_inputs="skip") stays out
            # until it is added: it is reported again, so a caller that lost
            # the answer to that send can still add it later. An input is left
            # out while the event has no edge to it; a "replaces" row while it
            # has no 'replaced' disposition naming a version of the output's
            # row (a correction of the event since gives the file a new row).
            if inputs:
                have = set(self._fetch(
                    f"SELECT artifact_id::text AS artifact_id FROM {self._t('event_input')} "
                    "WHERE event_id = %s::uuid", [event_id]).column("artifact_id"))
                out["skipped_inputs"] = [e["artifact_id"] for e in inputs
                                         if e["artifact_id"] not in have]
            for k in range(count):
                replaced, output_id = replaces[k], out["output_ids"][k]
                if replaced is None or replaced == output_id:
                    continue
                if output_id is None or not self._fetch(
                        f"SELECT 1 AS recorded FROM {self._t('artifact_disposition')} "
                        "WHERE artifact_id = %s::uuid AND disposition = 'replaced' "
                        "AND successor_artifact_id IN "
                        f"(SELECT {self._t('fn_artifact_versions')}(%s::uuid))",
                        [replaced, output_id]):
                    out["skipped_replaces"].append(replaced)
            return out

        # 2. Output files registered already with these bytes at this path:
        # the file's active row is reused. A file whose rows have all been
        # withdrawn (retracted, or corrected to describe another file) is
        # refused: its row must not be reused, and a second original row for
        # it cannot be registered. The paths are compared as the database
        # writes them, here too: two outputs that are one file ('S1\\a.mat',
        # 'S1/a.mat') are refused.
        looked_up = [self._current_file_row(row) for row in outputs]
        places = [(row["storage_root_id"], path) for row, (_, _, path) in zip(outputs, looked_up)]
        if len(set(places)) < len(places):
            raise V.invalid("outputs names one file (root and path) more than once.")
        for k, (current, gone, _) in enumerate(looked_up):
            if current is not None:
                out["output_ids"][k] = current
                out["unchanged"][k] = True
            elif gone is not None:
                row = outputs[k]
                raise CarasLabDBError(
                    "fileWithdrawn",
                    f"outputs[{k + 1}]: no active row describes the file {row['relative_path']} "
                    f"(storage root {row['storage_root_id']}, checksum {row['checksum']}); it is "
                    f"registered only by {gone}. Nothing was written: a withdrawn row is not "
                    "reused, and the file cannot be registered a second time. To register it "
                    "again, supersede that row's current version (supersede_artifact).")
        if any(out["unchanged"]):
            attributes = _add_json_member(
                attributes, "unchanged_outputs",
                [i for i, same in zip(out["output_ids"], out["unchanged"]) if same], True)
        base = dict(base)
        base["attributes"] = attributes

        # 3. The event and its detail row.
        self._insert_event_rows(base, V.detail_table(event_type), detail, [], [])

        # 4. Its input edges.
        if skip_missing and inputs:
            present = set(self._fetch(
                f"SELECT artifact_id FROM {self._t('artifact')} "
                "WHERE artifact_id = ANY(%s::uuid[])",
                [[e["artifact_id"] for e in inputs]]).column("artifact_id"))
            out["skipped_inputs"] = [e["artifact_id"] for e in inputs
                                     if e["artifact_id"] not in present]
            inputs = [e for e in inputs if e["artifact_id"] in present]
        for edge in inputs:
            edge = dict(edge)
            edge["event_id"] = event_id
            self._insert("event_input", edge)

        # 5. The new output files. One that names no subject or session takes
        # the event's as stored (after the database derived the subject from
        # the session); one that names others is left for the database to
        # refuse -- it is never re-filed here.
        by = self._by(base.get("recorded_by"), "recorded_by")
        stored = []
        if not all(out["unchanged"]):
            stored = self._rows_as_text("event", "r.event_id = %s::uuid", [event_id],
                                        "event_id")
        for k, row in enumerate(outputs):
            if out["unchanged"][k]:
                continue
            artifact = dict(row)
            artifact["produced_by_event_id"] = event_id
            for column in ("subject_id", "session_id"):
                if column not in artifact and stored and stored[0].get(column) is not None:
                    artifact[column] = stored[0][column]
            _set(artifact, "created_by", by)
            out["output_ids"][k] = self._insert_artifact(artifact)

        # 6. What became of the files the outputs took the place of, as of
        # when the run finished.
        done_at = base["occurred_at"]
        if isinstance(V.plain(detail.get("finished_at")), datetime.datetime):
            done_at = detail["finished_at"]
        for k in range(count):
            if not out["unchanged"][k]:
                continue
            # The same bytes written again: if the file had been recorded
            # as gone, it is back.
            latest = self._fetch(
                f"SELECT disposition FROM {self._t('artifact_disposition_latest')} "
                "WHERE artifact_id = %s::uuid", [out["output_ids"][k]])
            if latest and latest[0]["disposition"] != "restored":
                values = {"artifact_id": out["output_ids"][k], "disposition": "restored",
                          "occurred_at": done_at}
                _set(values, "recorded_by", by)
                self._insert("artifact_disposition", values)
        for k in range(count):
            replaced = replaces[k]
            if replaced is None or replaced == out["output_ids"][k]:
                continue
            if skip_missing and not self._fetch(
                    f"SELECT 1 AS present FROM {self._t('artifact')} "
                    "WHERE artifact_id = %s::uuid", [replaced]):
                out["skipped_replaces"].append(replaced)
                continue
            values = {"artifact_id": replaced, "disposition": "replaced",
                      "successor_artifact_id": out["output_ids"][k], "occurred_at": done_at}
            _set(values, "recorded_by", by)
            self._insert("artifact_disposition", values)
        return out

    def _current_file_row(self, artifact: Mapping) -> tuple[str | None, str | None, str]:
        """(active row, withdrawn row, path) of the file ARTIFACT describes.

        The path is compared as the database writes it,
        lab.fn_normalized_path(<given>), the one definition ('S1\\a.mat' is
        'S1/a.mat'); the third item is that text. trg_artifact_unique_active
        allows one active row per (root, path, checksum): that row (in
        lab.artifact_active) is the first item, or None. When the file has
        rows but none is active (retracted, or superseded by a correction
        that describes another file), the second item names the last of them
        and what became of it; otherwise it is None.
        """
        found = self._fetch(
            "SELECT p.relative_path, coalesce(v.artifact_id::text, '') AS artifact_id, "
            "CASE WHEN v.artifact_id IS NULL THEN 'none' WHEN v.is_current THEN 'active' "
            "WHEN v.is_retracted THEN 'retracted' ELSE 'superseded' END AS state, "
            "coalesce(v.superseded_by::text, '') AS superseded_by "
            f"FROM (SELECT {self._t('fn_normalized_path')}(%s) AS relative_path) p "
            f"LEFT JOIN {self._t('artifact_version')} v ON v.storage_root_id = %s "
            "AND v.relative_path = p.relative_path AND v.checksum = %s "
            "ORDER BY v.is_current DESC, (v.superseded_by IS NULL) DESC, "
            "v.created_at DESC, v.artifact_id",
            [artifact["relative_path"], artifact["storage_root_id"], artifact["checksum"]])
        first = found[0]
        path = first["relative_path"]
        if first["state"] == "active":
            return first["artifact_id"], None, path
        if first["state"] == "retracted":
            return None, f"artifact {first['artifact_id']}, which was retracted", path
        if first["state"] == "superseded":
            return None, (f"artifact {first['artifact_id']}, which was superseded by "
                          f"artifact {first['superseded_by']}"), path
        return None, None, path

    # ------------------------------------------------------------------
    # Provenance edges
    # ------------------------------------------------------------------
    def add_event_input(self, *, event_id: str, artifact_id: str, role: str | None = None,
                        if_exists: str = "error") -> bool:
        """Record that an event consumed an artifact (event_input edge).

        An edge that is already recorded is an error, or with
        if_exists="skip" is left as it is (the result is then False). Edges
        are immutable: a skipped edge keeps its own role.
        """
        V.check_member(if_exists, ("error", "skip"), "if_exists")
        values = {"event_id": V.check_uuid(event_id, "event_id"),
                  "artifact_id": V.check_uuid(artifact_id, "artifact_id")}
        _set(values, "role", V.as_text(role, "role"))
        if if_exists == "error":
            self._insert("event_input", values)
            return True
        return self._insert(
            "event_input", values, returning="event_id",
            suffix=" ON CONFLICT (event_id, artifact_id) DO NOTHING") is not None

    def get_event_inputs(self, *, event_id: str | None = None,
                         artifact_id: str | None = None) -> Rows:
        """The event <-> artifact consumption edges."""
        return self._select_from(
            "event_input", {"event_id": V.check_uuid(event_id, "event_id"),
                            "artifact_id": V.check_uuid(artifact_id, "artifact_id")},
            order_by="event_id, artifact_id")

    # ------------------------------------------------------------------
    # Retrieval
    # ------------------------------------------------------------------
    def get_events(self, *, event_id: str | None = None, event_type: str | None = None,
                   subject_id: str | None = None, session_id: str | None = None,
                   active_only: bool | None = None, limit: int | None = None,
                   tags: Any = None, any_tags: Any = None, not_tags: Any = None) -> Rows:
        """Base event rows, newest first (occurred_at DESC, event_id).

        By default only active rows are returned: events that have been
        neither superseded nor retracted. active_only=False reads
        lab.event_version instead, i.e. every version of every event, with
        the columns superseded_by, is_retracted and is_current.

        tags / any_tags / not_tags are a tag or a list of tags ("stage:raw",
        a bare tag such as "auditory_cortex", or a wildcard "ns:*"). A row
        is kept when it currently carries every tag in tags, at least one in
        any_tags (when given) and none in not_tags; the semantics are
        lab.fn_tag_match's. A token that names a namespace or tag that does
        not exist raises "tagFilterProblem" instead of matching nothing.
        """
        table = "event_active" if self._active(active_only) else "event_version"
        return self._select_from(
            table, {"event_id": V.check_uuid(event_id, "event_id"),
                    "event_type": V.as_text(event_type, "event_type"),
                    "subject_id": V.as_text(subject_id, "subject_id"),
                    "session_id": V.check_uuid(session_id, "session_id")},
            order_by="occurred_at DESC, event_id", limit=limit,
            where=self._tag_where("event", tags, any_tags, not_tags))

    def get_event_detail(self, *, event_id: str, active_only: bool | None = None) -> Rows:
        """A base event joined to its type-specific detail table (one row).

        Reads event_active unless active_only=False, so a superseded or
        retracted event is reported as not found ("eventNotFound") rather
        than returned as if it were current.
        """
        source = self._t("event_active" if self._active(active_only) else "event")
        event_id = V.check_uuid(event_id, "event_id")
        found = self._fetch(f"SELECT event_type FROM {source} WHERE event_id = %s::uuid",
                            [event_id])
        if not found:
            raise CarasLabDBError("eventNotFound", f"No event with id {event_id}.")
        table = self._t(V.detail_table(found[0]["event_type"]))
        # JOIN ... USING emits event_id and event_type once, then the other
        # lab.event columns, then the other detail columns.
        return self._fetch(
            f"SELECT * FROM {source} e JOIN {table} d USING (event_id, event_type) "
            "WHERE event_id = %s::uuid", [event_id])

    def _active(self, active_only: bool | None) -> bool:
        return self.use_active_views if active_only is None else bool(active_only)

    # ------------------------------------------------------------------
    # Retraction and the integrity report
    # ------------------------------------------------------------------
    def retract_event(self, event_id: str, reason: str, *,
                      retracted_by: str | None = None) -> int:
        """Withdraw an event that should never have been recorded; returns the retraction_id.

        A correction (supersede_event) replaces a statement of fact with a
        better one; a retraction withdraws a row that should not exist at
        all. The event stays in the database, but event_active -- and so the
        readers by default -- stop returning it. Only the current version of
        an event can be retracted, and only once. The files the event
        produced are not retracted with it: check_integrity reports them as
        artifact_producer_retracted until each is retracted or re-pointed.
        """
        return self._retract("event", event_id, reason, retracted_by)

    def retract_artifact(self, artifact_id: str, reason: str, *,
                         retracted_by: str | None = None) -> int:
        """Withdraw an artifact (file registration) made by mistake; returns the retraction_id.

        The row stays, and artifact_active -- so get_artifacts by default --
        stops returning it. Nothing on disk is touched.
        """
        return self._retract("artifact", artifact_id, reason, retracted_by)

    def _retract(self, kind: str, entity_id: Any, reason: Any, by: Any) -> int:
        if not isinstance(reason, str) or not reason.strip():
            raise CarasLabDBError(
                "reasonRequired",
                f"A reason is required to retract an {kind}: say why the row is withdrawn.")
        entity_id = V.check_uuid(entity_id, f"{kind}_id")
        if entity_id is None:
            raise V.invalid(f"{kind}_id is required.")
        return self._fetch(
            f"SELECT {self._t('fn_retract')}(%s, %s::uuid, %s, %s::uuid) AS retraction_id",
            [kind, entity_id, reason, self._by(by, "retracted_by")])[0]["retraction_id"]

    def get_retractions(self, *, kind: str | None = None, event_id: str | None = None,
                        artifact_id: str | None = None) -> Rows:
        """The retraction log, oldest first: which events and artifacts were withdrawn, and why."""
        V.check_member(kind, ("event", "artifact"), "kind")
        return self._select_from(
            "retraction", {"entity_kind": kind,
                           "event_id": V.check_uuid(event_id, "event_id"),
                           "artifact_id": V.check_uuid(artifact_id, "artifact_id")},
            order_by="retraction_id")

    def check_integrity(self) -> Rows:
        """The database's integrity report (lab.fn_check_integrity()).

        One row per finding, errors first: severity ('error' or 'warning'),
        check_name, subject (the id of the row concerned) and detail. No
        rows means nothing needs attention.
        """
        return self._fetch(
            f"SELECT severity, check_name, subject, detail "
            f"FROM {self._t('fn_check_integrity')}() "
            "ORDER BY (severity = 'error') DESC, severity, check_name, subject")


def _is_digest(text: str) -> bool:
    return 32 <= len(text) <= 128 and all(c in "0123456789abcdef" for c in text)


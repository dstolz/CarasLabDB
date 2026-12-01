"""Variables: user-defined named values on events, artifacts, subjects, sessions and projects."""

from __future__ import annotations

import decimal
import math
import numbers
from typing import Any

from . import _values as V
from ._errors import CarasLabDBError
from ._rows import Rows
from ._tags import _now


def _value_argument(name: str, value: Any) -> tuple[str, Any]:
    """The value argument of lab.fn_set_variable: ("p_number", number) or ("p_text", text).

    One finite number or one non-blank string; anything else raises
    "invalidVariableValue". A float is sent as the shortest decimal that
    reads back as the same double, so the numeric column stores the digits
    typed (71.9, not 71.900000000000006).
    """
    value = V.plain(value)
    if isinstance(value, bool):
        raise CarasLabDBError(
            "invalidVariableValue",
            f"Variable '{name}' takes one number or one string, not True / False.")
    if isinstance(value, decimal.Decimal):
        if not value.is_finite():
            raise CarasLabDBError(
                "invalidVariableValue",
                f"Variable '{name}' needs a finite number. Use unset_variable to clear a value.")
        return "p_number", value
    if isinstance(value, numbers.Integral):
        return "p_number", int(value)
    if isinstance(value, numbers.Real):
        number = float(value)
        if not math.isfinite(number):
            raise CarasLabDBError(
                "invalidVariableValue",
                f"Variable '{name}' needs a finite number; NaN and Inf are not stored. "
                "Use unset_variable to clear a value.")
        return "p_number", V.exact_number(number)
    if isinstance(value, str):
        if not value.strip():
            raise CarasLabDBError(
                "invalidVariableValue",
                f"Variable '{name}' needs a non-blank string. Use unset_variable to clear "
                "a value.")
        return "p_text", value
    raise CarasLabDBError(
        "invalidVariableValue",
        f"Variable '{name}' takes one number or one string, not a {type(value).__name__}.")


class Variables:
    """Mixin: lab.variable (definitions) and lab.variable_value (the value log)."""

    def set_variable(self, kind: str, entity_id: str, name: str, value: Any, *,
                     units: str | None = None, label: str | None = None,
                     description: str | None = None, note: str | None = None,
                     set_by: str | None = None) -> int:
        """Set a named value on an event, artifact, subject, session or project.

            db.set_variable("session", sid, "Probe Depth", 1200, units="um")
            db.set_variable("session", sid, "probe depth", 1350)      # an update
            db.set_variable("subject", "G-0421", "housing", "pair")   # a string

        NAME is canonicalised and validated locally (normalize_variable_name),
        so "Probe  Depth" and "probe depth" are one variable. VALUE is one
        finite number (int, float or decimal.Decimal) or one non-blank
        string. The write goes through lab.fn_set_variable: a variable used
        for the first time is defined on the spot -- as a number or as text
        according to VALUE -- with the units, label and description given
        here; for a variable that exists those three are not changed, a
        number where it holds text (or the reverse) is an error, and units
        that differ from its definition are an error. Setting a variable
        again is how it is updated: each call appends a row to the value log.

        Returns the value_id of the log row written.
        """
        V.check_kind(kind)
        name = V.normalize_variable_name(name)
        argument, bound = _value_argument(name, value)
        cast = "::numeric" if argument == "p_number" else "::text"
        return self._fetch(
            f"SELECT {self._t('fn_set_variable')}(%s, %s, %s, {argument} => %s{cast}, "
            "p_units => %s, p_label => %s, p_description => %s, p_note => %s, "
            "p_by => %s::uuid) AS value_id",
            [kind, V.as_text(entity_id, "entity_id"), name, bound,
             V.as_text(units, "units"), V.as_text(label, "label"),
             V.as_text(description, "description"), V.as_text(note, "note"),
             self._by(set_by, "set_by")])[0]["value_id"]

    def unset_variable(self, kind: str, entity_id: str, name: str, *, note: str | None = None,
                       set_by: str | None = None) -> int:
        """Clear a variable on a row; returns the value_id of the 'unset' row.

        The earlier values stay in the log (get_variables(history=True)).
        The database refuses to unset a variable the row has no current
        value for. To change a value, set it again with set_variable.
        """
        V.check_kind(kind)
        name = V.normalize_variable_name(name)
        return self._fetch(
            f"SELECT {self._t('fn_unset_variable')}(%s, %s, %s, %s, %s::uuid) AS value_id",
            [kind, V.as_text(entity_id, "entity_id"), name, V.as_text(note, "note"),
             self._by(set_by, "set_by")])[0]["value_id"]

    def get_variables(self, kind: str, entity_id: str, *, history: bool = False) -> Rows:
        """The variables of one event, artifact, subject, session or project.

        history=False (the default) reads lab.variable_current: one row per
        variable the row has a value for now, ordered by variable, with
        columns variable, label, value (the value as text, exact digits),
        value_num, value_text, units, value_type, note, set_at, set_by,
        set_login. history=True reads the lab.variable_value log: every
        'set' and 'unset' ever written for the row, oldest first, with
        columns value_id, variable, op, value (the value as text, exact
        digits; None for an 'unset'), value_num, value_text, note, set_at,
        set_by, set_login.
        """
        pk = V.ENTITY_PK[V.check_kind(kind)]
        where = f" WHERE x.entity_kind = %s AND x.{pk} = %s"
        params = [kind, V.as_text(entity_id, "entity_id")]
        if V.flag_or(history, False):
            return self._fetch(
                "SELECT x.value_id, x.variable, x.op, "
                "coalesce(x.value_text, x.value_num::text) AS value, x.value_num, x.value_text, "
                f"x.note, x.set_at, x.set_by, x.set_login FROM {self._t('variable_value')} "
                f"x{where} ORDER BY x.value_id", params)
        return self._fetch(
            "SELECT x.variable, x.label, x.value, x.value_num, x.value_text, x.units, "
            "x.value_type, x.note, x.set_at, x.set_by, x.set_login "
            f"FROM {self._t('variable_current')} x{where} ORDER BY x.variable", params)

    def get_variable_values(self, name: str, *, kind: str | None = None,
                            active_only: bool | None = None) -> Rows:
        """The current value of one variable on every row that has one.

        Reads lab.variable_current, ordered by entity_kind, entity_id:
        entity_kind, entity_id, value (text, exact digits), value_num,
        value_text, units, set_at. kind= keeps one kind of row. active_only
        (default: use_active_views) leaves out superseded and retracted
        events and artifacts; a correction carries its predecessor's values,
        so without it a corrected row would be listed twice.
        """
        name = V.normalize_variable_name(name)
        clauses, params = ["c.variable = %s"], [name]
        if V.is_provided(kind):
            clauses.append("c.entity_kind = %s")
            params.append(V.check_kind(kind))
        if self._active(active_only):
            clauses.append("(c.entity_kind <> 'event' OR c.event_id IN "
                           f"(SELECT event_id FROM {self._t('event_active')}))")
            clauses.append("(c.entity_kind <> 'artifact' OR c.artifact_id IN "
                           f"(SELECT artifact_id FROM {self._t('artifact_active')}))")
        return self._fetch(
            "SELECT c.entity_kind, c.entity_id, c.value, c.value_num, c.value_text, c.units, "
            f"c.set_at FROM {self._t('variable_current')} c WHERE {' AND '.join(clauses)} "
            "ORDER BY c.entity_kind, c.entity_id", params)

    def get_variable_definitions(self, *, name: str | None = None,
                                 include_retired: bool = False) -> Rows:
        """The defined variables, ordered by name.

        Columns name, label, description, units, value_type ('number' or
        'text'), applies_to (comma-separated text), retired_at, created_at,
        created_by. Retired variables are left out unless include_retired.
        """
        filters = {}
        if V.is_provided(name):
            filters["name"] = V.normalize_variable_name(name)
        extra = [] if V.flag_or(include_retired, False) else [("retired_at IS NULL", [])]
        clause, params = self._where(filters, extra)
        return self._fetch(
            "SELECT name, label, description, units, value_type, "
            "array_to_string(applies_to, ',') AS applies_to, retired_at, created_at, "
            f"created_by FROM {self._t('variable')}{clause} ORDER BY name", params)

    def define_variable(self, name: str, *, value_type: str = "number",
                        units: str | None = None, label: str | None = None,
                        description: str | None = None, applies_to: Any = None,
                        created_by: str | None = None) -> str:
        """Define a variable without setting it on anything; returns the canonical name.

        set_variable defines a variable on first use, so this is only needed
        to fix a variable's meaning ahead of the data: its value type
        ("number" or "text"), its units, and the kinds of row it may be set
        on (applies_to; default: all five). Defining a variable that already
        exists changes nothing, provided the value type and units asked for
        are the ones it has; otherwise the database raises an error.
        """
        name = V.normalize_variable_name(name)
        if value_type not in ("number", "text"):
            raise V.invalid(f"value_type must be one of: number, text (got '{value_type}').")
        kinds = V.applies_to(applies_to) if V.as_list(applies_to) else None
        self._fetch(
            f"SELECT {self._t('fn_define_variable')}(%s, %s, p_units => %s, p_label => %s, "
            "p_description => %s, p_applies_to => %s::text[], p_by => %s::uuid) AS name",
            [name, value_type, V.as_text(units, "units"), V.as_text(label, "label"),
             V.as_text(description, "description"), kinds,
             self._by(created_by, "created_by")])
        return name

    def update_variable_definition(self, name: str, *, label: str | None = None,
                                   description: str | None = None) -> None:
        """Edit a variable's label or description (lab.row_history records the change).

        The name never changes, and the value type and units are fixed once
        the variable has a value: for other units, define another variable.
        """
        name = V.normalize_variable_name(name)
        values = {}
        if V.is_provided(label):
            values["label"] = V.as_text(label, "label")
        if V.is_provided(description):
            values["description"] = V.as_text(description, "description")
        if self._update("variable", values, "name", name) == 0:
            raise CarasLabDBError("variableNotFound", f"No variable named {name}.")

    def retire_variable(self, name: str, *, retired: bool = True) -> None:
        """Retire a variable (no new values), or bring it back with retired=False.

        A variable is never renamed or deleted, because the value log refers
        to it by name. Rows keep the values they have, and a correction
        still carries them forward; set_variable refuses new ones. Retiring
        a variable that is already retired changes nothing.
        """
        retired = V.flag_or(retired, True)
        name = V.normalize_variable_name(name)
        found = self._fetch(
            f"SELECT (retired_at IS NOT NULL) AS is_retired FROM {self._t('variable')} "
            "WHERE name = %s", [name])
        if not found:
            raise CarasLabDBError("variableNotFound", f"No variable named {name}.")
        if found[0]["is_retired"] == V.flag_or(retired, True):
            return      # already in the requested state
        self._update("variable", {"retired_at": _now() if V.flag_or(retired, True) else None}, "name", name)




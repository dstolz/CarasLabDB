"""The result of a read: a list of rows that also knows its columns."""

from __future__ import annotations

import datetime
import decimal
from typing import Any, Iterable, Sequence


def _series(pd: Any, values: list, decimal_as_float: bool) -> Any:
    """One column as a pandas Series, typed from its values without a lossy detour.

    The type is chosen here and the values are handed to pandas as they are:
    letting pandas infer it from an object column passes whole numbers
    through float64 when a NULL is among them.
    """
    present = [v for v in values if v is not None]
    kinds = {type(v) for v in present}
    if decimal_as_float and decimal.Decimal in kinds and kinds <= {decimal.Decimal, int, float}:
        # Only a column that holds decimals: whole numbers stay Int64.
        values = [None if v is None else float(v) for v in values]
        kinds = {float}
    try:
        if not kinds:
            return pd.Series(values, dtype=object)
        if kinds == {bool}:
            return pd.Series(pd.array(values, dtype="boolean"))
        if kinds == {int}:
            return pd.Series(pd.array(values, dtype="Int64"))
        if kinds == {float}:
            if any(v != v for v in present):
                # The nullable type has one "missing" for NaN and NULL alike.
                # Keep them apart: plain float64 when there is no NULL, the
                # values themselves when there are both.
                return pd.Series(values, dtype=object if len(present) < len(values)
                                 else "float64")
            return pd.Series(pd.array(values, dtype="Float64"))
        if kinds == {str}:
            return pd.Series(pd.array(values, dtype="string"))
        if kinds == {datetime.datetime} and len({v.tzinfo for v in present}) == 1:
            series = pd.Series(values)
            if str(series.dtype).startswith("datetime64"):
                return series
    except (OverflowError, ValueError, TypeError):
        pass        # outside what the pandas type holds: keep the Python values
    return pd.Series(values, dtype=object)


class Rows(list):
    """Rows read from the database: a list of dicts, one per row.

    `columns` holds the column names in the order the database returned
    them, also when there are no rows (a plain list of dicts would lose
    them). Values are exactly what the database holds: a uuid is its text,
    `numeric` a decimal.Decimal, `timestamptz` a datetime with its zone,
    `bigint` an int, NULL is None.

        rows = db.get_artifacts(subject_id="G-0421")
        len(rows), rows.columns, rows[0]["relative_path"]
        rows.column("artifact_id")       # one column as a list
        df = rows.to_frame()             # a pandas DataFrame
    """

    def __init__(self, rows: Iterable[dict] = (), columns: Sequence[str] = ()):
        super().__init__(rows)
        self.columns = tuple(columns)

    def column(self, name: str) -> list:
        """The values of one column, in row order."""
        if name not in self.columns:
            raise KeyError(f"no column {name!r}; the columns are: {', '.join(self.columns)}")
        return [row[name] for row in self]

    def to_frame(self, *, decimal_as_float: bool = False):
        """The rows as a pandas DataFrame (needs pandas).

        Each column gets pandas' nullable type where that loses nothing:
        whole numbers become Int64 (never float, so a NULL does not turn
        9007199254740993 into 9007199254740992), booleans `boolean`, text
        `string`, float8 `Float64`, timestamps a zoned datetime column. A
        `numeric` column stays a column of decimal.Decimal, with its digits;
        pass decimal_as_float=True to get floats for arithmetic and plots,
        at double precision. Anything else (dates, JSON, mixed values) stays
        a column of the Python objects.
        """
        try:
            import pandas as pd
        except ImportError as exc:  # pragma: no cover - depends on the installation
            raise ImportError("Rows.to_frame() needs pandas (pip install pandas).") from exc
        data = {}
        for name in self.columns:
            data[name] = _series(pd, [row[name] for row in self], decimal_as_float)
        return pd.DataFrame(data, columns=list(self.columns))

    def __getitem__(self, index: Any):
        result = super().__getitem__(index)
        if isinstance(index, slice):
            return Rows(result, self.columns)
        return result

    def __repr__(self) -> str:
        return f"Rows({len(self)} row{'s' if len(self) != 1 else ''}, columns={list(self.columns)})"

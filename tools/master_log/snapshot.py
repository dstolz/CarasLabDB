"""A snapshot: what one read of the master log gave, saved before it is judged.

The file is one JSON object::

    {"format": "caraslabdb-master-log-snapshot/1",
     "read_at": "<UTC, ISO 8601>",       when the read began, by this computer's clock
     "response": <the API's answer, byte for byte>}

``master_log_<read_at>.json`` in ``--snapshot-dir``. It holds people's names
and is written readable by its owner only (on Windows: as the folder's
permissions say). Every number in it is kept as its text: nothing of the log
passes through a float.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import string
from dataclasses import dataclass

FORMAT = "caraslabdb-master-log-snapshot/1"


class SnapshotError(Exception):
    """A snapshot that cannot be used."""


@dataclass(frozen=True)
class Cell:
    """One cell. ``text`` is what the Sheet shows, whole and untouched."""
    text: str | None                 # formattedValue
    kind: str | None                 # stringValue, numberValue, boolValue, errorValue or None
    stored: str | None               # what it holds (effectiveValue), a number as its text
    entered: str | None              # stringValue, numberValue, ..., formulaValue, or None
    ref: str                         # "H12"

    @property
    def filled(self) -> bool:
        """Whether it shows anything (a formula that gives nothing does not)."""
        return self.text not in (None, "")

    @property
    def computed(self) -> bool:
        """A formula, or a cell a formula elsewhere fills (it has a value nobody typed)."""
        return self.entered == "formulaValue" or (self.entered is None and self.kind is not None)


@dataclass(frozen=True)
class Snapshot:
    title: str                       # the spreadsheet's
    read_at: datetime.datetime       # zoned
    sha256: str                      # of the file
    path: str
    tabs: dict                       # tab name -> list of rows, each a list of Cell


def column_name(index):
    """0 -> A, 26 -> AA."""
    name = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        name = string.ascii_uppercase[rest] + name
    return name


def save(folder, response, read_at):
    """Write the snapshot of RESPONSE (bytes) into FOLDER; returns its path."""
    if not os.path.isdir(folder):
        raise SnapshotError("the snapshot folder %s does not exist (it is not created)" % folder)
    head = '{"format": %s, "read_at": %s, "response": ' % (
        json.dumps(FORMAT), json.dumps(read_at.isoformat(timespec="microseconds")))
    data = head.encode("ascii") + response + b"}\n"
    stem = os.path.join(folder, "master_log_" + read_at.strftime("%Y%m%dT%H%M%S_%fZ"))
    temp = "%s.%d.tmp" % (stem, os.getpid())
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, stem + ".json")
    except OSError as exc:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise SnapshotError("the snapshot cannot be written: %s" % exc) from None
    return stem + ".json"


def _value(given):
    """(kind, text) of an ExtendedValue; (None, None) without one."""
    if not given:
        return None, None
    (kind, value), = given.items()
    if kind == "boolValue":
        return kind, "TRUE" if value else "FALSE"
    if kind == "errorValue":
        return kind, str(value.get("type")) if isinstance(value, dict) else str(value)
    return kind, value               # a number is its text: see load()


def load(path):
    """The Snapshot in the file at PATH."""
    try:
        with open(path, "rb") as src:
            data = src.read()
    except OSError as exc:
        raise SnapshotError("the snapshot cannot be read: %s" % exc) from None
    try:
        doc = json.loads(data.decode("utf-8"), parse_float=str, parse_int=str)
    except ValueError:
        raise SnapshotError("%s is not complete JSON: the answer was cut short or is no "
                            "answer of the Sheets API" % path) from None
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise SnapshotError("%s is not a snapshot (%s)" % (path, FORMAT))
    try:
        read_at = datetime.datetime.fromisoformat(doc["read_at"])
        if read_at.tzinfo is None:
            raise ValueError("read_at has no zone")
        response = doc["response"]
        title = response["properties"]["title"]
        if not isinstance(title, str):
            raise ValueError("no title")
        tabs = {}
        for sheet in response["sheets"]:
            name = sheet["properties"]["title"]
            grids = sheet.get("data", [])
            if name in tabs or len(grids) != 1 or grids[0].get("startRow") not in (None, "0") \
                    or grids[0].get("startColumn") not in (None, "0"):
                raise ValueError("tab %s is not one whole grid" % name)
            rows = []
            for r, row in enumerate(grids[0].get("rowData", []), 1):
                cells = []
                for c, raw in enumerate(row.get("values", [])):
                    kind, stored = _value(raw.get("effectiveValue"))
                    entered, _typed = _value(raw.get("userEnteredValue"))
                    cells.append(Cell(raw.get("formattedValue"), kind, stored, entered,
                                      "%s%d" % (column_name(c), r)))
                rows.append(cells)
            tabs[name] = rows
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise SnapshotError("%s does not have the shape of the Sheets API's answer (%s)"
                            % (path, exc)) from None
    return Snapshot(title, read_at, hashlib.sha256(data).hexdigest(), path, tabs)

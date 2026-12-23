"""A snapshot: what one read of the master log gave, saved before it is judged.

The file is one JSON object::

    {"format": "caraslabdb-master-log-snapshot/1",
     "read_at": "<UTC, ISO 8601>",       when the read began, by this computer's clock
     "response": <the API's answer, byte for byte>}

``master_log_<read_at>.json`` in ``--snapshot-dir``. It holds people's names
and is written readable by its owner only (on Windows: as the folder's
permissions say). Every number in it is kept as its text: nothing of the log
passes through a float.

An answer that is byte for byte the newest snapshot's is not saved again
(:func:`same_as_newest`): the run is made from that file, whose modification
time says when an answer of the Sheet was last found to be it.
:func:`prune` removes snapshots not read for a number of days.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import string
import time
from dataclasses import dataclass

FORMAT = "caraslabdb-master-log-snapshot/1"
_NAME = re.compile(r"master_log_\d{8}T\d{6}_\d{6}Z[.]json")
_ABANDONED = re.compile(r"master_log_\d{8}T\d{6}_\d{6}Z[.]\d+[.]tmp")
# The reports of report.py: what they name of a snapshot keeps it.
_REPORT = re.compile(r"\d{8}T\d{6}_\d{6}Z_master_log_\w+[.](csv|txt)")
_MARK = b', "response": '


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
    first_read_at: datetime.datetime | None = None   # set when the file is an earlier read's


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


def _answer_of(data):
    """The API's answer in the bytes of a snapshot file, or None for another file."""
    start = data.find(_MARK)
    if not data.startswith(b'{"format": ' + json.dumps(FORMAT).encode("ascii")) or start < 0 \
            or not data.endswith(b"}\n"):
        return None
    return data[start + len(_MARK):-2]


def same_as_newest(folder, response):
    """The newest snapshot of FOLDER when its answer is byte for byte RESPONSE, else None.
    A file that cannot be read is another answer: what was read is saved."""
    try:
        names = sorted(n for n in os.listdir(folder) if _NAME.fullmatch(n))
        if not names:
            return None
        path = os.path.join(folder, names[-1])
        with open(path, "rb") as src:
            held = _answer_of(src.read())
    except OSError:
        return None
    if held is None or hashlib.sha256(held).digest() != hashlib.sha256(response).digest():
        return None
    try:
        os.utime(path)               # read again today: its age counts from now
    except OSError:
        pass                         # it is the newest, so it is kept anyway
    return path


def _named_in_reports(report_dir, since):
    """(SHA-256s, snapshot names) the reports written since SINCE name. OSError when one
    cannot be read: what it names is then not known."""
    shas, names = set(), set()
    for name in os.listdir(report_dir):
        path = os.path.join(report_dir, name)
        if not _REPORT.fullmatch(name) or os.path.getmtime(path) < since:
            continue
        with open(path, encoding="utf-8", errors="replace") as src:
            text = src.read()
        shas.update(re.findall(r"\b[0-9a-f]{64}\b", text))
        names.update(_NAME.findall(text))
    return shas, names


def prune(folder, days, keep, report_dir=None, now=None):
    """Remove the snapshots of FOLDER not read for DAYS days (0: none). Kept whatever their
    age: the path KEEP, the newest, and any that a report of REPORT_DIR written within
    those days names. Returns (how many were removed, sentences about what could not be
    done); it raises nothing."""
    removed, problems = 0, []
    if not days:
        return removed, problems
    since = (time.time() if now is None else now) - days * 86400
    try:
        shas, named = set(), set()
        if report_dir and os.path.isdir(report_dir):
            shas, named = _named_in_reports(report_dir, since)
    except OSError as exc:
        return removed, ["no snapshot was removed, because a report could not be read (%s)"
                         % (exc.strerror or "error")]
    try:
        all_names = sorted(os.listdir(folder))
    except OSError as exc:
        return removed, ["the snapshot folder could not be listed (%s)" % (exc.strerror or "error")]
    snapshots = [n for n in all_names if _NAME.fullmatch(n)]
    for name in all_names:
        path = os.path.join(folder, name)
        abandoned = _ABANDONED.fullmatch(name)
        if not abandoned and (name not in snapshots[:-1] or name in named
                              or os.path.abspath(path) == os.path.abspath(keep)):
            continue
        try:
            # A part-written file of a run that stopped holds the log too: after a day.
            limit = (time.time() if now is None else now) - 86400 if abandoned else since
            if os.path.getmtime(path) >= limit:
                continue
            if not abandoned and shas:
                with open(path, "rb") as src:
                    if hashlib.sha256(src.read()).hexdigest() in shas:
                        continue
            os.remove(path)
            removed += not abandoned
        except FileNotFoundError:
            pass                     # another run removed it
        except OSError as exc:
            problems.append("%s could not be removed (%s)" % (name, exc.strerror or "error"))
    return removed, problems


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


def _member(holder, name, kind, where):
    """holder[NAME], of type KIND; ValueError naming the member at WHERE."""
    if not isinstance(holder, dict) or name not in holder:
        raise ValueError("there is no member %s%s" % (where, name))
    if not isinstance(holder[name], kind):
        raise ValueError("the member %s%s is not %s" % (
            where, name, {str: "a text", list: "a list", dict: "an object"}[kind]))
    return holder[name]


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
        read_at = datetime.datetime.fromisoformat(_member(doc, "read_at", str, ""))
        if read_at.tzinfo is None:
            raise ValueError("read_at has no zone")
        response = _member(doc, "response", dict, "")
        title = _member(_member(response, "properties", dict, ""), "title", str, "properties.")
        tabs = {}
        for s, sheet in enumerate(_member(response, "sheets", list, "")):
            at = "sheets[%d]." % s
            name = _member(_member(sheet, "properties", dict, at), "title", str, at + "properties.")
            grids = _member(sheet, "data", list, at) if "data" in sheet else []
            if name in tabs or len(grids) != 1 or grids[0].get("startRow") not in (None, "0") \
                    or grids[0].get("startColumn") not in (None, "0"):
                raise ValueError("tab %s is not one whole grid" % name)
            rows = []
            for r, row in enumerate(grids[0].get("rowData", []), 1):
                cells = []
                for c, raw in enumerate(row.get("values", [])):
                    ref = "%s%d" % (column_name(c), r)
                    shown = raw.get("formattedValue")
                    if shown is not None and not isinstance(shown, str):
                        raise ValueError("formattedValue of %s of tab %s is no text" % (ref, name))
                    try:
                        kind, stored = _value(raw.get("effectiveValue"))
                        entered, _typed = _value(raw.get("userEnteredValue"))
                    except (ValueError, TypeError, AttributeError):
                        raise ValueError("a value of %s of tab %s is no ExtendedValue"
                                         % (ref, name)) from None
                    cells.append(Cell(shown, kind, stored, entered, ref))
                rows.append(cells)
            tabs[name] = rows
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise SnapshotError("%s does not have the shape of the Sheets API's answer: %s"
                            % (path, exc)) from None
    return Snapshot(title, read_at, hashlib.sha256(data).hexdigest(), path, tabs)

"""The reconciliation: the snapshot against the database, cell by cell, both ways.

It shares neither the conversions nor the comparison of a sync: every mapped
cell's shown text is looked for among the texts PostgreSQL makes of the value
it stored (a day in each date form the Sheet uses), and the day of a date cell
is compared as well. Then every value the database holds for the log's columns
is looked for in the Sheet.

A cell is ``same``, ``absent``, or ``different``; a value with no cell is
``database_only``. An absent cell is explained when the CSV report of a sync
of the same cells (``--sync-report``) says it was refused, held or waits, with
the same text; a cell that is there but different never is.
"""

from __future__ import annotations

import collections
import csv
from dataclasses import dataclass

from . import log as log_module
from .report import csv_cell, uncsv

# What the database adds that is no cell: compared as part of the animal's id.
_NOT_CELLS = ("subject_born_on", "parents")


@dataclass
class Finding:
    what: str                        # absent, different, database_only, repeated
    kind: str
    key: str
    column: str
    sheet: str | None
    database: str | None
    why: str = ""                    # the stated reason of an absent cell; "" is none
    fails: bool = True


@dataclass
class Result:
    cells: collections.Counter       # (kind, field) -> filled, mapped cells
    same: collections.Counter
    findings: list

    @property
    def failing(self):
        return [f for f in self.findings if f.fails]


def read_reasons(path, sha256):
    """{(kind, key): {column: (sheet text, reason)}} of the CSV report of a sync of the
    snapshot SHA256; ValueError for any other file."""
    reasons = {}
    with open(path, encoding="utf-8", newline="") as src:
        reader = csv.DictReader(src)
        missing = {"outcome", "kind", "key", "column", "sheet", "detail",
                   "sqlstate", "snapshot"} - set(reader.fieldnames or ())
        if missing:
            raise ValueError("it is not the CSV report of a sync")
        for row in reader:
            if row["snapshot"] != sha256:
                raise ValueError("it is the report of another snapshot: give the one of the sync "
                                 "that wrote it with --from-snapshot")
            if row["outcome"] in ("refused", "held", "waits"):
                reasons.setdefault((row["kind"], uncsv(row["key"])), {})[uncsv(row["column"])] = (
                    row["sheet"], "%s: %s%s" % (row["outcome"], uncsv(row["detail"]),
                                                " [%s]" % row["sqlstate"] if row["sqlstate"]
                                                else ""))
    return reasons


def reconcile(snapshot, database, me, reasons=None):
    """The Result. ME is the sync's login."""
    reasons = reasons or {}
    sheet = {}                       # (kind, key, field) -> Cell
    dates = set()
    findings = []
    for tab, columns in log_module.COLUMNS.items():
        kind = log_module.KIND_OF[tab]
        place = [name for _h, name, _r in columns].index("id")
        dates |= {(kind, name) for _h, name, rule in columns if rule == "date"}
        for cells in snapshot.tabs[tab][1:]:
            if place >= len(cells) or not cells[place].filled:
                continue
            for (_header, name, _rule), cell in zip(columns, cells):
                if name is not None and cell.filled:
                    at = (kind, cells[place].text, name)
                    if at in sheet and sheet[at].text != cell.text:
                        findings.append(Finding("repeated", kind, at[1], _column(kind, name),
                                                cell.text, None,
                                                "another row has this id with %s"
                                                % sheet[at].text))
                    sheet.setdefault(at, cell)
    have = {}
    for kind, key, name, texts, day in database.read_back():
        at = (kind, key, name)
        if at in have and (kind, name) not in (("person", "id"), ("person", "role"),
                                               ("probe", "id"), ("probe", "n_channels")):
            findings.append(Finding("repeated", kind, key, _column(kind, name), None, texts[0],
                                    "the database has more than one"))
        elif at in have:
            have[at] = (have[at][0] + texts, None)
        else:
            have[at] = (texts, day)

    cells, same = collections.Counter(), collections.Counter()
    for at, cell in sheet.items():
        kind, key, name = at
        cells[kind, name] += 1
        texts, day = have.get(at, (None, None))
        if texts is None:
            why = _reason(reasons.get((kind, key), {}), (kind, key, "id") in have, kind, name,
                          cell.text)
            findings.append(Finding("absent", kind, key, _column(kind, name), cell.text, None,
                                    why, fails=not why))
            continue
        fits = cell.text in texts
        if fits and (kind, name) in dates and cell.kind == "numberValue":
            fits = str(log_module.serial_date(cell.stored)) == day
        if fits and kind == "animal" and name == "born_on":
            fits = _birth_agrees(sheet, have, key, day)
        if fits:
            same[kind, name] += 1
        else:
            findings.append(Finding("different", kind, key, _column(kind, name), cell.text,
                                    texts[0]))

    breeders = {cell.text: (key, name) for (kind, key, name), cell in sheet.items()
                if kind == "pair" and name in ("dam_subject_id", "sire_subject_id")}
    titles = {cell.text for (kind, _k, name), cell in sheet.items()
              if kind == "animal" and name == "project"}
    own = {log_module.UNASSIGNED, log_module.COLONY}
    others = database.created_by_others("project", "name", me)
    for at, (texts, _day) in have.items():
        kind, key, name = at
        if at in sheet or name in _NOT_CELLS:
            continue
        if kind == "breeder":
            if key in breeders:      # its pair's cell says it, and the column its sex
                pair, column = breeders[key]
                sex = "F" if column == "dam_subject_id" else "M"
                if name == "sex" and texts != [sex]:
                    findings.append(Finding("different", "pair", pair, _column("pair", column),
                                            "%s, so %s" % (key, sex), "%s is %s" % (key, texts[0])))
                continue
            kind = "animal"
        note = ""
        if kind in ("person", "probe"):
            if (kind, key, "id") not in sheet and name != "id":
                continue             # said once, by its name
            note = "" if (kind, key, "id") in sheet else "not in the log; the list is not the log's"
        elif kind in ("virus", "rig"):
            if key in database.created_by_others(kind, "name", me):
                note = "added by another login, or set inactive"
        elif kind == "project":
            if name == "id" and (key in own or key in titles):
                continue
            if (kind, key, "id") not in sheet and key not in titles and key in others:
                if name != "id":
                    continue
                note = "added by another login, or set inactive"
        findings.append(Finding("database_only", kind, key, _column(kind, name), None, texts[0],
                                note, fails=not note))
    return Result(cells, same, findings)


def _birth_agrees(sheet, have, key, day):
    """The subject's own date of birth is its birth's, and the birth's parents its pair's."""
    subject = have.get(("animal", key, "subject_born_on"), (None, None))[1]
    pair = sheet.get(("animal", key, "pair"))
    parents = [sheet.get(("pair", pair.text, f)) if pair else None
               for f in ("dam_subject_id", "sire_subject_id")]
    said = " x ".join(p.text if p else "?" for p in parents)
    return subject == day and have.get(("animal", key, "parents"), ([None], None))[0][0] == said


def _reason(said, there, kind, name, text):
    """The reason a sync's report states for an absent cell, or ''. THERE: its record is in the
    database, so only what the report says of the cell itself explains it."""
    if not there:
        return said[""][1] if "" in said else next(iter(said.values()), ("", ""))[1]
    mine = said.get(_column(kind, name))
    if mine and mine[0] == csv_cell(text):
        return mine[1]
    if mine is None and name == "method":     # the endpoint is one record, named by its date
        return said.get(_column(kind, "died_on"), ("", ""))[1]
    return ""


def _column(kind, name):
    if name in _NOT_CELLS:
        name = {"subject_born_on": "born_on", "parents": "pair"}[name]
    return log_module.header_name(log_module.TAB_OF.get(kind, log_module.ANIMALS), name)

"""The reports of the master log sync: a CSV and a text file per run, and the log line.

``<time>_master_log_<command>.csv`` and ``.txt`` in ``--report-dir``. They
quote the log -- names and notes among it -- so the folder belongs on the
server only.

CSV of ``check`` and ``sync`` (:data:`COLUMNS`), UTF-8 with a header row, a
line for every record or cell something is said about:

``outcome``   ``added`` / ``changed`` (in a dry run and by ``check``: what a
              sync would send), ``refused`` (by the database), ``held`` (the
              tool cannot take it as it is), ``waits`` (for a record that is
              refused or held), ``reported`` (a difference that is a person's
              to decide), ``note`` (nothing to do)
``kind``, ``key``   the record: ``animal`` and its id, ``litter``, ``pair``,
              ``breeder``, ``project``, ``protocol``, ``person``, ``probe``, ``virus``, ``rig``,
              ``variable`` (a definition), ``row`` (one without an id)
``column``    the Sheet's column; empty for the whole record
``sheet``, ``database``   what each says (for a change: the new and the old)
``detail``    the sentence for people; for ``refused`` the database's message
``sqlstate``  of a refusal
``cell``      where in the Sheet
``snapshot``  the SHA-256 of the snapshot the run was made from

CSV of ``verify``: ``what`` (``absent``, ``different``, ``database_only``,
``repeated``), ``fails``, ``kind``, ``key``, ``column``, ``sheet``,
``database``, ``why``.

A text a spreadsheet would run as a formula has one ``'`` in front, as in the
dashboard's exports.
"""

from __future__ import annotations

import collections
import csv
import datetime
import os
import re

COLUMNS = ("outcome", "kind", "key", "column", "sheet", "database", "detail", "sqlstate", "cell",
           "snapshot")
VERIFY_COLUMNS = ("what", "fails", "kind", "key", "column", "sheet", "database", "why")
_SHOWN = 200                         # lines of one heading in the text report
_TITLES = (
    ("refused", "Refused by the database (correct the Sheet)"),
    ("held", "Held: cannot be taken as it is"),
    ("waits", "Waiting for a record above"),
    ("reported", "Differences a person decides (nothing was written)"),
    ("changed", "Changed"),
    ("added", "Added"),
    ("note", "Notes"),
)
_PLAIN_NUMBER = re.compile(r"-?(0|[1-9][0-9]*)([.][0-9]+)?")


def csv_cell(text):
    if text is None:
        return ""
    if text[:1] in ("=", "@", "\t", "\r") or (text[:1] in ("+", "-")
                                              and not _PLAIN_NUMBER.fullmatch(text)):
        return "'" + text
    return text


def uncsv(text):
    return text[1:] if text[:1] == "'" and csv_cell(text[1:]) == text else text


def _write(folder, stem, header, rows, text):
    os.makedirs(folder, exist_ok=True)
    paths = [os.path.join(folder, stem + ext) for ext in (".csv", ".txt")]
    with open(paths[0], "w", encoding="utf-8", newline="") as out:
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(header)
        writer.writerows([csv_cell(c) for c in row] for row in rows)
    with open(paths[1], "w", encoding="utf-8", newline="\n") as out:
        out.write(text)
    return paths


def _one_line(text):
    """TEXT on one line, a line end and a tab visible; its spaces as they are."""
    return text.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")


def counts(items):
    """'12 added (9 animal, 3 litter), 1 refused (1 project)'."""
    by = collections.OrderedDict()
    for outcome, _title in _TITLES:
        kinds = collections.Counter(i.kind for i in items if i.outcome == outcome)
        if kinds:
            by[outcome] = "%d %s" % (sum(kinds.values()), outcome)
    return ", ".join(by.values()) or "nothing to do"


def text_of(head, items, conversions, same):
    out = list(head) + [""]
    kinds = list(dict.fromkeys(i.kind for i in items))
    outcomes = [o for o, _t in _TITLES if any(i.outcome == o for i in items)]
    if items:
        out.append("%-10s" % "" + "".join("%10s" % o for o in outcomes))
        for kind in kinds:
            n = collections.Counter(i.outcome for i in items if i.kind == kind)
            out.append("%-10s" % kind + "".join("%10s" % (n[o] or "") for o in outcomes))
        out.append("")
    out.append("Found in the database as the Sheet has them: %d value(s)" % sum(same.values()))
    out.append("Cells read by a rule: " + (", ".join(
        "%s %d" % (rule, n) for rule, n in sorted(conversions.items())) or "none"))
    for outcome, title in _TITLES:
        mine = [i for i in items if i.outcome == outcome]
        if not mine:
            continue
        out += ["", "%s (%d)" % (title, len(mine))]
        for i in mine[:_SHOWN]:
            line = "  %s \"%s\"" % (i.kind, _one_line(i.key))
            if i.column:
                line += ", " + i.column
            if outcome in ("added", "changed") and i.sheet is not None:
                was = "nothing" if i.database is None else "\"%s\"" % _one_line(i.database)
                line += ": " + (was + " -> " if outcome == "changed" else "") \
                    + "\"%s\"" % _one_line(i.sheet)
            if i.detail:
                line += ": " + _one_line(i.detail)
            if i.sqlstate:
                line += " [SQLSTATE %s]" % i.sqlstate
            out.append(line + (" (%s)" % i.cell if i.cell else ""))
        if len(mine) > _SHOWN:
            out.append("  ... and %d more (see the CSV)" % (len(mine) - _SHOWN))
    return "\n".join(out) + "\n"


def write(folder, stem, items, sha256, text):
    return _write(folder, stem, COLUMNS,
                  [[getattr(i, c) for c in COLUMNS[:-1]] + [sha256] for i in items], text)


def verify_text(head, result, column_of):
    out = list(head) + ["", "%-10s%-36s%8s%8s%8s%8s" % (
        "", "column", "cells", "same", "absent", "differ")]
    absent = collections.Counter()
    differ = collections.Counter()
    for f in result.findings:
        absent[f.kind, f.column] += f.what == "absent"
        differ[f.kind, f.column] += f.what == "different"
    for (kind, name), n in result.cells.items():
        column = column_of(kind, name)
        out.append("%-10s%-36s%8d%8d%8d%8d" % (kind, column, n, result.same[kind, name],
                                               absent[kind, column], differ[kind, column]))
    out.append("%-46s%8d%8d%8d%8d" % ("total", sum(result.cells.values()),
                                      sum(result.same.values()), sum(absent.values()),
                                      sum(differ.values())))
    for title, chosen in (
            ("Not as the Sheet has it", [f for f in result.findings if f.fails]),
            ("Absent, for a stated reason", [f for f in result.findings
                                             if not f.fails and f.what == "absent"]),
            ("In the database only, not the log's", [f for f in result.findings
                                                     if not f.fails and f.what != "absent"])):
        if not chosen:
            continue
        out += ["", "%s (%d)" % (title, len(chosen))]
        for f in chosen[:_SHOWN]:
            out.append("  %s: %s \"%s\", %s: Sheet %s, database %s%s" % (
                f.what, f.kind, _one_line(f.key), f.column,
                "has nothing" if f.sheet is None else "\"%s\"" % _one_line(f.sheet),
                "has nothing" if f.database is None else "\"%s\"" % _one_line(f.database),
                "; " + _one_line(f.why) if f.why else ""))
        if len(chosen) > _SHOWN:
            out.append("  ... and %d more (see the CSV)" % (len(chosen) - _SHOWN))
    return "\n".join(out) + "\n"


def write_verify(folder, stem, result, text):
    return _write(folder, stem, VERIFY_COLUMNS, [
        [f.what, "yes" if f.fails else "no", f.kind, f.key, f.column, f.sheet, f.database, f.why]
        for f in result.findings], text)


def log_line(path, text):
    """Append one line (local time, then TEXT) to the log file, as tools/backup_lab.py does."""
    if not path:
        return
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(path, "a", encoding="utf-8") as out:
        out.write("%s %s\n" % (stamp, text))

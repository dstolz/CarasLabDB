"""What the master log must look like, and what its cells say.

Database-free: :func:`read` turns a snapshot into records keyed by their ids,
each value as text, and lists the preconditions that do not hold (ids that
are formulas, an id twice, other headers). Any of those stops the run before a
write.

**As written.** A text cell is the text the Sheet shows, whole: no trimming,
case folding or padding. The conversions, each exact:

``date``    A stored serial (days since 1899-12-30, a whole number) whose
            shown text is that same day in one of :data:`DATE_FORMATS`; or a
            text cell that is a day in one of those with a four-digit year.
            A two-digit year is taken only beside a serial, which says which
            century is meant.
``count``   Plain digits (``0`` or no leading zero), and the stored value is
            that number.
``text``    The text shown. A cell that holds a number is taken only when it
            shows exactly the digits it holds (``12``, not ``12.0`` shown for
            ``11.96``, nor a date the Sheet made of ``5-6``); an error
            (``#N/A``) is no value.

A cell that fits no rule is a problem of its record, which then waits
(:attr:`Record.problems`); its value is None, which never means that the cell
is blank. The other records go on.
"""

from __future__ import annotations

import collections
import datetime
import re
from dataclasses import dataclass, field

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")

ANIMALS, LITTERS, PAIRS = "Master Animal Log", "Breeding Log", "Breeder Pairs"
PROTOCOLS, PEOPLE, PROBES, PROJECTS = "Protocols", "Personnel", "Electrodes", "Experiments"
VIRUSES, RIGS = "Viruses", "Rigs"

# The columns of each tab, in order: (header as the Sheet has it, field, rule).
# The header row must be exactly this. rule None: derived by the Sheet from
# other cells and not imported; "same": derived, and compared with the record
# it is derived from. The first column of Breeder Pairs has no header.
COLUMNS = {
    ANIMALS: (
        ("SUBJ-ID", "id", "text"),
        ("Unique Litter ID", "litter", "text"),
        ("Parent Breeder Pair", "pair", "same"),
        ("Breeder Litter #", "litter_number", "same"),
        ("Date of Birth", "born_on", "date"),
        ("Sex", "sex", "text"),
        ("Marking", "marking", "text"),
        ("Protocol Number", "protocol", "text"),
        ("Lab Member", "lab member", "text"),
        ("\nExperiment", "project", "text"),
        ("Data Log #", None, None),
        ("Current Age", None, None),
        ("Date of Death", "died_on", "date"),
        ("Manner of Death", "method", "text"),
        ("Slide Box", "slide box", "text"),
        ("Housed with which non-littermates?", "housed with which non-littermates", "text"),
        ("Notes", "notes", "text")),
    LITTERS: (
        ("Breeder pair ID", "pair_code", "text"),
        ("Unique Litter ID", "id", "text"),
        ("Dam ID", "dam", "same"),
        ("Sire ID", "sire", "same"),
        ("Litter Number", "litter_number", "count"),
        ("Litter Date of Birth", "born_on", "date"),
        ("Current Age", None, None),
        ("Number of Pups", "n_pups", "count"),
        ("Date of Wean", "scheduled_wean_on", "date"),
        ("Claimed by", "claimed_by", "text"),
        ("Notes", "notes", "text")),
    PAIRS: (
        (None, "id", "text"),
        ("Dam ID", "dam_subject_id", "text"),
        ("Sire ID", "sire_subject_id", "text"),
        ("Date of Arrival", "arrived_on", "date"),
        ("Date Retired", "retired_on", "date"),
        ("Notes", "notes", "text")),
    PROTOCOLS: (
        ("Protocol Number", "id", "text"),
        ("Protocol Title", "title", "text"),
        ("Protocol Description", "description", "text"),
        ("Approval Date", "approved_on", "date"),
        ("Expiration date", "expires_on", "date")),
    PEOPLE: (("Lab Member", "id", "text"), ("Position", "role", "text")),
    PROBES: (("Electrode Types", "id", "text"), ("Channel Count", "n_channels", "count")),
    VIRUSES: (("Virus", "id", "text"),),
    RIGS: (("Experimental Rig", "id", "text"),),
    PROJECTS: (("Experiment Title", "id", "text"), ("Data Log #", "data log number", "text")),
}
TABS = tuple(COLUMNS)

# Record kinds, in the order they are written: each needs only those before it.
KIND_OF = {PEOPLE: "person", PROBES: "probe", VIRUSES: "virus", RIGS: "rig",
           PROTOCOLS: "protocol", PROJECTS: "project", PAIRS: "pair", LITTERS: "litter",
           ANIMALS: "animal"}
TAB_OF = {kind: tab for tab, kind in KIND_OF.items()}

# The columns whose cells must be typed values: an id a formula gives is a row
# number, so deleting or sorting a row gives every animal below it another id.
FROZEN = {ANIMALS: ("id",), LITTERS: ("id",), PAIRS: ("id", "dam_subject_id", "sire_subject_id")}

# Subject variables holding a column's text as written: name -> header.
SUBJECT_VARIABLES = {
    "marking": "Marking",
    "lab member": "Lab Member",
    "slide box": "Slide Box",
    "housed with which non-littermates": "Housed with which non-littermates?",
}
PROJECT_VARIABLES = {"data log number": "Data Log #"}

# Projects the log has no title for: animals with a blank Experiment, breeders.
UNASSIGNED, COLONY = "Unassigned", "Breeding colony"


def header_name(tab, name):
    """The header of field NAME of TAB, as one line."""
    for header, fld, _rule in COLUMNS[tab]:
        if fld == name:
            return "(first column)" if header is None else header.strip()
    raise KeyError(name)


# ---------------------------------------------------------------------------
# conversions
# ---------------------------------------------------------------------------
# name -> (pattern, how that day is written). The pattern only finds the day;
# what decides is that the day written this way is the cell's text.
DATE_FORMATS = {
    "YYYY-Mon-DD": (r"(?P<y>\d{4})-(?P<b>[A-Z][a-z]{2})-(?P<d>\d{2})",
                    lambda d: "%04d-%s-%02d" % (d.year, MONTHS[d.month - 1][:3], d.day)),
    "M/D/YYYY": (r"(?P<m>\d{1,2})/(?P<d>\d{1,2})/(?P<y>\d{4})",
                 lambda d: "%d/%d/%04d" % (d.month, d.day, d.year)),
    "MM/DD/YYYY": (r"(?P<m>\d{2})/(?P<d>\d{2})/(?P<y>\d{4})",
                   lambda d: "%02d/%02d/%04d" % (d.month, d.day, d.year)),
    "Month D, YYYY": (r"(?P<b>[A-Z][a-z]+) (?P<d>\d{1,2}), (?P<y>\d{4})",
                      lambda d: "%s %d, %04d" % (MONTHS[d.month - 1], d.day, d.year)),
    # A two-digit year: only beside a stored serial.
    "M/D/YY": (None, lambda d: "%d/%d/%02d" % (d.month, d.day, d.year % 100)),
    "MM/DD/YY": (None, lambda d: "%02d/%02d/%02d" % (d.month, d.day, d.year % 100)),
}
_DAY_ZERO = datetime.date(1899, 12, 30)


def serial_date(stored):
    """The day of a stored serial (its digits as text), or None."""
    if not re.fullmatch(r"\d{1,7}", stored or ""):
        return None
    try:
        return _DAY_ZERO + datetime.timedelta(days=int(stored))
    except OverflowError:
        return None


def read_date(cell):
    """(day, name of the format, problem) of a date cell that is filled."""
    if cell.kind == "errorValue":
        return None, None, "it is an error (%s), not a date" % cell.text
    if cell.kind == "numberValue":
        day = serial_date(cell.stored)
        if day is None:
            return None, None, "it holds %s, which is no whole day" % cell.stored
        for name, (_pattern, write) in DATE_FORMATS.items():
            if write(day) == cell.text:
                return day, name, None
        return None, None, ("it shows \"%s\" and holds the day %s: the two must be one day in a "
                            "known form (%s)" % (cell.text, day.isoformat(),
                                                 ", ".join(DATE_FORMATS)))
    if cell.kind == "stringValue":
        for name, (pattern, write) in DATE_FORMATS.items():
            found = re.fullmatch(pattern, cell.text) if pattern else None
            if not found:
                continue
            part = found.groupdict()
            try:
                month = int(part["m"]) if "m" in part else 1 + [
                    m for m in range(12) if MONTHS[m] == part["b"]
                    or name == "YYYY-Mon-DD" and MONTHS[m][:3] == part["b"]][0]
                day = datetime.date(int(part["y"]), month, int(part["d"]))
            except (ValueError, IndexError):
                continue
            if write(day) == cell.text:
                return day, name + " (text)", None
    return None, None, "\"%s\" is not a date in a known form (%s)" % (
        cell.text, ", ".join(n for n, f in DATE_FORMATS.items() if f[0]))


def _digits(stored):
    """A stored number's text as the Sheet would show it plainly: 12.0 as 12."""
    return stored[:-2] if stored and re.fullmatch(r"-?\d+\.0", stored) else stored


def read_count(cell):
    """(digits, problem) of a whole-number cell that is filled."""
    if cell.kind not in ("numberValue", "stringValue") \
            or not re.fullmatch(r"0|[1-9][0-9]*", cell.text) or _digits(cell.stored) != cell.text:
        return None, "\"%s\" is not a plain whole number" % cell.text
    return cell.text, None


def read_text(cell):
    """(text, problem) of a text cell that is filled."""
    if cell.kind == "errorValue":
        return None, "it is an error (%s), not a value" % cell.text
    if _digits(cell.stored) != cell.text:
        return None, ("it shows \"%s\" and holds %s: a cell that does not show what it holds is "
                      "not taken" % (cell.text, cell.stored))
    return cell.text, None


# ---------------------------------------------------------------------------
# records
# ---------------------------------------------------------------------------
@dataclass
class Record:
    kind: str
    key: str
    row: int
    values: dict                     # field -> text (a day as YYYY-MM-DD) or None
    cells: dict                      # field -> Cell, the filled ones
    problems: list = field(default_factory=list)     # (field or None, sentence)
    again: list = field(default_factory=list)        # other rows of a list with the same line

    def get(self, name):
        return self.values.get(name)

    def shown(self, name):
        """The cell's text, or None."""
        cell = self.cells.get(name)
        return cell.text if cell else None

    def unreadable(self, name):
        """Whether the cell is filled and no rule reads it."""
        return any(name == field_name for field_name, _why in self.problems)

    def ref(self, name):
        cell = self.cells.get(name)
        return "%s!%s" % (TAB_OF[self.kind], cell.ref) if cell else "%s row %d" % (
            TAB_OF[self.kind], self.row)


@dataclass
class Log:
    records: dict                    # kind -> {key: Record}, in the Sheet's order
    stops: list                      # the preconditions that do not hold
    loose: list                      # (tab, row, sentence): a filled row without an id, ...
    conversions: collections.Counter  # rule -> cells


def _headers(tab, rows, stops):
    want = [h for h, _f, _r in COLUMNS[tab]]
    have = [c.text if c.filled else None for c in (rows[0] if rows else [])]
    while len(have) > len(want) and have[-1] is None:
        have.pop()
    have += [None] * (len(want) - len(have))
    if have == want:
        return True
    for i in range(max(len(want), len(have))):
        a = want[i] if i < len(want) else None
        b = have[i] if i < len(have) else None
        if a != b:
            stops.append("tab %s: column %d is headed %s, not %s: a column was renamed, moved, "
                         "added or removed" % (tab, i + 1, repr(b) if b else "with nothing",
                                               repr(a) if a else "with nothing"))
            break                    # the first one: those after it follow from it
    return False


def fold(text):
    """Case of A-Z folded, as lab.subject's unique index folds an id."""
    return re.sub("[A-Z]", lambda m: m.group().lower(), text)


def _some(refs):
    refs = list(refs)
    return ", ".join(refs[:5]) + (" and %d more" % (len(refs) - 5) if len(refs) > 5 else "")


def read(snapshot):
    """The Log in SNAPSHOT."""
    stops, loose = [], []
    conversions = collections.Counter()
    records = {kind: {} for kind in KIND_OF.values()}
    for tab, columns in COLUMNS.items():
        kind = KIND_OF[tab]
        rows = snapshot.tabs.get(tab)
        if rows is None:
            stops.append("there is no tab %s" % tab)
            continue
        if not _headers(tab, rows, stops):
            continue
        formulas = {name: [] for name in FROZEN.get(tab, ())}
        rejected = collections.defaultdict(list)     # key -> records met a second time
        for r, cells in enumerate(rows[1:], 2):
            filled = {columns[c][1] or c: cell for c, cell in enumerate(cells[:len(columns)])
                      if cell.filled}
            for cell in cells[len(columns):]:
                if cell.filled:
                    loose.append((tab, r, "cell %s is in no known column: not imported"
                                  % cell.ref))
            for name in formulas:
                if name in filled and filled[name].computed:
                    formulas[name].append(filled[name].ref)
            typed = [c for name, c in filled.items() if isinstance(name, str) and not c.computed]
            if "id" not in filled:
                if typed:
                    loose.append((tab, r, "the row has no %s: not imported"
                                  % header_name(tab, "id")))
                continue
            key, problem = read_text(filled["id"])
            if problem:
                loose.append((tab, r, "the row's id cannot be read: %s" % problem))
                continue
            record = Record(kind, key, r, {}, {})
            for header, name, rule in columns:
                if name is None:
                    continue
                cell = filled.get(name)
                if cell is None:
                    record.values[name] = None
                    continue
                record.cells[name] = cell
                if rule == "date":
                    day, form, problem = read_date(cell)
                    if problem:
                        record.problems.append((name, problem))
                    else:
                        conversions["date: " + form] += 1
                    record.values[name] = day.isoformat() if day else None
                    continue
                value, problem = (read_count if rule == "count" else read_text)(cell)
                if problem:
                    record.problems.append((name, problem))
                elif rule == "count":
                    conversions["whole number"] += 1
                record.values[name] = value
            if key in records[kind]:
                rejected[key].append(record)
            else:
                records[kind][key] = record
        for name, refs in formulas.items():
            if refs:
                stops.append("tab %s: %s is given by a formula in %d cell(s) (%s): an id must be "
                             "a typed value, or deleting a row gives every record below it "
                             "another id. Freeze the column (paste its values only)"
                             % (tab, header_name(tab, name), len(refs), _some(refs)))
        _repeated(tab, kind, records[kind], rejected, stops)
    _breeders(records, stops)
    return Log(records, stops, loose, conversions)


def _repeated(tab, kind, found, rejected, stops):
    """Ids that name two rows. An animal's, litter's or pair's stops the run; the same line
    twice in a list is one record, and two different lines of one name hold it."""
    if tab in FROZEN:
        by_fold = collections.defaultdict(list)
        for key, record in found.items():
            by_fold[fold(key)].append((key, record.ref("id")))
        for key, again in rejected.items():
            by_fold[fold(key)].extend((key, r.ref("id")) for r in again)
        for same in by_fold.values():
            if len(same) > 1:
                stops.append("tab %s: the id %s is in more than one row (%s)" % (
                    tab, " = ".join(dict.fromkeys(k for k, _ in same)),
                    _some(ref for _k, ref in same)))
        return
    for key, again in rejected.items():
        first = found[key]
        first.again = [r.row for r in again]
        if any(r.values != first.values for r in again):
            first.problems.append((None, "it is listed more than once with different entries "
                                         "(rows %s)" % _some(str(r.row) for r in [first] + again)))


def _breeders(records, stops):
    """A dam or sire is one animal of one pair: its id is not used twice."""
    seen = collections.defaultdict(list)
    for record in records["pair"].values():
        for name in ("dam_subject_id", "sire_subject_id"):
            if record.get(name) is not None:
                seen[fold(record.get(name))].append((record.get(name), record.ref(name)))
    for same in seen.values():
        if len(same) > 1:
            stops.append("tab %s: the id %s is in more than one cell (%s)" % (
                PAIRS, " = ".join(dict.fromkeys(k for k, _ in same)), _some(r for _k, r in same)))

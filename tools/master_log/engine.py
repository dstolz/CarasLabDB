"""What a sync does: adds, changes, holds and reports. ``check`` is the same without writes.

The Sheet takes precedence, but only over what the sync itself wrote. Records
are keyed by their ids. For each cell that is mapped:

* not in the database: added;
* there and the same text: left, nothing is written;
* different, and the value in the database is the sync's own: changed through
  the database's own correction path, so the old value stays (row_history, a
  superseding event, the value log, a new protocol assignment);
* different, and written, changed or withdrawn in the database by another
  login: reported, nothing written;
* different, and written after this snapshot was read (an old snapshot run
  again): reported, nothing written;
* a value the Sheet no longer has, a row it no longer has: reported;
* what identifies a record (an animal's sex, litter or date of birth; a
  litter's pair, number or date of birth; a pair's dam or sire): reported, and
  nothing at all is written for that record. More of them in one run than the
  limit means that rows have shifted: :class:`Shifted`, before any write.

A record the database refuses, or one with a cell no rule can read, waits, and
so does every record that needs it. An unreadable cell is neither a removal nor
another value. What the database is known to refuse by a read (a protocol that
is not registered, a text its CHECK does not take) is reported and not sent.
"""

from __future__ import annotations

import collections
import uuid
from dataclasses import dataclass

from . import database as db_module
from . import log as log_module
from .database import By, Moved, Refused, Value

# uuid5(NAMESPACE_DNS, "caraslabdb-master-log-sync"). Never changes: an animal's birth and death have the same event id whichever
# run writes them, so a run after a lost answer finds its own row.
NAMESPACE = uuid.UUID("b35c5490-6752-5545-bcba-114b88d0b064")

# What an item says. ADDED and CHANGED are what a sync did (or, in a dry run,
# would do); NOTE is information; the others need a person (exit 1).
ADDED, CHANGED, REFUSED, HELD, WAITS, REPORTED, NOTE = (
    "added", "changed", "refused", "held", "waits", "reported", "note")
NEEDS_A_PERSON = (REFUSED, HELD, WAITS, REPORTED)

_TABLE = {"pair": "breeder_pair", "litter": "litter", "protocol": "protocol"}
_IDENTITY = {"pair": ("dam_subject_id", "sire_subject_id"),
             "litter": ("pair_code", "litter_number", "born_on"), "protocol": ()}


def event_id(kind, subject_id):
    return str(uuid.uuid5(NAMESPACE, "%s:%s" % (kind, subject_id)))


@dataclass(frozen=True)
class Item:
    outcome: str
    kind: str                        # person, probe, protocol, project, breeder, pair, ...
    key: str
    column: str = ""                 # the Sheet's header; "" for the whole record
    sheet: str | None = None
    database: str | None = None
    detail: str = ""
    sqlstate: str | None = None
    cell: str = ""                   # "Master Animal Log!H12"


class Shifted(Exception):
    """More records changed identity than one run may hold. Nothing was written."""


def texts_to_judge(log):
    """The texts of LOG a sync may send to the columns of database.JUDGED."""
    animals, projects = log.records["animal"].values(), log.records["project"].values()
    return {
        ("variable_value", "value_text"): [
            r.get(name) for records, names in ((animals, log_module.SUBJECT_VARIABLES),
                                               (projects, log_module.PROJECT_VARIABLES))
            for r in records for name in names if r.get(name) is not None],
        ("project", "name"): [r.key for r in projects] + [
            r.get("project") for r in animals if r.get("project") is not None],
        ("person", "full_name"): list(log.records["person"]),
        ("virus", "name"): list(log.records["virus"]),
        ("rig", "name"): list(log.records["rig"])}


def _when(moment):
    return moment.strftime("%Y-%m-%d %H:%M:%S UTC") if moment else "an unknown time"


class Engine:
    """One run over LOG and STATE. WRITER is a Database, or None for a dry run."""

    def __init__(self, log, state, snapshot, me, writer=None, max_identity_changes=3):
        self.log, self.state, self.snapshot, self.me = log, state, snapshot, me
        self.writer = writer
        self.limit = max_identity_changes
        self.items = []
        self.same = collections.Counter()        # kind -> cells found as they are
        self.stuck = {}                          # (kind, key) -> why it is not in the database
        self.people = collections.defaultdict(list)
        for person_id, name, _role in state.people:
            self.people[name].append(person_id)
        self.names = {pid: name for pid, name, _role in state.people}

    # -- saying ---------------------------------------------------------------
    def say(self, outcome, kind, key, column="", **more):
        self.items.append(Item(outcome, kind, key, column, **more))

    def _import(self, record, name):
        """attributes.import: where the value came from, and the cell as written."""
        cell = record.cells[name]
        return {"import": {
            "sheet": self.snapshot.title, "tab": log_module.TAB_OF[record.kind],
            "row": record.row, "column": log_module.header_name(log_module.TAB_OF[record.kind],
                                                                name),
            "source_value": cell.text, "read_at": self.snapshot.read_at.isoformat(),
            "snapshot_sha256": self.snapshot.sha256}}

    def _attributes(self, record, name):
        return dict({"occurred_precision": "day"}, **self._import(record, name))

    # -- doing ------------------------------------------------------------------
    def do(self, outcome, kind, key, column, call, **said):
        """CALL(writer) and say OUTCOME, or what stopped it. (done, what CALL gave)"""
        given = None
        if self.writer is not None:
            try:
                given = call(self.writer)
            except Refused as exc:
                said.pop("detail", None)
                self.say(REFUSED, kind, key, column, detail=str(exc), sqlstate=exc.sqlstate,
                         **said)
                return False, None
            except Moved:
                said.pop("detail", None)
                self.say(REPORTED, kind, key, column,
                         detail="changed in the database while this run was made: nothing "
                                "written; the next run looks at it again", **said)
                return False, None
        self.say(outcome, kind, key, column, **said)
        return True, given

    def _known_refusal(self, table, column, text, kind, key, header="", **said):
        """Say that a CHECK of the database refuses TEXT, found by a read; True then."""
        name = self.state.refusals.get((table, column, text))
        if name is None:
            return False
        self.say(REFUSED, kind, key, header, detail="new row for relation \"%s\" violates check "
                 "constraint \"%s\" (found by a read; not sent)" % (table, name), **said)
        return True

    def owner(self, table, key, column, row):
        """Who wrote COLUMN of a row edited in place as it stands (a By)."""
        edit = self.state.edits.get((table, key, column))
        if edit is not None:
            return edit
        # Its key was changed since: edits before that are under the former key.
        pk = "name" if table == "project" else db_module.EDITED[table][0]
        return self.state.edits.get((table, key, pk), row.by)

    def decide(self, kind, key, column, sheet, held, by, cell, identity=False):
        """Whether the sync may write SHEET over HELD (texts, different), written by BY.
        Says why when it may not."""
        said = {"sheet": sheet, "database": held, "cell": cell}
        if sheet is None:
            self.say(REPORTED, kind, key, column, detail=(
                "removed from the Sheet: a removal is never applied; decide in the database"
                if by.mine else "only in the database (written by %s at %s): the Sheet has none"
                % (by.who, _when(by.at))), **said)
        elif not by.mine:
            self.say(REPORTED, kind, key, column,
                     detail="changed in the database by %s at %s: Sheet says %s, database says %s"
                     % (by.who, _when(by.at), _quoted(sheet), _quoted(held)), **said)
        elif identity and held is not None:
            self.say(HELD, kind, key, column,
                     detail="the Sheet changed what identifies this record: Sheet says %s, "
                            "database says %s; nothing is written for it until the two agree"
                            % (_quoted(sheet), _quoted(held)), **said)
        elif by.at >= self.snapshot.read_at:
            self.say(REPORTED, kind, key, column,
                     detail="the database's value was written at %s, after this snapshot was "
                            "read: an older snapshot never replaces a newer value"
                            % _when(by.at), **said)
        else:
            return True
        return False

    # -- the run -----------------------------------------------------------------
    def run(self):
        self._shifts()
        for tab, row, why in self.log.loose:
            self.say(HELD, "row", "%s row %d" % (tab, row), detail=why)
        self.do_people()
        self.do_probes()
        for kind in db_module.VOCABULARIES:
            self.do_names(kind)
        self.do_protocols()
        self.do_projects()
        self.do_pairs()
        self.do_litters()
        self.do_animals()
        self.do_gone()
        return self.items

    def _identity_of(self, kind, key, record):
        """[(field, Sheet, database, By)] of what identifies the record and differs."""
        if kind == "animal":
            row = self.state.subjects.get(key)
            if row is None:
                return []
            out = [(f, record.get(s), row.values[f], self.owner("subject", key, f, row))
                   for f, s in (("sex", "sex"), ("date_of_birth", "born_on"))
                   if row.values[f] != record.get(s)]
            births = self.state.events.get((key, "birth"), [])
            if len(births) == 1:
                birth = births[0]
                if birth.litter != record.get("litter"):
                    out.append(("litter", record.get("litter"), birth.litter, birth.by))
                if birth.day != record.get("born_on") \
                        and not any(f == "date_of_birth" for f, *_ in out):
                    out.append(("born_on", record.get("born_on"), birth.day, birth.by))
        else:
            row = {"pair": self.state.pairs, "litter": self.state.litters}[kind].get(key)
            if row is None:
                return []
            out = [(f, record.get(f), row.values[f], self.owner(_TABLE[kind], key, f, row))
                   for f in _IDENTITY[kind] if row.values[f] != record.get(f)]
        return [x for x in out if x[2] is not None]      # one not recorded yet is filled in

    def _shifts(self):
        changed = [(kind, key) for kind in ("pair", "litter", "animal")
                   for key, record in self.log.records[kind].items()
                   if any(by.mine and sheet is not None for _f, sheet, _h, by
                          in self._identity_of(kind, key, record))]
        if len(changed) > self.limit:
            shown = ", ".join("%s %s" % c for c in changed[:10])
            raise Shifted("%d records differ from the database in what identifies them (%s%s), "
                          "more than the %d one run may hold: rows of the Sheet have probably "
                          "shifted against their ids"
                          % (len(changed), shown, ", ..." if len(changed) > 10 else "",
                             self.limit))

    def _unusable(self, record, renamed_table=None):
        """Say why RECORD waits (a cell no rule reads, renamed in the database); True then."""
        kind, key = record.kind, record.key
        tab = log_module.TAB_OF[kind]
        for name, why in record.problems:
            self.say(HELD, kind, key, log_module.header_name(tab, name) if name else "",
                     sheet=record.shown(name) if name else None, detail=why,
                     cell=record.ref(name or "id"))
        if record.problems:
            self.stuck[kind, key] = "a cell of it cannot be read"
            return True
        renamed = self.state.renames.get((renamed_table, key)) if renamed_table else None
        if renamed:
            now, by = renamed
            self.say(HELD, kind, key, database=now, cell=record.ref("id"),
                     detail="renamed in the database to %s by %s at %s: nothing is written until "
                            "the Sheet has that name" % (_quoted(now), by.who, _when(by.at)))
            self.stuck[kind, key] = "it was renamed in the database"
            return True
        return False

    def _waits(self, record, kind, key, needs=None):
        why = self.stuck.get((kind, key))
        self.say(WAITS, record.kind, record.key, cell=record.ref("id"),
                 detail="needs %s %s%s" % (kind, _quoted(key), ": " + why if why
                                           else " " + (needs or "is not in the database")))
        self.stuck[record.kind, record.key] = "it waits for %s %s" % (kind, _quoted(key))

    # -- people, probes ------------------------------------------------------------
    def do_people(self):
        role_of = {}
        for _pid, name, role in self.state.people:
            role_of.setdefault(name, []).append(role)
        for name, record in self.log.records["person"].items():
            if self._unusable(record):
                continue
            role, cell = record.get("role"), record.ref("role")
            if name not in role_of:
                if self._known_refusal("person", "full_name", name, "person", name, sheet=role,
                                       cell=record.ref("id")):
                    self.stuck["person", name] = "the database refuses it"
                    continue
                done, pid = self.do(ADDED, "person", name, "", lambda w: w.add_person(name, role),
                                    sheet=role, cell=record.ref("id"))
                if done:
                    self.people[name].append(pid)
                    self.names[pid] = name
                else:
                    self.stuck["person", name] = "the database refused it"
            elif role in role_of[name]:
                self.same["person"] += 1
            else:
                self.say(REPORTED, "person", name, "Position", sheet=role,
                         database=role_of[name][0], cell=cell,
                         detail="the sync adds people and never edits one (lab.person is the "
                                "administrator's)")

    def do_probes(self):
        for name, record in self.log.records["probe"].items():
            if self._unusable(record):
                continue
            n = record.get("n_channels")
            if name not in self.state.probes:
                self.do(ADDED, "probe", name, "", lambda w: w.add_probe(name, n), sheet=n,
                        cell=record.ref("id"))
            elif self.state.probes[name] == n:
                self.same["probe"] += 1
            else:
                self.say(REPORTED, "probe", name, "Channel Count", sheet=n,
                         database=self.state.probes[name], cell=record.ref("n_channels"),
                         detail="the sync adds probes and never edits one (lab.probe is the "
                                "administrator's)")

    # -- the lists of names ------------------------------------------------------------
    def do_names(self, kind):
        """Viruses or rigs: a name that is not there is added, as written; none is
        ever renamed or retired."""
        held = self.state.vocabularies[kind]
        records = self.log.records[kind]
        for name, record in records.items():
            if self._unusable(record):
                continue
            cell = record.ref("id")
            if record.again:
                self.say(NOTE, kind, name, cell=cell, detail="listed more than once (row %d and "
                         "%s): it is one name" % (record.row, ", ".join(map(str, record.again))))
            if name in held:
                self.same[kind] += 1
                continue
            renamed = self.state.renames.get((kind, name))
            if renamed:
                now, by = renamed
                self.say(HELD, kind, name, database=now, cell=cell,
                         detail="renamed in the database to %s by %s at %s: nothing is written for "
                                "it until the Sheet has that name"
                                % (_quoted(now), by.who, _when(by.at)))
                continue
            # One name whatever the case of A-Z: which spelling is meant is not guessed.
            there = [n for n in held if log_module.fold(n) == log_module.fold(name)]
            if there:
                self.say(HELD, kind, name, database=there[0], sheet=name, cell=cell,
                         detail="the database has it as %s, and a name is one whatever the case "
                                "of A-Z: give the Sheet that spelling" % _quoted(there[0]))
                continue
            twins = [n for n in records if n != name and log_module.fold(n) == log_module.fold(name)]
            if twins:
                self.say(HELD, kind, name, sheet=name, cell=cell,
                         detail="the tab also has %s, and a name is one whatever the case of A-Z: "
                                "keep one spelling" % _quoted(twins[0]))
                continue
            if self._known_refusal(kind, "name", name, kind, name, sheet=name, cell=cell):
                continue
            self.do(ADDED, kind, name, "", lambda w: w.add_name(kind, name), cell=cell)

    # -- records edited in place ------------------------------------------------------
    def _edit(self, record, table, row, columns):
        """Bring the COLUMNS of a row there is in line, one by one."""
        kind, key = record.kind, record.key
        tab = log_module.TAB_OF[kind]
        for field_name, sheet_field, sheet in columns:
            held, shown = row.values[field_name], record.shown(sheet_field)
            header = log_module.header_name(tab, sheet_field)
            if held == sheet:
                self.same[kind] += sheet is not None
                continue
            by = self.owner(table, key, field_name, row)
            told = self.names.get(held, held) if field_name == "claimed_by" else held
            if not self.decide(kind, key, header, shown, told, by, record.ref(sheet_field)):
                continue
            done, _ = self.do(CHANGED, kind, key, header,
                              lambda w: w.edit(table, key, field_name, held, sheet),
                              sheet=shown, database=told, cell=record.ref(sheet_field))
            if done:
                row.values[field_name] = sheet

    def _identity_holds(self, record):
        """Say what differs in what identifies RECORD; True when nothing may be written."""
        differs = self._identity_of(record.kind, record.key, record)
        names = {"date_of_birth": "born_on"}
        for name, _sheet, held, by in differs:
            field_name = names.get(name, name)
            self.decide(record.kind, record.key,
                        log_module.header_name(log_module.TAB_OF[record.kind], field_name),
                        record.shown(field_name), held, by, record.ref(field_name), identity=True)
        if differs:
            self.stuck[record.kind, record.key] = "the Sheet and the database disagree on what " \
                                                  "identifies it"
        return bool(differs)

    def do_protocols(self):
        for code, record in self.log.records["protocol"].items():
            row = self.state.protocols.get(code)
            if self._unusable(record, None if row else "protocol"):
                continue
            fields = ("title", "description", "approved_on", "expires_on")
            if row is None:
                values = {f: record.get(f) for f in fields}
                done, _ = self.do(ADDED, "protocol", code, "",
                                  lambda w: w.add_protocol(code, values), cell=record.ref("id"))
                if done:
                    self.state.protocols[code] = db_module.Row(values, self._now())
                else:
                    self.stuck["protocol", code] = "the database refused it"
            else:
                self._edit(record, "protocol", row, [(f, f, record.get(f)) for f in fields])

    # -- projects ----------------------------------------------------------------------
    def do_projects(self):
        self._define(log_module.PROJECT_VARIABLES, "project", log_module.PROJECTS)
        self._define(log_module.SUBJECT_VARIABLES, "subject", log_module.ANIMALS)
        records = self.log.records["project"]
        listed = collections.OrderedDict((name, record) for name, record in records.items())
        for record in self.log.records["animal"].values():
            title = record.get("project")
            if title is not None and title not in listed:
                listed[title] = None
                self.say(NOTE, "project", title, cell=record.ref("project"),
                         detail="an animal's Experiment that the Experiments tab does not list")
        for name in (log_module.UNASSIGNED, log_module.COLONY):
            if name in listed:
                self.say(HELD, "project", name, detail="the sync files the animals without an "
                         "Experiment and the breeders under this name: an experiment cannot have "
                         "it too")
                self.stuck["project", name] = "the sync uses this name itself"
            self._project(name, None)
        for name, record in listed.items():
            if ("project", name) in self.stuck or record is not None and self._unusable(record):
                continue
            if self._project(name, record) and record is not None:
                self._value("project", self.state.projects[name].id, record, "data log number",
                            "data log number")

    def _project(self, name, record):
        if name in self.state.projects:
            self.same["project"] += 1
            return True
        cell = record.ref("id") if record else ""
        renamed = self.state.renames.get(("project", name))
        if renamed:
            now, by = renamed
            self.say(HELD, "project", name, database=now, cell=cell,
                     detail="renamed in the database to %s by %s at %s: nothing is written for it "
                            "until the Sheet has that name" % (_quoted(now), by.who,
                                                               _when(by.at)))
            self.stuck["project", name] = "it was renamed in the database"
            return False
        if self._known_refusal("project", "name", name, "project", name, cell=cell):
            self.stuck["project", name] = "the database refuses it"
            return False
        done, uid = self.do(ADDED, "project", name, "", lambda w: w.add_project(name), cell=cell)
        if done:
            self.state.projects[name] = db_module.Row(
                {}, self._now(), uid or "not added: " + name)      # a dry run gives no id
        else:
            self.stuck["project", name] = "the database refused it"
        return done

    def _now(self):
        return By(True, self.me, self.snapshot.read_at)

    # -- variables -----------------------------------------------------------------------
    def _define(self, variables, kind, tab):
        for name, header in variables.items():
            if name not in self.state.definitions:
                self.do(ADDED, "variable", name, "", lambda w: w.define_variable(
                    name, kind, header,
                    "Master log, tab %s, column \"%s\", as written" % (tab, header)))

    def _value(self, kind, entity_id, record, name, field_name):
        """Bring the variable NAME of an entity in line with its cell."""
        text = record.get(field_name)
        header = log_module.header_name(log_module.TAB_OF[record.kind], field_name)
        latest = self.state.variables.get((kind, entity_id, name))
        held = latest.text if latest else None
        if text == held:
            if text is not None:
                self.same[record.kind] += 1
            return
        if latest is not None and held is None and not latest.by.mine:
            self.say(REPORTED, record.kind, record.key, header, sheet=text, database=None,
                     cell=record.ref(field_name),
                     detail="cleared in the database by %s at %s: Sheet says %s"
                     % (latest.by.who, _when(latest.by.at), _quoted(text)))
            return
        if latest is not None and not self.decide(record.kind, record.key, header, text, held,
                                                  latest.by, record.ref(field_name)):
            return
        if self._known_refusal("variable_value", "value_text", text, record.kind, record.key,
                               header, sheet=text, database=held, cell=record.ref(field_name)):
            return
        done, _ = self.do(CHANGED if latest else ADDED, record.kind, record.key, header,
                          lambda w: w.set_variable(kind, entity_id, name, text,
                                                   latest.id if latest else None),
                          sheet=text, database=held, cell=record.ref(field_name))
        if done:
            self.state.variables[kind, entity_id, name] = Value(-1, text, self._now())

    # -- pairs and litters ------------------------------------------------------------------
    def do_pairs(self):
        for code, record in self.log.records["pair"].items():
            row = self.state.pairs.get(code)
            if self._unusable(record, None if row else "breeder_pair"):
                continue
            if row is not None and self._identity_holds(record):
                continue
            waits = False
            for name, sex in (("dam_subject_id", "F"), ("sire_subject_id", "M")):
                breeder = record.get(name)
                if breeder is not None and not self._breeder(breeder, sex, record.ref(name)):
                    self._waits(record, "breeder", breeder)
                    waits = True
                    break
            if waits:
                continue
            fields = ("arrived_on", "retired_on", "notes")
            if row is None:
                values = {f: record.get(f) for f in _IDENTITY["pair"] + fields}
                done, _ = self.do(ADDED, "pair", code, "", lambda w: w.add_pair(code, values),
                                  cell=record.ref("id"))
                if done:
                    self.state.pairs[code] = db_module.Row(values, self._now())
                else:
                    self.stuck["pair", code] = "the database refused it"
            else:
                self._edit(record, "breeder_pair", row,
                           [(f, f, record.get(f)) for f in _IDENTITY["pair"] + fields])

    def _breeder(self, subject_id, sex, cell):
        row = self.state.subjects.get(subject_id)
        if row is not None:
            if row.values["sex"] == sex:
                self.same["breeder"] += 1
                return True
            self.say(HELD, "breeder", subject_id, database=row.values["sex"], sheet=sex, cell=cell,
                     detail="it is the pair's %s, and the database has its sex as %s"
                            % ("dam" if sex == "F" else "sire", row.values["sex"]))
            self.stuck["breeder", subject_id] = "its sex is another in the database"
            return False
        renamed = self.state.renames.get(("subject", subject_id))
        if renamed:
            self.say(HELD, "breeder", subject_id, database=renamed[0], cell=cell,
                     detail="renamed in the database to %s by %s" % (renamed[0], renamed[1].who))
            self.stuck["breeder", subject_id] = "it was renamed in the database"
            return False
        if subject_id in self.log.records["animal"]:
            self.stuck["breeder", subject_id] = ("it is an animal of the log, which is added "
                                                 "after the pairs: the next run adds this pair")
            return False
        colony = self.state.projects.get(log_module.COLONY)
        if colony is None:
            self.stuck["breeder", subject_id] = "its project is not in the database"
            return False
        done, _ = self.do(ADDED, "breeder", subject_id, "",
                          lambda w: w.add_breeder(subject_id, colony.id, sex), sheet=sex,
                          cell=cell)
        if done:
            self.state.subjects[subject_id] = db_module.Row(
                {"project_id": log_module.COLONY, "sex": sex, "date_of_birth": None,
                 "notes": None}, self._now())
        else:
            self.stuck["breeder", subject_id] = "the database refused it"
        return done

    def do_litters(self):
        pairs = self.log.records["pair"]
        for key, record in self.log.records["litter"].items():
            row = self.state.litters.get(key)
            if self._unusable(record, None if row else "litter"):
                continue
            if row is not None and self._identity_holds(record):
                continue
            pair = record.get("pair_code")
            if pair is not None:
                if pair not in pairs:
                    self._inconsistent(record, "pair_code", "the Breeder Pairs tab has no pair %s"
                                       % _quoted(pair))
                    continue
                if any(self._disagrees(record, name, pairs[pair], field_name)
                       for name, field_name in (("dam", "dam_subject_id"),
                                                ("sire", "sire_subject_id"))):
                    continue
                if row is None and (pair not in self.state.pairs or ("pair", pair) in self.stuck):
                    self._waits(record, "pair", pair)
                    continue
            claimed = record.get("claimed_by")
            person = None
            if claimed is not None:
                found = self.people.get(claimed, [])
                if not found and ("person", claimed) in self.stuck:
                    self._waits(record, "person", claimed)
                    continue
                if len(found) != 1:
                    self._inconsistent(record, "claimed_by", "there %s of the name %s in the "
                                       "database" % ("is no person" if not found else
                                                     "are %d people" % len(found),
                                                     _quoted(claimed)))
                    continue
                person = found[0]
            fields = ("pair_code", "litter_number", "born_on", "n_pups", "scheduled_wean_on",
                      "notes")
            values = dict({f: record.get(f) for f in fields}, claimed_by=person)
            if row is None:
                done, _ = self.do(ADDED, "litter", key, "", lambda w: w.add_litter(key, values),
                                  cell=record.ref("id"))
                if done:
                    self.state.litters[key] = db_module.Row(values, self._now())
                else:
                    self.stuck["litter", key] = "the database refused it"
            else:
                self._edit(record, "litter", row,
                           [(f, f, record.get(f)) for f in fields]
                           + [("claimed_by", "claimed_by", person)])

    def _inconsistent(self, record, name, why):
        self.say(HELD, record.kind, record.key,
                 log_module.header_name(log_module.TAB_OF[record.kind], name),
                 sheet=record.shown(name), detail=why, cell=record.ref(name))
        self.stuck[record.kind, record.key] = "the log does not agree with itself about it"

    def _disagrees(self, record, name, source, field_name):
        """A derived cell must say what SOURCE, the record it is derived from, says. One
        whose own cell cannot be read says nothing: SOURCE is held, not RECORD."""
        if record.get(name) == source.get(field_name) or source.unreadable(field_name):
            return False
        self._inconsistent(record, name, "it says %s, and %s %s has %s"
                           % (_quoted(record.get(name)), source.kind, source.key,
                              _quoted(source.get(field_name))))
        return True

    # -- animals ------------------------------------------------------------------------------
    def do_animals(self):
        for key, record in self.log.records["animal"].items():
            if self._unusable(record, None if key in self.state.subjects else "subject"):
                continue
            if self._animal(key, record):
                self._endpoint(key, record)
                for name in log_module.SUBJECT_VARIABLES:
                    self._value("subject", key, record, name, name)
                self._protocol(key, record)

    def _animal(self, key, record):
        """The subject and its birth. True when it is in the database and may be written to."""
        row = self.state.subjects.get(key)
        if row is not None and self._identity_holds(record):
            return False
        for name in ("sex", "litter", "born_on"):
            if record.get(name) is None:
                self._inconsistent(record, name, "it is blank: an animal is not added, or changed, "
                                   "without its sex, litter and date of birth")
                return False
        litter = self.log.records["litter"].get(record.get("litter"))
        if litter is None:
            self._inconsistent(record, "litter", "the Breeding Log has no litter %s"
                               % _quoted(record.get("litter")))
            return False
        if self._disagrees(record, "pair", litter, "pair_code") \
                or self._disagrees(record, "litter_number", litter, "litter_number") \
                or self._disagrees(record, "born_on", litter, "born_on"):
            return False
        births = self.state.events.get((key, "birth"), [])
        if (row is None or not births) and ("litter", litter.key) in self.stuck:
            self._waits(record, "litter", litter.key)
            return False
        title = record.get("project")
        project = title if title is not None else log_module.UNASSIGNED
        pair = self.log.records["pair"].get(litter.get("pair_code"))
        birth = {"event_id": event_id("birth", key),
                 "attributes": self._attributes(record, "born_on"),
                 "dam": pair.get("dam_subject_id") if pair else None,
                 "sire": pair.get("sire_subject_id") if pair else None, "litter": litter.key}
        if row is None:
            known = [self.state.past_events[event_id(k, key)][0] for k in ("birth", "endpoint")
                     if event_id(k, key) in self.state.past_events]
            if known:
                self._inconsistent(record, "id", "the database has this animal's birth or death as "
                                   "%s's: its id was changed there" % known[0])
                return False
            if title is not None and ("project", title) in self.stuck \
                    or project not in self.state.projects:
                self._waits(record, "project", project)
                return False
            uid = self.state.projects[project].id
            done, _ = self.do(ADDED, "animal", key, "", lambda w: w.add_animal(
                key, uid, record.get("sex"), record.get("born_on"), record.get("notes"), birth),
                cell=record.ref("id"))
            if done:
                self.state.subjects[key] = db_module.Row(
                    {"project_id": project, "sex": record.get("sex"),
                     "date_of_birth": record.get("born_on"), "notes": record.get("notes")},
                    self._now())
            else:
                self.stuck["animal", key] = "the database refused it"
            return done
        self._edit(record, "subject", row,
                   [("date_of_birth", "born_on", record.get("born_on")),
                    ("sex", "sex", record.get("sex")), ("notes", "notes", record.get("notes"))])
        self._move(record, row, title, project)
        if len(births) > 1:
            self.say(REPORTED, "animal", key, "Unique Litter ID", cell=record.ref("litter"),
                     detail="the database has %d births of it in force" % len(births))
        elif births:
            if any(there != birth[parent] and not (pair and pair.unreadable(cell))
                   for there, parent, cell in ((births[0].dam, "dam", "dam_subject_id"),
                                               (births[0].sire, "sire", "sire_subject_id"))):
                self.say(REPORTED, "animal", key, "Parent Breeder Pair", cell=record.ref("pair"),
                         sheet="%s x %s" % (birth["dam"], birth["sire"]),
                         database="%s x %s" % (births[0].dam, births[0].sire),
                         detail="its birth (recorded by %s) names other parents than its pair"
                                % births[0].by.who)
            else:
                self.same["animal"] += 1
        else:
            withdrawn = self.state.past_events.get(birth["event_id"])
            if withdrawn:
                self._withdrawn(record, "born_on", "birth", withdrawn[1])
            else:
                self.do(ADDED, "animal", key, "Unique Litter ID",
                        lambda w: w.add_birth(key, record.get("born_on"), birth),
                        sheet=litter.key, cell=record.ref("litter"))
        return True

    def _move(self, record, row, title, project):
        """The Experiment of an animal there is: its project."""
        held = row.values["project_id"]
        if held == project:
            self.same["animal"] += 1
            return
        by = self.owner("subject", record.key, "project_id", row)
        shown = None if held == log_module.UNASSIGNED else held
        if title is not None:
            renamed = self.state.renames.get(("project", title))
            if renamed and renamed[0] == held and title not in self.state.projects:
                return                       # its project was renamed: said at the project
        if not self.decide("animal", record.key, "Experiment", title, shown, by,
                           record.ref("project")):
            return
        if ("project", title) in self.stuck or title not in self.state.projects:
            self.say(WAITS, "animal", record.key, "Experiment", sheet=title, database=shown,
                     cell=record.ref("project"), detail="needs project %s: %s" % (
                         _quoted(title), self.stuck.get(("project", title),
                                                        "it is not in the database")))
            return
        old = self.state.projects[held].id
        new = self.state.projects[title].id
        done, _ = self.do(CHANGED, "animal", record.key, "Experiment",
                          lambda w: w.edit("subject", record.key, "project_id", old, new),
                          sheet=title, database=shown, cell=record.ref("project"))
        if done:
            row.values["project_id"] = title

    def _withdrawn(self, record, name, what, by):
        self.say(REPORTED, "animal", record.key,
                 log_module.header_name(log_module.ANIMALS, name), sheet=record.shown(name),
                 cell=record.ref(name),
                 detail="its %s was withdrawn in the database%s: nothing is written"
                        % (what, " by %s at %s" % (by.who, _when(by.at)) if by else ""))

    def _endpoint(self, key, record):
        died, method = record.get("died_on"), record.get("method")
        date_header, method_header = (log_module.header_name(log_module.ANIMALS, f)
                                      for f in ("died_on", "method"))
        events = self.state.events.get((key, "endpoint"), [])
        if not events:
            if died is None:
                if method is not None:
                    self.say(HELD, "animal", key, method_header, sheet=method,
                             cell=record.ref("method"),
                             detail="a manner of death without a date of death: no date is made up")
                return
            uid = event_id("endpoint", key)
            if uid in self.state.past_events:
                self._withdrawn(record, "died_on", "death", self.state.past_events[uid][1])
                return
            self.do(ADDED, "animal", key, date_header, lambda w: w.add_endpoint(
                uid, key, died, method, self._attributes(record, "died_on")),
                sheet=record.shown("died_on"), cell=record.ref("died_on"),
                detail="manner: %s" % (method if method is not None else "not in the log"))
            return
        if len(events) > 1:
            self.say(REPORTED, "animal", key, date_header, sheet=record.shown("died_on"),
                     cell=record.ref("died_on"),
                     detail="the database has %d endpoints of it in force" % len(events))
            return
        event, day, detail, said = events[0], None, {}, []
        if event.day == died:
            self.same["animal"] += 1
        elif self.decide("animal", key, date_header, record.shown("died_on"), event.day, event.by,
                         record.ref("died_on")):
            day = died
            said.append((date_header, record.shown("died_on"), event.day, "died_on"))
        if event.method == method:
            self.same["animal"] += 1 if method is not None else 0
        elif died is not None and self.decide("animal", key, method_header, method, event.method,
                                              event.by, record.ref("method")):
            detail["method"] = method
            said.append((method_header, method, event.method, "method"))
        if not said:
            return
        attributes = self._attributes(record, "died_on")
        header, sheet, held, name = said[0]
        done, _ = self.do(CHANGED, "animal", key, header,
                          lambda w: w.correct_endpoint(event.id, day, detail, attributes),
                          sheet=sheet, database=held, cell=record.ref(name),
                          detail="a new version of the endpoint; the old one stays")
        for header, sheet, held, name in said[1:] if done else ():
            self.say(CHANGED, "animal", key, header, sheet=sheet, database=held,
                     cell=record.ref(name), detail="in the same new version")

    def _protocol(self, key, record):
        code = record.get("protocol")
        header = log_module.header_name(log_module.ANIMALS, "protocol")
        now = self.state.protocol_of.get(key)
        held = now.code if now else None
        if code == held:
            if code is not None:
                self.same["animal"] += 1
            return
        if now is not None and held is None and not now.by.mine:
            self._withdrawn(record, "protocol", "protocol assignment", now.by)
            return
        if now is not None and not self.decide("animal", key, header, code, held, now.by,
                                               record.ref("protocol")):
            return
        if ("protocol", code) in self.stuck:
            self.say(WAITS, "animal", key, header, sheet=code, database=held,
                     cell=record.ref("protocol"),
                     detail="needs protocol %s: %s" % (_quoted(code), self.stuck["protocol", code]))
            return
        if code not in self.state.protocols:
            self.say(REFUSED, "animal", key, header, sheet=code, database=held,
                     cell=record.ref("protocol"),
                     detail="protocol %s is not registered (found by a read; not sent)" % code)
            return
        self.do(CHANGED if held else ADDED, "animal", key, header, lambda w: w.assign_protocol(
            key, code, self._import(record, "protocol"), now.id if now else None),
            sheet=code, database=held, cell=record.ref("protocol"),
            detail="a new assignment, its date not recorded")

    # -- what the Sheet does not have -------------------------------------------------------------
    def do_gone(self):
        records = self.log.records
        # An unreadable cell does not take away what the database has there.
        breeders = {r.get(f) for r in records["pair"].values() for f in _IDENTITY["pair"]} | {
            self.state.pairs[r.key].values[f] for r in records["pair"].values()
            for f in _IDENTITY["pair"] if r.unreadable(f) and r.key in self.state.pairs}
        for kind, table, held, there in (
                ("animal", "subject", self.state.subjects, set(records["animal"]) | breeders),
                ("litter", "litter", self.state.litters, set(records["litter"])),
                ("pair", "breeder_pair", self.state.pairs, set(records["pair"])),
                ("protocol", "protocol", self.state.protocols, set(records["protocol"]))):
            for key, row in held.items():
                if key in there:
                    continue
                renamed_from = [old for (t, old), (new, _by) in self.state.renames.items()
                                if t == table and new == key and old in there]
                self.say(REPORTED, kind, key, detail="in the database and not in the Sheet "
                         "(added by %s at %s%s): nothing is removed" % (
                             row.by.who, _when(row.by.at),
                             "; its id was %s" % ", ".join(renamed_from) if renamed_from else ""))
        for kind in db_module.VOCABULARIES:
            listed = {log_module.fold(name) for name in records[kind]}
            for name, row in self.state.vocabularies[kind].items():
                if log_module.fold(name) in listed or not row.by.mine or not row.is_active:
                    continue
                if any(t == kind and new == name and old in records[kind]
                       for (t, old), (new, _by) in self.state.renames.items()):
                    continue
                self.say(REPORTED, kind, name, detail="no longer in the log: added from the Sheet; "
                         "set it inactive in the database once that is right")
        titles = set(records["project"]) | {r.get("project") for r in records["animal"].values()} | {
            self.state.subjects[r.key].values["project_id"] for r in records["animal"].values()
            if r.unreadable("project") and r.key in self.state.subjects}
        for name, row in self.state.projects.items():
            if name in titles or name in (log_module.UNASSIGNED, log_module.COLONY) \
                    or not row.by.mine or not row.is_active:
                continue
            if any(t == "project" and new == name and old in titles
                   for (t, old), (new, _by) in self.state.renames.items()):
                continue
            self.say(REPORTED, "project", name, detail="added from the Sheet, which no longer has "
                     "it: set it inactive in the database once that is right")


def _quoted(text):
    return "nothing" if text is None else "\"%s\"" % text

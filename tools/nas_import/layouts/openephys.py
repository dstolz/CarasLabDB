"""Layout ``openephys``: ``<dir>/<subject folder>/<recording folder>/<files>``.

A recording folder is a folder directly under a subject folder named as the
Open Ephys GUI names one: ``[<text>_]<yyyy-MM-dd_HH-mm-ss>[_<text>]``
(:func:`..names.parse_openephys_folder`); the time in it is the start, in
the directory's time zone. What the GUI writes into it is the recording: one
session, one ``recording`` event (``acquisition_system_code`` ``open_ephys``,
``modality`` ``ephys``), one ``raw`` artifact per file (``{"kind": "raw",
"reader": "openephys"}`` plus ``source_mtime``).

**What the GUI writes** (:func:`acquisition_file`; the file names of its record
engines -- ``BinaryRecording.cpp`` of versions 0.4.6, 0.5.5 and the main branch of
December 2026, ``RecordNode.cpp``, the NWB plugin -- and of neo's readers, compared without ASCII case):

* in the recording folder or a ``Record Node <N>`` folder of it:
  ``settings.xml`` / ``settings_<n>.xml``, ``.events``, ``.spikes`` and
  ``.openephys`` files; ``.continuous`` files and ``structure.oebin`` at any
  depth, ``experiment<n>.nwb`` / ``experiment_<n>.nwb`` too;
* in a segment folder (one with a ``structure.oebin``, or
  ``experimentK/recordingM``): ``sync_messages.txt``; under its
  ``continuous/<stream>/`` ``continuous.dat`` and the arrays of
  :data:`STREAM_ARRAYS`; under ``events/`` those of :data:`EVENT_ARRAYS`; under
  ``spikes/`` those of :data:`SPIKE_ARRAYS` (GUI 0.5's own names only in its
  ``spike_group_<n>`` folders: a spike sorter writes ``spike_times.npy`` too).

Anything else in the folder, at any depth -- a sorter's output beside a
``continuous.dat`` or in a folder of its own, notes, a manifest -- is no part of
the recording: it is held by itself (``not_acquisition_output``) and neither
holds nor changes the recording's group.

**Subject.** The subject folder, as in every layout. A prepended or appended
text is checked against it: when one differs from the folder (other than in
ASCII case) it is taken as the subject the name gives, so the recording is
held ``subject_mismatch`` until an override names the subject.

**Data files** (read with :mod:`..openephys`; at least one must be present,
else ``openephys_no_data``):

* Binary format: each ``structure.oebin`` (any depth) describes the streams of
  its folder; each stream's ``continuous/<folder_name>/continuous.dat`` must
  be listed (``openephys_missing_continuous_dat``) and be whole samples of
  its channels (``openephys_partial_sample``). A ``continuous.dat`` that no
  ``structure.oebin`` names holds the recording
  (``openephys_unindexed_data``). A stream is identified by the folder above
  ``experimentK/recordingM`` (the Record Node, or the recording folder) and
  its folder name; its samples are summed over the segments
  (``recordingM``) of every experiment.
* Open Ephys format: ``<processor>_[<name>_]<channel>[_<n>].continuous``
  (``openephys_unrecognised_continuous`` otherwise); a stream is the folder,
  processor and name, its channels the files of one segment ``<n>`` (1 when
  absent), its samples the records x 1024 summed over the segments.
* NWB: each ``.nwb`` is checked for the HDF5 signature only; its stream is
  not read (note ``openephys_nwb_not_read``).

**The event's values.** ``sample_rate_hz`` is set when every stream is read
and has one rate in every segment and all streams have the same rate;
``n_channels`` likewise (a stream's channels: ``len(channels)`` of the
``structure.oebin``, or the ``.continuous`` files of a segment -- auxiliary
and ADC channels of the stream included, unlike the Intan layout's enabled
amplifier channels); ``duration_s`` when every stream gives the same exact
duration (its samples over its rate). Otherwise the value is left empty and
a note says why (``detail_not_single``; a duration with no exact decimal:
``duration_inexact``), never a value chosen among several. Within one
segment of an Open Ephys format stream, channels that disagree on rate or
length make that stream's values unknown (the same note). Damaged or
unreadable data files hold the whole recording; streams that are valid but
do not agree do not.

Files directly in the listed directory or in a subject folder and folders of
another name are held; a link, a special entry or an unstorable name or
modification time that is one of the recording's files or folders by its name
holds the recording (any other is held by itself); a zero-byte file of the
recording other than a data file is held on its own (``zero_byte``); empty
folders are reported.
Pairing with ePsych is not defined for this layout.
"""

from __future__ import annotations

import dataclasses
import re
from collections import defaultdict
from fractions import Fraction

from ..cache import HeaderReader
from ..content import ContentProblem
from ..model import Group, Hold, HeldItem, LayoutResult, ListedFile, Listing, Note
from ..names import BadNameTime, ascii_fold, parse_openephys_folder
from ..rhd import decimal_text
from ._common import (empty_folders, file_format, group_file, held, not_acquisition,
                      odd_hold_sentence, parts_under, split_listing, told_name,
                      unstorable_reason)

NAME = "openephys"
ACQUISITION_SYSTEM = "open_ephys"
ATTRIBUTES = {"kind": "raw", "reader": "openephys"}

_SEGMENT = re.compile(r"recording[0-9]+\Z")
_EXPERIMENT = re.compile(r"experiment[0-9]+\Z")
_CHANNEL = re.compile(r"[A-Za-z]+[0-9]+\Z")

# What the GUI writes, lower case (see the module docstring).
STREAM_ARRAYS = frozenset({"sample_numbers.npy", "timestamps.npy",
                           "synchronized_timestamps.npy"})
EVENT_ARRAYS = frozenset({"states.npy", "channel_states.npy", "channels.npy", "text.npy",
                          "data_array.npy", "full_words.npy", "metadata.npy",
                          "sample_numbers.npy", "timestamps.npy"})
SPIKE_ARRAYS = frozenset({"waveforms.npy", "electrode_indices.npy", "clusters.npy",
                          "metadata.npy", "sample_numbers.npy", "timestamps.npy"})
SPIKE_ARRAYS_05 = frozenset({"spike_waveforms.npy", "spike_times.npy",
                             "spike_electrode_indices.npy", "spike_clusters.npy",
                             "metadata.npy"})
_NODE = re.compile(r"record node [0-9]+\Z")
_SETTINGS = re.compile(r"settings(?:_[0-9]+)?\.xml\Z")
_NWB = re.compile(r"experiment_?[0-9]+\.nwb\Z")
_SPIKE_GROUP = re.compile(r"spike_group_[0-9]+\Z")
WRITES = "Open Ephys: settings.xml, structure.oebin, sync_messages.txt, the arrays of " \
         "continuous/, events/ and spikes/, .continuous, .events, .spikes, .openephys and " \
         "experiment<n>.nwb files, in their places"


def _segment_of(dirs: list[str], segments: frozenset) -> int | None:
    """How many of DIRS (folded names below the recording folder) lead to the segment folder
    they lie in; None outside any. SEGMENTS: the folders holding a structure.oebin."""
    for k in range(len(dirs), -1, -1):
        if tuple(dirs[:k]) in segments or (k >= 2 and _SEGMENT.match(dirs[k - 1])
                                           and _EXPERIMENT.match(dirs[k - 2])):
            return k
    return None


def acquisition_file(parts: list[str], segments: frozenset, streams: frozenset) -> bool:
    """Whether the file at PARTS (its path below the recording folder) is one the GUI writes.

    SEGMENTS and STREAMS: the folders (tuples of folded names below the
    recording folder) in which a ``structure.oebin`` / a ``continuous.dat`` is listed.
    """
    folded = [ascii_fold(told_name(p)) for p in parts]
    dirs, name = folded[:-1], folded[-1]
    if name == "structure.oebin" or file_format(name) == "continuous" or _NWB.match(name):
        return True
    if not dirs or (len(dirs) == 1 and _NODE.match(dirs[0])):
        if _SETTINGS.match(name) or file_format(name) in ("events", "spikes", "openephys"):
            return True
    if name == "continuous.dat":
        return "continuous" in dirs
    k = _segment_of(dirs, segments)
    if k is None:
        return False
    below = dirs[k:]
    if not below:
        return name == "sync_messages.txt"
    if below[0] == "continuous":
        return name in STREAM_ARRAYS and (len(below) == 2 or tuple(dirs) in streams)
    if below[0] == "events":
        return name in EVENT_ARRAYS
    if below[0] == "spikes":
        return name in SPIKE_ARRAYS or (name in SPIKE_ARRAYS_05
                                        and _SPIKE_GROUP.match(below[-1]) is not None)
    return False


def acquisition_folder(parts: list[str]) -> bool:
    """Whether a link or special entry at PARTS stands where the GUI has a folder of data."""
    folded = [ascii_fold(told_name(p)) for p in parts]
    return (folded[-1] in ("continuous", "events", "spikes")
            or any(r.match(folded[-1]) for r in (_NODE, _SEGMENT, _EXPERIMENT))
            or (len(folded) > 1 and folded[-2] in ("continuous", "events", "spikes")))


def interpret_listing(listing: Listing, reader: HeaderReader) -> LayoutResult:
    """Groups and held items of one Open Ephys directory listing."""
    spec = listing.spec
    files_ok, odd = split_listing(listing)
    loose: list[HeldItem] = []
    folders: dict[tuple[str, str], list[ListedFile]] = defaultdict(list)
    odd_in: dict[tuple[str, str], list[HeldItem]] = defaultdict(list)
    for f in files_ok:
        parts = parts_under(listing, f.path)
        if len(parts) == 1:
            loose.append(held(f, "not_in_subject_folder",
                              "a file directly in %s, not in a subject folder" % spec.path))
        elif len(parts) == 2:
            loose.append(held(f, "not_in_recording_folder",
                              "a file directly in the subject folder, not in a recording folder"))
        else:
            folders[(parts[0], parts[1])].append(f)
    for h in odd:
        parts = parts_under(listing, h.path)
        if len(parts) >= 3:
            odd_in[(parts[0], parts[1])].append(h)
        else:
            loose.append(h)

    groups: list[Group] = []
    for (subject_folder, rec) in sorted(set(folders) | set(odd_in)):
        files = sorted(folders.get((subject_folder, rec), []), key=lambda x: x.path)
        odd_here = odd_in.get((subject_folder, rec), [])
        folder_path = "%s/%s/%s" % (spec.path, subject_folder, rec)
        if unstorable_reason(folder_path) is not None:
            loose += odd_here       # every entry below is already path_not_storable
            continue
        try:
            parsed = parse_openephys_folder(rec)
        except BadNameTime as exc:
            loose += [held(f, "invalid_name_time", "the folder %s holds an invalid date or time: %s"
                           % (rec, exc)) for f in files] + odd_here
            continue
        if parsed is None:
            loose += [held(f, "unrecognised_folder", "the folder %s is not named "
                           "[<text>_]<yyyy-MM-dd_HH-mm-ss>[_<text>]" % rec) for f in files] + odd_here
            continue
        below = {p: p[len(folder_path) + 1:].split("/")
                 for p in [f.path for f in files] + [h.path for h in odd_here]}
        folds = [tuple(ascii_fold(x) for x in parts) for parts in below.values()]
        segments = frozenset(x[:-1] for x in folds if x[-1] == "structure.oebin")
        streams = frozenset(x[:-1] for x in folds if x[-1] == "continuous.dat")
        ours = {p for p, parts in below.items() if acquisition_file(parts, segments, streams)}
        ours |= {h.path for h in odd_here if h.reason_code in ("symbolic_link",
                                                               "not_a_regular_file")
                 and acquisition_folder(below[h.path])}
        loose += [not_acquisition(f, WRITES) for f in files if f.path not in ours]
        loose += [h for h in odd_here if h.path not in ours]
        files = [f for f in files if f.path in ours]
        odd_here = [h for h in odd_here if h.path in ours]
        groups.append(_group(listing, reader, subject_folder, rec, parsed, folder_path, files,
                             odd_here))
    return LayoutResult(tuple(groups), tuple(sorted(loose, key=lambda x: x.path)),
                        tuple(empty_folders(listing)))


def subject_in_name(subject_folder: str, pre: str | None, post: str | None) -> str:
    """The subject the folder name gives: a text around the stamp that differs from the
    subject folder (other than in ASCII case), else the first text, else the folder."""
    texts = [t for t in (pre, post) if t]
    differ = [t for t in texts if ascii_fold(t) != ascii_fold(subject_folder)]
    if differ:
        return differ[0]
    return texts[0] if texts else subject_folder


def _base(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def is_data_name(f: ListedFile) -> bool:
    name = ascii_fold(_base(f.path))
    return (name in ("structure.oebin", "continuous.dat")
            or file_format(f.path) in ("continuous", "nwb"))


def parse_continuous_name(name: str) -> tuple[str, str, int] | None:
    """(stream name, channel, segment) of ``<proc>_[<name>_]<channel>[_<n>].continuous``."""
    stem = name.rsplit(".", 1)[0]
    tokens = stem.split("_")
    segment = 1
    if len(tokens) >= 3 and tokens[-1].isascii() and tokens[-1].isdigit():
        segment = int(tokens[-1])
        tokens = tokens[:-1]
    if (len(tokens) < 2 or not tokens[0].isascii() or not tokens[0].isdigit()
            or not _CHANNEL.match(tokens[-1]) or any(t == "" for t in tokens) or segment < 1):
        return None
    return "_".join(tokens[:-1]), tokens[-1], segment


@dataclasses.dataclass
class _Stream:
    """What is known of one stream: its segments' (rate, channels, samples), or why not."""
    label: str
    segments: list = dataclasses.field(default_factory=list)
    unknown: str | None = None

    def values(self) -> tuple[Fraction | None, int | None, Fraction | None, str | None]:
        """(rate, channels, duration, why something is unknown)."""
        if self.unknown is not None:
            return None, None, None, self.unknown
        rates = {r for r, _n, _s in self.segments}
        counts = {n for _r, n, _s in self.segments}
        rate = rates.pop() if len(rates) == 1 else None
        n = counts.pop() if len(counts) == 1 else None
        why = None
        if rate is None:
            why = "%s has more than one sample rate across its segments" % self.label
        elif n is None:
            why = "%s has more than one channel count across its segments" % self.label
        duration = None
        if rate is not None:
            duration = Fraction(sum(s for _r, _n, s in self.segments)) / rate
        return rate, n, duration, why


class _Held(Exception):
    def __init__(self, code: str, sentence: str):
        super().__init__(sentence)
        self.hold = Hold(code, sentence)


def _read(reader: HeaderReader, f: ListedFile, kind: str, folder_path: str):
    try:
        return reader.read(f, kind)
    except ContentProblem as exc:
        raise _Held(exc.code, "%s: %s" % (f.path[len(folder_path) + 1:], exc.sentence)) from None


def _streams(reader: HeaderReader, folder_path: str, files: list[ListedFile]) -> list[_Stream]:
    """Every stream of the recording; _Held when the recording must be held."""
    def rel(f):
        return f.path[len(folder_path) + 1:]
    by_path = {f.path: f for f in files}
    oebins = [f for f in files if ascii_fold(_base(f.path)) == "structure.oebin"]
    dats = [f for f in files if ascii_fold(_base(f.path)) == "continuous.dat"]
    conts = [f for f in files if file_format(f.path) == "continuous"]
    nwbs = [f for f in files if file_format(f.path) == "nwb"]
    if not (oebins or conts or nwbs):
        raise _Held("openephys_no_data", "the folder holds no structure.oebin, .continuous or "
                    ".nwb file")
    streams: dict[tuple, _Stream] = {}
    used: set[str] = set()
    for f in oebins:
        segment_dir = f.path.rsplit("/", 1)[0]
        parts = segment_dir.split("/")
        base = segment_dir
        if (len(parts) >= 2 and _SEGMENT.match(parts[-1]) and _EXPERIMENT.match(parts[-2])
                and len(parts) - 2 > folder_path.count("/")):
            base = "/".join(parts[:-2])
        for s in _read(reader, f, "oebin", folder_path):
            dat_path = "%s/continuous/%s/continuous.dat" % (segment_dir, s.folder)
            dat = by_path.get(dat_path)
            if dat is None:
                raise _Held("openephys_missing_continuous_dat", "%s names the stream %s, but %s "
                            "is not there" % (rel(f), s.folder, dat_path[len(folder_path) + 1:]))
            used.add(dat_path)
            samples, rest = divmod(dat.size, 2 * s.n_channels)
            if rest:
                raise _Held("openephys_partial_sample", "%s holds %d bytes, not whole samples of "
                            "%d int16 channels" % (rel(dat), dat.size, s.n_channels))
            key = ("binary", base, s.folder)
            stream = streams.setdefault(key, _Stream("the stream %s" % (
                (base[len(folder_path) + 1:] + "/" if base != folder_path else "") + s.folder)))
            stream.segments.append((s.sample_rate, s.n_channels, samples))
    for f in dats:
        if f.path not in used:
            raise _Held("openephys_unindexed_data", "no structure.oebin names %s" % rel(f))

    channels: dict[tuple, dict[int, list]] = defaultdict(lambda: defaultdict(list))
    for f in conts:
        parsed = parse_continuous_name(_base(f.path))
        if parsed is None:
            raise _Held("openephys_unrecognised_continuous", "%s is not named <processor>_"
                        "[<name>_]<channel>[_<n>].continuous" % rel(f))
        name, _channel, segment = parsed
        h = _read(reader, f, "oecontinuous", folder_path)
        key = ("openephys", f.path.rsplit("/", 1)[0], name)
        channels[key][segment].append((h.sample_rate, h.num_samples))
    for key in sorted(channels):
        directory = key[1][len(folder_path) + 1:]
        stream = _Stream("the .continuous files %s%s" % (directory + "/" if directory else "",
                                                          key[2] + "_*"))
        streams[key] = stream
        for segment in sorted(channels[key]):
            rows = channels[key][segment]
            if len({r for r, _s in rows}) != 1:
                stream.unknown = "%s disagree on the sample rate in segment %d" % (
                    stream.label, segment)
                break
            if len({s for _r, s in rows}) != 1:
                stream.unknown = "%s hold different numbers of samples in segment %d" % (
                    stream.label, segment)
                break
            stream.segments.append((rows[0][0], len(rows), rows[0][1]))

    for f in nwbs:
        _read(reader, f, "nwb", folder_path)
        streams[("nwb", f.path)] = _Stream(rel(f), unknown="%s is NWB, which is not read"
                                           % rel(f))
    return [streams[k] for k in sorted(streams)]


def _detail(streams: list[_Stream]) -> tuple[dict, Fraction | None, list[Note]]:
    """The event's detail values, the exact duration (or None) and the notes."""
    detail: dict = {"acquisition_system_code": ACQUISITION_SYSTEM, "modality": "ephys"}
    notes: list[Note] = []
    if not streams:
        notes.append(Note("detail_not_single", "no continuous stream: the sample rate, channel "
                          "count and duration are left empty"))
        return detail, None, notes
    values = [s.values() for s in streams]
    whys = [w for _r, _n, _d, w in values if w is not None]
    rates = {r for r, _n, _d, _w in values}
    counts = {n for _r, n, _d, _w in values}
    durations = {d for _r, _n, d, _w in values}
    empty = []
    if None not in rates and len(rates) == 1:
        text = decimal_text(next(iter(rates)))
        if text is not None:
            detail["sample_rate_hz"] = text
        else:
            empty.append("sample rate")
    else:
        empty.append("sample rate")
    if None not in counts and len(counts) == 1:
        detail["n_channels"] = next(iter(counts))
    else:
        empty.append("channel count")
    duration = None
    if None not in durations and len(durations) == 1:
        exact = next(iter(durations))
        text = decimal_text(exact)
        if text is None:
            notes.append(Note("duration_inexact", "the duration, %s s, has no exact decimal and "
                              "is left empty" % exact))
        else:
            detail["duration_s"] = text
            duration = exact
    else:
        empty.append("duration")
    if empty:
        said = "; ".join(whys) if whys else "%d streams disagree" % len(streams)
        notes.append(Note("detail_not_single", "%s left empty: %s" % (", ".join(empty), said)))
    if any(s.unknown is not None and s.unknown.endswith("which is not read") for s in streams):
        notes.append(Note("openephys_nwb_not_read", "the NWB file(s) are registered; their "
                          "content is not read"))
    return detail, duration, notes


def _group(listing, reader, subject_folder, rec, parsed, folder_path, files, odd) -> Group:
    spec = listing.spec
    key = "recording:%s:%s" % (spec.root, folder_path)
    hold: Hold | None = None
    held_files: list[HeldItem] = [dataclasses.replace(h, group_key=key) for h in odd]
    detail: dict = {}
    duration = None
    notes: list[Note] = []
    if odd:
        hold = Hold(odd[0].reason_code, odd_hold_sentence(odd[0]))
    else:
        try:
            streams = _streams(reader, folder_path, files)
        except _Held as exc:
            hold = exc.hold
        else:
            detail, duration, notes = _detail(streams)

    out = []
    for f in files:
        if f.size == 0 and not is_data_name(f):
            held_files.append(held(f, "zero_byte", "the file holds zero bytes", key))
        else:
            out.append(group_file(f, "raw", ATTRIBUTES))

    return Group(
        key=key, kind="recording", layout=NAME, root=spec.root, directory=spec.path,
        rig=spec.rig, time_zone=spec.time_zone, source_path=folder_path, source_value=rec,
        subject_folder=subject_folder,
        subject_in_name=subject_in_name(subject_folder, parsed.pre, parsed.post), label=rec,
        session_path=folder_path, start_local=parsed.start_local, date=parsed.date,
        precision="second", duration=duration, files=tuple(out),
        held_files=tuple(held_files), detail=detail if hold is None else {},
        notes=tuple(notes), status="ready" if hold is None else "held", hold=hold)

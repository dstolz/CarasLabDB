"""Layout ``intan``: ``<dir>/<subject folder>/<SUBJ>_<yyMMdd>_<HHmmss>/<files>``.

A recording folder is a folder directly under a subject folder whose name
has the Intan form (:func:`..names.parse_intan_folder`); it is registrable
when it holds at least one ``.rhd`` file directly (as ``IntanReader.discoverFiles`` finds them,
extension compared without case). What Intan RHX writes into it is the
recording: one session, one ``recording`` event, one ``raw`` artifact per
file (``{"kind": "raw", "reader": "intan"}`` as ``LabCapture.copiedSession``
writes them, plus ``source_mtime``).

**What RHX writes** (:func:`acquisition_file`; names as its save managers form
them, ``Engine/Processing/SaveManagers`` of the RHX source, compared without
ASCII case, all directly in the folder): ``settings.xml``, the live notes
``notes_<yyMMdd>_<HHmmss>.txt``, the ``.rhd`` files, and in the split formats
(an ``info.rhd`` is there, or no ``.rhd`` at all yet) the ``.dat`` files of
:data:`SIGNAL_FILES` and :data:`CHANNEL_FILE`. Anything else in the folder, at
any depth -- a spike sorter's folder, a manifest, notes a person typed -- is
no part of the recording: it is held by itself (``not_acquisition_output``)
and neither holds nor changes the recording's group. An ``.rhd`` in a
subfolder is the exception: it is recorded data in an unexpected place, and
holds the recording (``rhd_in_subfolder``).

Three save formats of Intan RHX are read, decided by the files directly in
the folder:

* **Traditional** (no ``info.rhd``): every ``.rhd`` directly in the folder
  is parsed (:mod:`..rhd`); ``sample_rate_hz``, ``n_channels`` and
  ``duration_s`` come from them (exact decimal text).
* **One file per signal type**: ``info.rhd`` (a header and no data block),
  ``time.dat`` (one int32 per sample), ``amplifier.dat`` (int16, every
  enabled amplifier channel interleaved per sample) and the other signal
  types' ``.dat`` files.
* **One file per channel**: ``info.rhd``, ``time.dat`` and one
  ``amp-<native channel name>.dat`` (int16 per sample) per enabled amplifier
  channel, plus the other signal types' files.

For both split formats the sample rate and the enabled amplifier channels
come from ``info.rhd`` (:func:`..rhd.read_info`), the number of samples from
``time.dat``'s size over 4, and every amplifier file must have exactly the
size that gives: 2 bytes x channels x samples for ``amplifier.dat``, 2 x
samples for each ``amp-*.dat``, whose names must be exactly the enabled
channels (compared without ASCII case). The other ``.dat`` files (auxiliary,
supply, analog and digital inputs and outputs, filtered or spike outputs)
are registered and their sizes not checked. The values inside ``time.dat``
are not read (gaps are not detected), as in the traditional format.

The whole recording is held when:

* an ``.rhd`` cannot be parsed or is not a whole number of data blocks
  (``rhd_bad_magic``, ``rhd_truncated``, ``rhd_bad_header``,
  ``rhd_partial_block``, ``unreadable_file``, ``changed_during_scan``);
* the files disagree on sample rate or channel count (``rhd_header_mismatch``);
* an ``.rhd`` lies in a subfolder (``rhd_in_subfolder``);
* split format: ``info.rhd`` beside other ``.rhd`` files, or both
  ``amplifier.dat`` and ``amp-*.dat`` (``intan_mixed_format``); ``info.rhd``
  holding data blocks (``intan_info_has_data``); no ``time.dat``
  (``intan_split_no_time``) or one that is not whole samples
  (``intan_dat_partial_sample``); no amplifier file
  (``intan_split_no_amplifier_data``); an amplifier file of another size
  (``intan_dat_size_mismatch``); ``amp-*.dat`` names other than the enabled
  channels (``intan_dat_channel_mismatch``); no enabled amplifier channel
  (``rhd_no_amplifier_channels``).

A duration with no finite decimal (most block counts at 30 kHz and 15 kHz) is
never rounded: ``duration_s`` is left empty and the note ``duration_inexact``
gives the exact number of samples and rate, which the event keeps
(``attributes.left_empty``). So is a sample rate without one (3333 1/3 Hz,
note ``sample_rate_inexact``). ``group.duration`` stays the exact fraction,
which the pairing compares.

A folder with the recording name but no ``.rhd`` directly in it is still a
group, held ``recording_folder_without_rhd`` (so it takes part in pairing:
an ePsych session near it is never registered alone). A link, a special
entry or a file with an unstorable name (or modification time) that is one of
the recording's files by its name holds the whole recording with that entry's
code and is part of the group's signature; any other is held by itself. A
zero-byte file of the recording other than an ``.rhd`` is held on its
own (``zero_byte``), inside the group. Files directly in the listed
directory or in a subject folder, and folders of another name, are held;
empty folders are reported.
"""

from __future__ import annotations

import dataclasses
import re
from collections import defaultdict

from fractions import Fraction

from ..cache import HeaderReader
from ..content import ContentProblem
from ..model import Group, Hold, HeldItem, LayoutResult, ListedFile, Listing, Note
from ..names import BadNameTime, ascii_fold, parse_intan_folder
from ..rhd import RecordingSummary, decimal_text, recording_summary
from ._common import (empty_folders, file_format, group_file, held, not_acquisition,
                      odd_hold_sentence, parts_under, split_listing, told_name,
                      unstorable_reason)

NAME = "intan"
ACQUISITION_SYSTEM = "intan_rhx"          # LabCapture.acquisitionSystem("intan")

# What RHX writes beside the .rhd files, lower case (see the module docstring).
SIGNAL_FILES = frozenset({
    "time.dat", "amplifier.dat", "lowpass.dat", "highpass.dat", "spike.dat", "auxiliary.dat",
    "supply.dat", "analogin.dat", "analogout.dat", "digitalin.dat", "digitalout.dat"})
CHANNEL_FILE = re.compile(r"(?:amp|low|high|spike|aux|vdd|board)-.+\.dat\Z")
LIVE_NOTES = re.compile(r"notes_[0-9]{6}_[0-9]{6}\.txt\Z")
WRITES = "Intan RHX: .rhd files, settings.xml, notes_<yyMMdd>_<HHmmss>.txt and, with an " \
         "info.rhd, the .dat files of its split formats, all directly in the folder"


def acquisition_file(parts: list[str], split: bool) -> bool:
    """Whether the entry at PARTS (its path below the recording folder) is one RHX writes.

    SPLIT: the folder can hold a split format. An ``.rhd`` counts at any depth
    (``rhd_in_subfolder`` holds the recording for one that is not directly there).
    """
    name = ascii_fold(told_name(parts[-1]))
    if file_format(name) == "rhd":
        return True
    if len(parts) != 1:
        return False
    return (name == "settings.xml" or LIVE_NOTES.match(name) is not None
            or split and (name in SIGNAL_FILES or CHANNEL_FILE.match(name) is not None))


def interpret_listing(listing: Listing, reader: HeaderReader) -> LayoutResult:
    """Groups and held items of one Intan directory listing."""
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
            parsed = parse_intan_folder(rec)
        except BadNameTime as exc:
            loose += [held(f, "invalid_name_time", "the folder %s holds an invalid date or time: %s"
                           % (rec, exc)) for f in files] + odd_here
            continue
        if parsed is None:
            loose += [held(f, "unrecognised_folder", "the folder %s is not named "
                           "<subject>_<yyMMdd>_<HHmmss>" % rec) for f in files] + odd_here
            continue
        rhds = [f for f in files if file_format(f.path) == "rhd"
                and f.path.count("/") == folder_path.count("/") + 1]
        split = not rhds or any(_name(f) == "info.rhd" for f in rhds)

        def ours(path):
            return acquisition_file(path[len(folder_path) + 1:].split("/"), split)
        loose += [not_acquisition(f, WRITES) for f in files if not ours(f.path)]
        loose += [h for h in odd_here if not ours(h.path)]
        files = [f for f in files if ours(f.path)]
        odd_here = [h for h in odd_here if ours(h.path)]
        groups.append(_group(listing, reader, subject_folder, rec, parsed, folder_path,
                             files, rhds, odd_here))
    return LayoutResult(tuple(groups), tuple(sorted(loose, key=lambda x: x.path)),
                        tuple(empty_folders(listing)))


def _group(listing, reader, subject_folder, rec, parsed, folder_path, files, rhds, odd) -> Group:
    spec = listing.spec
    key = "recording:%s:%s" % (spec.root, folder_path)
    hold: Hold | None = None
    notes: list[Note] = []
    held_files: list[HeldItem] = [dataclasses.replace(h, group_key=key) for h in odd]
    out = []
    rhd_paths = {f.path for f in rhds}

    nested = [f.path for f in files if f.path not in rhd_paths and file_format(f.path) == "rhd"]
    info = [f for f in rhds if _name(f) == "info.rhd"]
    if odd:
        hold = Hold(odd[0].reason_code, odd_hold_sentence(odd[0]))
    elif nested:
        hold = Hold("rhd_in_subfolder", "%s lies in a subfolder of the recording folder"
                    % nested[0])
    elif not rhds:
        hold = Hold("recording_folder_without_rhd", "the folder %s holds no .rhd file" % rec)
    elif info and len(rhds) > 1:
        hold = Hold("intan_mixed_format", "%s lies beside other .rhd files (%s)" % (
            info[0].path.rsplit("/", 1)[1],
            ", ".join(sorted(f.path.rsplit("/", 1)[1] for f in rhds if f is not info[0]))))

    headers = []
    split_summary = None
    if hold is None and info:
        direct = [f for f in files if f.path.count("/") == folder_path.count("/") + 1]
        try:
            split_summary = _split_summary(reader, info[0], direct)
        except ContentProblem as exc:
            hold = Hold(exc.code, exc.sentence)
    elif hold is None:
        for f in rhds:
            try:
                headers.append((f.path.rsplit("/", 1)[1], reader.read(f, "rhd")))
            except ContentProblem as exc:
                hold = Hold(exc.code, "%s: %s" % (f.path.rsplit("/", 1)[1], exc.sentence))
                break
    duration = None
    detail: dict = {}
    if hold is None:
        try:
            summary = split_summary if split_summary is not None else recording_summary(headers)
        except ContentProblem as exc:
            hold = Hold(exc.code, exc.sentence)
        else:
            rate_text = decimal_text(summary.sample_rate)
            dur_text = decimal_text(summary.duration)
            duration = summary.duration
            detail = {"acquisition_system_code": ACQUISITION_SYSTEM, "modality": "ephys",
                      "n_channels": summary.n_channels}
            if rate_text is not None:
                detail["sample_rate_hz"] = rate_text
            else:
                notes.append(Note("sample_rate_inexact", "the sample rate, %s Hz, has no exact "
                                  "decimal and is left empty" % summary.sample_rate))
            if dur_text is not None:
                detail["duration_s"] = dur_text
            else:
                notes.append(Note("duration_inexact", "the duration, %d samples at %s Hz, has no "
                                  "exact decimal and is left empty"
                                  % (summary.total_samples, summary.sample_rate)))
            if summary.files_without_data:
                notes.append(Note("rhd_no_data_blocks", "no data block in %s"
                                  % ", ".join(summary.files_without_data)))

    for f in files:
        if f.size == 0 and f.path not in rhd_paths:
            held_files.append(held(f, "zero_byte", "the file holds zero bytes", key))
        else:
            out.append(group_file(f, "raw", {"kind": "raw", "reader": "intan"}))

    return Group(
        key=key, kind="recording", layout=NAME, root=spec.root, directory=spec.path,
        rig=spec.rig, time_zone=spec.time_zone, source_path=folder_path, source_value=rec,
        subject_folder=subject_folder, subject_in_name=parsed.subject, label=rec,
        session_path=folder_path, start_local=parsed.start_local, date=parsed.date,
        precision="second", duration=duration, files=tuple(out),
        held_files=tuple(held_files), detail=detail, notes=tuple(notes),
        status="ready" if hold is None else "held", hold=hold)


def _name(f: ListedFile) -> str:
    """F's file name with the ASCII letters lowered (names compare without case)."""
    return ascii_fold(f.path.rsplit("/", 1)[1])


def _split_summary(reader: HeaderReader, info: ListedFile, direct: list[ListedFile]):
    """The summary of a split-format recording; ContentProblem with the hold's code."""
    try:
        header, names = reader.read(info, "rhdinfo")
    except ContentProblem as exc:
        raise ContentProblem(exc.code, "info.rhd: %s" % exc.sentence) from None
    if header.num_data_blocks:
        raise ContentProblem("intan_info_has_data", "info.rhd holds %d data blocks after its "
                             "header" % header.num_data_blocks)
    if header.num_amplifier_channels <= 0:
        raise ContentProblem("rhd_no_amplifier_channels", "info.rhd enables no amplifier "
                             "channel")
    by_name = {_name(f): f for f in direct}
    time = by_name.get("time.dat")
    if time is None:
        raise ContentProblem("intan_split_no_time", "info.rhd without time.dat")
    samples, rest = divmod(time.size, 4)
    if rest:
        raise ContentProblem("intan_dat_partial_sample", "time.dat holds %d bytes, not a whole "
                             "number of 4-byte samples" % time.size)
    n_amp = header.num_amplifier_channels
    per_type = by_name.get("amplifier.dat")
    per_channel = {name[len("amp-"):-len(".dat")]: f for name, f in by_name.items()
                   if name.startswith("amp-") and name.endswith(".dat")
                   and len(name) > len("amp-.dat")}
    if per_type is not None and per_channel:
        raise ContentProblem("intan_mixed_format", "both amplifier.dat and amp-*.dat files")
    if per_type is not None:
        want = 2 * n_amp * samples
        if per_type.size != want:
            raise ContentProblem("intan_dat_size_mismatch", "amplifier.dat holds %d bytes; %d "
                                 "channels x %d samples (time.dat) x 2 bytes are %d"
                                 % (per_type.size, n_amp, samples, want))
    elif per_channel:
        enabled = {ascii_fold(n): n for n in names}
        if len(enabled) != len(names):
            raise ContentProblem("intan_dat_channel_mismatch", "info.rhd names an enabled "
                                 "amplifier channel twice")
        missing = sorted(set(enabled) - set(per_channel))
        extra = sorted(set(per_channel) - set(enabled))
        if missing or extra:
            said = []
            if missing:
                said.append("no file amp-<channel>.dat for the enabled channel(s) %s"
                            % ", ".join(enabled[n] for n in missing[:5]))
            if extra:
                said.append("%s name no enabled channel" % ", ".join(
                    per_channel[n].path.rsplit("/", 1)[1] for n in extra[:5]))
            raise ContentProblem("intan_dat_channel_mismatch", "; ".join(said))
        for n in sorted(per_channel):
            f = per_channel[n]
            if f.size != 2 * samples:
                raise ContentProblem("intan_dat_size_mismatch", "%s holds %d bytes; %d samples "
                                     "(time.dat) x 2 bytes are %d" % (
                                         f.path.rsplit("/", 1)[1], f.size, samples, 2 * samples))
    else:
        raise ContentProblem("intan_split_no_amplifier_data", "info.rhd without amplifier.dat "
                             "or amp-*.dat files")
    return RecordingSummary(header.sample_rate, n_amp, samples,
                            Fraction(samples) / header.sample_rate, 1, ())

#!/usr/bin/env python3
"""Database-free check of tools/nas_import (the NAS importer's parsing half).

    python tests/check_nas_import_parsing.py

Builds fixture trees in a temporary folder and checks the walker, the name
grammar, the MAT 5.0 reader (against files written by scipy, committed under
tests/testdata/nas_import with their generator), the Intan .rhd header reader
(against SYNTHETIC headers built here from the format as parseIntanHeader.m
reads it, in the structure of ephys_analysis' writeRhdHeader.m), the MPEG-TS
check, subjects and overrides, the pairing rule and its boundaries, ids,
digest and signature, and every anomaly of the RIG3 profile. Needs only the
standard library. Exits non-zero with a message on the first failure.
"""
import dataclasses
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import uuid
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

from nas_import import cache, content, ids, mat5, names, pairing, rhd, subjects, walk  # noqa: E402
from nas_import.interpret import interpret  # noqa: E402
from nas_import.model import REASON_CODES, DirectorySpec, Group  # noqa: E402

TESTDATA = os.path.join(HERE, "testdata", "nas_import")
ROOT = "nas-test"


def fail(msg):
    sys.exit("check_nas_import_parsing: " + msg)


def check(cond, msg):
    if not cond:
        fail(msg)


def expect_problem(fn, code, what):
    try:
        fn()
    except content.ContentProblem as exc:
        check(exc.code == code, "%s: expected %s, got %s (%s)" % (what, code, exc.code, exc.sentence))
        return exc
    fail("%s: expected %s, got no problem" % (what, code))


def literal(path):
    """PATH as the file system is to take it: on Windows the \\\\?\\ form, since Win32
    drops a trailing space of a name (which a NAS share can hold)."""
    if os.name == "nt" and isinstance(path, str):
        # Not os.path.abspath, which drops a trailing space too.
        full = path if os.path.isabs(path) else os.path.join(os.getcwd(), path)
        return "\\\\?\\" + full.replace("/", "\\")
    return path


def write(path, data=b""):
    path = literal(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def case_sensitive(folder):
    """Whether two names that differ only in case are two files in FOLDER (not on NTFS)."""
    probe = os.path.join(folder, "case_probe_" + uuid.uuid4().hex)
    try:
        write(os.path.join(probe, "a"), b"a")
        write(os.path.join(probe, "A"), b"A")
        return len(os.listdir(probe)) == 2
    finally:
        shutil.rmtree(probe, ignore_errors=True)


# --------------------------------------------------------------------------- RHD
def qstring(s):
    b = s.encode("utf-16-le")
    return struct.pack("<I", len(b)) + b


def channel(native, custom, order, signal_type, enabled=True):
    # writeRhdChannel.m: names, native/custom order, type, enabled, 6 int16, 2 single
    return (qstring(native) + qstring(custom) + struct.pack("<hhhh", order, 0, signal_type,
                                                              int(enabled))
            + struct.pack("<6h", 0, 0, 0, 0, 0, 0) + struct.pack("<ff", 0.0, 0.0))


def rhd_header(fs=1000.0, n_amp=4, version=(3, 5), n_aux=0, n_dig=1, n_dout=0, n_temp=0,
               n_supply=0, n_adc=0, disabled=0, magic=0xC6912702, group_enabled=1):
    """An RHD2000 header laid out as writeRhdHeader.m writes it (one signal group)."""
    main, sec = version
    b = struct.pack("<Ihh", magic, main, sec)
    b += struct.pack("<f", fs)
    b += struct.pack("<h", 1) + struct.pack("<3f", 1, 1, 7500) + struct.pack("<3f", 1, 1, 7500)
    b += struct.pack("<h", 0) + struct.pack("<2f", 1000, 1000)
    b += qstring("") + qstring("note two") + qstring("")
    if (main == 1 and sec >= 1) or main > 1:
        b += struct.pack("<h", n_temp)
    if (main == 1 and sec >= 3) or main > 1:
        b += struct.pack("<h", 0)
    if main > 1:
        b += qstring("")
    recs = []
    for k in range(n_amp):
        recs.append(channel("A-%03d" % k, "amp%d" % k, k, 0))
    for k in range(disabled):
        recs.append(channel("A-9%02d" % k, "off%d" % k, 900 + k, 0, enabled=False))
    for k in range(n_aux):
        recs.append(channel("A-AUX%d" % k, "aux%d" % k, k, 1))
    for k in range(n_supply):
        recs.append(channel("A-VDD%d" % k, "vdd%d" % k, k, 2))
    for k in range(n_adc):
        recs.append(channel("ANALOG-IN-%d" % k, "adc%d" % k, k, 3))
    for k in range(n_dig):
        recs.append(channel("DIGITAL-IN-%02d" % k, "din%d" % k, k, 4))
    for k in range(n_dout):
        recs.append(channel("DIGITAL-OUT-%02d" % k, "dout%d" % k, k, 5))
    b += struct.pack("<h", 1) + qstring("Port A") + qstring("A")
    # The group's amplifier count: every type-0 record, enabled or not, as the RHX
    # writer stores it (savefile.cpp:380); writeRhdHeader.m stores the enabled ones.
    b += struct.pack("<hhh", group_enabled, len(recs), n_amp + disabled)
    return b + b"".join(recs)


def block_bytes(spb, n_amp, n_aux=0, n_supply=0, n_adc=0, n_dig=1, n_dout=0, n_temp=0):
    # The data block as blockLayout.m describes it, in bytes.
    words = (2 * spb + spb * n_amp + spb // 4 * n_aux + n_supply + n_temp + spb * n_adc
             + spb * (n_dig > 0) + spb * (n_dout > 0))
    return 2 * words


def rhd_file(blocks, extra=0, **kw):
    spb = 60 if kw.get("version", (3, 5))[0] == 1 else 128
    keys = ("n_amp", "n_aux", "n_supply", "n_adc", "n_dig", "n_dout", "n_temp")
    defaults = {"n_amp": 4, "n_dig": 1}
    bk = {k: kw.get(k, defaults.get(k, 0)) for k in keys}
    return rhd_header(**kw) + b"\0" * (blocks * block_bytes(spb, **bk) + extra)


def parse_rhd_bytes(data):
    import io
    return rhd.read_header(io.BytesIO(data), len(data))


def check_rhd():
    # A realistic header: 25 kHz, version 2.0 (temperature sensors: the older software),
    # 64 amplifier channels (+1 disabled), 3 aux, 2 digital in, 1 digital out,
    # 1 temperature sensor, 2 supply, 1 ADC.
    kw = dict(fs=25000.0, n_amp=64, version=(2, 0), n_aux=3, n_dig=2, n_dout=1, n_temp=1,
              n_supply=2, n_adc=1, disabled=1)
    hdr_only = rhd_header(**kw)
    expect_problem(lambda: parse_rhd_bytes(rhd_header(**dict(kw, version=(3, 5)))),
                   "rhd_bad_header", "a temperature sensor in a version-3 header")
    bpb = (128 * 4 + 128 * 2 * 64 + 32 * 2 * 3 + 2 * 2 + 128 * 2 * 1 + 128 * 2 + 128 * 2 + 2 * 1)
    check(block_bytes(128, 64, 3, 2, 1, 2, 1, 1) == bpb, "test arithmetic of a block")
    h = parse_rhd_bytes(hdr_only + b"\0" * (bpb * 3))
    check(h.sample_rate == 25000 and rhd.decimal_text(h.sample_rate) == "25000", "sample rate")
    check(h.num_amplifier_channels == 64, "amplifier channels: %d" % h.num_amplifier_channels)
    check(h.num_aux_input_channels == 3 and h.num_board_dig_in_channels == 2, "aux / dig-in")
    check(h.num_board_dig_out_channels == 1 and h.num_temp_sensor_channels == 1, "dout / temp")
    check(h.header_bytes == len(hdr_only), "header bytes %d != %d" % (h.header_bytes, len(hdr_only)))
    check(h.bytes_per_block == bpb, "bytes per block %d != %d" % (h.bytes_per_block, bpb))
    check(h.samples_per_block == 128 and h.num_data_blocks == 3 and h.num_samples == 384, "blocks")
    # Version 1.0: 60 samples per block, no temperature / board mode / reference fields.
    h1 = parse_rhd_bytes(rhd_file(2, fs=20000.0, n_amp=2, version=(1, 0)))
    check(h1.samples_per_block == 60 and h1.num_samples == 120, "version 1.0 block size")
    check(h1.bytes_per_block == block_bytes(60, 2), "version 1.0 bytes per block")
    # A float32 rate that is not whole: exact decimal text.
    expect_problem(lambda: parse_rhd_bytes(rhd_header(fs=1000.5)), "rhd_bad_header",
                   "a rate RHX does not offer")
    third = parse_rhd_bytes(rhd_header(fs=10000.0 / 3.0)).sample_rate
    check(third == Fraction(10000, 3) and rhd.decimal_text(third) is None,
          "3333.33 Hz is kept as the listed rate 10000/3")
    expect_problem(lambda: parse_rhd_bytes(rhd_file(2, extra=7)), "rhd_partial_block",
                   "a partial block")
    expect_problem(lambda: parse_rhd_bytes(rhd_file(1, magic=0x12345678)), "rhd_bad_magic",
                   "bad magic")
    expect_problem(lambda: parse_rhd_bytes(rhd_header()[:40]), "rhd_truncated", "truncated header")
    expect_problem(lambda: parse_rhd_bytes(b""), "rhd_truncated", "zero bytes")
    expect_problem(lambda: parse_rhd_bytes(rhd_header(fs=0.0)), "rhd_bad_header", "zero rate")
    # Header only: a file with no data block is accepted (0 samples).
    check(parse_rhd_bytes(rhd_header()).num_data_blocks == 0, "a header-only file")
    # Summary: duration is the exact sum; disagreement holds.
    a = parse_rhd_bytes(rhd_file(3))
    b = parse_rhd_bytes(rhd_file(2))
    s = rhd.recording_summary([("b.rhd", b), ("a.rhd", a)])
    check(s.total_samples == 640 and s.duration == Fraction(16, 25), "summary duration %s" % s.duration)
    c = parse_rhd_bytes(rhd_file(1, n_amp=8))
    expect_problem(lambda: rhd.recording_summary([("a.rhd", a), ("c.rhd", c)]),
                   "rhd_header_mismatch", "channel count mismatch")
    d = parse_rhd_bytes(rhd_file(1, fs=2000.0))
    expect_problem(lambda: rhd.recording_summary([("a.rhd", a), ("d.rhd", d)]),
                   "rhd_header_mismatch", "sample rate mismatch")
    e = parse_rhd_bytes(rhd_file(1, n_amp=0))
    expect_problem(lambda: rhd.recording_summary([("e.rhd", e)]), "rhd_no_amplifier_channels",
                   "no amplifier channel")
    # Exact decimals.
    for value, text in ((Fraction(150), "150"), (Fraction(121, 2), "60.5"),
                        (Fraction(384, 25000), "0.01536"), (Fraction(1, 3), None),
                        (Fraction(-5, 4), "-1.25"), (Fraction(0), "0")):
        check(rhd.decimal_text(value) == text, "decimal_text(%s) = %r" % (value, rhd.decimal_text(value)))


# --------------------------------------------------------------------------- MAT
def mat_from(path):
    with open(path, "rb") as fh:
        return mat5.read_variables(fh, os.path.getsize(path))


def mat_bytes(data):
    import io
    return mat5.read_variables(io.BytesIO(data), len(data))


def check_mat():
    with open(os.path.join(TESTDATA, "expected.json"), encoding="utf-8") as fh:
        expected = json.load(fh)["files"]
    check(len(expected) >= 10, "expected.json lists the fixtures")
    for name, want in sorted(expected.items()):
        path = os.path.join(TESTDATA, name)
        if isinstance(want, str):
            expect_problem(lambda: mat_from(path), want, name)
            continue
        got = [[v.name, v.mclass, list(v.dims)] for v in mat_from(path)]
        check(got == want, "%s: read %s, scipy wrote %s" % (name, got, want))
    for name, n in (("epsych_n0_z.mat", 0), ("epsych_n1_z.mat", 1), ("epsych_n5_z.mat", 5),
                    ("epsych_n0_u.mat", 0), ("epsych_n3_u.mat", 3), ("epsych_2x3_z.mat", 6),
                    ("epsych_other_first_z.mat", 4), ("epsych_other_first_u.mat", 2)):
        got = mat5.epsych_trials(mat_from(os.path.join(TESTDATA, name)))
        check(got == n, "%s: %d trials, expected %d" % (name, got, n))
    check(all(v.compressed for v in mat_from(os.path.join(TESTDATA, "epsych_n5_z.mat"))),
          "compressed fixture read as compressed")
    check(not any(v.compressed for v in mat_from(os.path.join(TESTDATA, "epsych_n3_u.mat"))),
          "uncompressed fixture read as uncompressed")
    expect_problem(lambda: mat5.epsych_trials(mat_from(os.path.join(TESTDATA, "no_info_z.mat"))),
                   "mat_not_epsych", "a file lacking Info")
    expect_problem(lambda: mat5.epsych_trials(mat_from(os.path.join(TESTDATA, "no_variables_u.mat"))),
                   "mat_not_epsych", "a file without variables")

    with open(os.path.join(TESTDATA, "epsych_n5_z.mat"), "rb") as fh:
        good = fh.read()
    with open(os.path.join(TESTDATA, "epsych_n3_u.mat"), "rb") as fh:
        good_u = fh.read()
    expect_problem(lambda: mat_bytes(good[:300]), "mat_truncated", "a cut compressed file")
    expect_problem(lambda: mat_bytes(good_u[:600]), "mat_truncated", "a cut uncompressed file")
    expect_problem(lambda: mat_bytes(good + b"\0\0\0"), "mat_truncated", "stray trailing bytes")
    expect_problem(lambda: mat_bytes(good[:100]), "mat_truncated", "shorter than the header")
    expect_problem(lambda: mat_bytes(b"MATL"), "mat_truncated", "four bytes of a header")
    expect_problem(lambda: mat_bytes(b""), "mat_not_mat5", "zero bytes")
    expect_problem(lambda: mat_bytes(b"x" * 400), "mat_not_mat5", "not a MAT file")
    v73 = (b"MATLAB 7.3 MAT-file, Platform: GLNXA64, Created on: Mon Mar  2 10:00:00 2026 HDF5 schema 1.00 ."
           .ljust(116, b" ") + b"\0" * 8 + b"\x00\x02IM") + b"\0" * 512
    expect_problem(lambda: mat_bytes(v73), "mat_v73", "a v7.3 header")
    big = good[:124] + b"\x01\x00MI" + good[128:]
    expect_problem(lambda: mat_bytes(big), "mat_big_endian", "a big-endian header")
    # Damage the first compressed variable's zlib stream right after its tag.
    bad = bytearray(good)
    for k in range(136, 150):
        bad[k] ^= 0x5A
    expect_problem(lambda: mat_bytes(bytes(bad)), "mat_corrupt", "a damaged zlib stream")
    # A tiny but valid session (the ~400-byte files of the profile): 0 trials.
    check(len(good) < 1024 and os.path.getsize(os.path.join(TESTDATA, "epsych_n0_z.mat")) <= 400,
          "the n0 fixture is a tiny session")


# --------------------------------------------------------------------------- names
def check_names():
    p = names.parse_epsych("SUBJ-ID-1255_260307T101500.mat")
    check(p and p.start_local == "2026-03-07 10:15:00" and p.precision == "second"
          and p.suffix is None and p.base_stem == "SUBJ-ID-1255_260307T101500", "second form")
    p = names.parse_epsych("SUBJ-ID-1255_260307T101500_psych.mat")
    check(p and p.suffix == "psych" and p.base_stem == "SUBJ-ID-1255_260307T101500", "suffix")
    p = names.parse_epsych("SUBJ-ID-1255_07-Mar-2026_A.mat")
    check(p and p.date == "2026-03-07" and p.start_local is None and p.precision == "day"
          and p.base_stem == "SUBJ-ID-1255_07-Mar-2026_A", "dd-Mon-yyyy form")
    p = names.parse_epsych("SUBJ-ID-1255_07-Mar-2026.mat")
    check(p and p.base_stem == "SUBJ-ID-1255_07-Mar-2026", "dd-Mon-yyyy without A/B")
    p = names.parse_epsych("SUBJ-ID-1255_260306.mat")
    check(p and p.date == "2026-03-06" and p.precision == "day" and p.form == "ymd", "yyMMdd form")
    for bad in ("test.mat", "test3.mat", "SUBJ-ID-TEST.mat", "SUBJ-ID-TEST-2.mat",
                "SUBJ-ID-1255_7-Mar-2026.mat", "SUBJ-ID-1255_07-Mar-2026_C.mat",
                "SUBJ-ID-1255_07-Mar-2026_psych.mat", "SUBJ-ID-1255_260307T101500_a_b.mat",
                "SUBJ_ID_260307T101500.mat", "SUBJ-ID-1255_260307T101500.MAT",
                "SUBJ-ID-1255_260307t101500.mat", "SUBJ-ID-1255_2603071T01500.mat",
                "SUBJ-ID-1255_٣٢٠٣٠٧T101500.mat"):
        check(names.parse_epsych(bad) is None, "%s should not parse" % bad)
    for bad in ("SUBJ-ID-1255_260230T101500.mat", "SUBJ-ID-1255_260307T240000.mat",
                "SUBJ-ID-1255_260307T106000.mat", "SUBJ-ID-1255_261307T101500.mat",
                "SUBJ-ID-1255_260007T101500.mat", "SUBJ-ID-1255_31-Apr-2026.mat",
                "SUBJ-ID-1255_07-Foo-2026.mat", "SUBJ-ID-1255_260229.mat"):
        try:
            names.parse_epsych(bad)
        except names.BadNameTime:
            continue
        fail("%s should be an invalid date or time" % bad)
    check(names.parse_epsych("SUBJ-ID-1255_240229T000000.mat").date == "2024-02-29", "leap day")
    i = names.parse_intan_folder("SUBJ-ID-1255_260307_101800")
    check(i and i.subject == "SUBJ-ID-1255" and i.start_local == "2026-03-07 10:18:00", "intan")
    i = names.parse_intan_folder("SUBj-ID-1278_261015_094835")
    check(i and i.subject == "SUBj-ID-1278", "intan, subject spelled as written")
    for bad in ("New folder", "SUBJ-ID-1255_260307_101800_extra", "SUBJ-ID-1255_260307-101800",
                "SUBJ ID_260307_101800", "A_B_260307_101800", "SUBJ-ID-1154_impedance_03182026"):
        check(names.parse_intan_folder(bad) is None, "%s should not parse" % bad)
    try:
        names.parse_intan_folder("SUBJ-ID-1255_260307_101860")
        fail("second 60 accepted")
    except names.BadNameTime:
        pass
    check(names.wall_seconds("2026-03-07 10:18:00") - names.wall_seconds("2026-03-07 10:15:00")
          == 180, "wall seconds")
    check(names.wall_seconds("2026-03-08 00:00:10") - names.wall_seconds("2026-03-07 23:59:50")
          == 20, "wall seconds across midnight")


# --------------------------------------------------------------------------- pairing
def check_pairing_rule():
    R, S = pairing.Recording, pairing.Session

    def one(dt, duration=Fraction(600)):
        return pairing.pair_subject([R("r", 10_000, duration)], [S("e", 10_000 + dt)])
    check(one(-600).pair_of == {"r": "e"}, "dt = -10 min is inside (inclusive)")
    check(one(-601).pair_of == {}, "dt = -10 min - 1 s is outside")
    check(one(120).pair_of == {"r": "e"}, "dt = +2 min is inside (inclusive)")
    check(one(121).pair_of == {}, "dt = +2 min + 1 s is outside")
    check(one(-60, Fraction(120)).pair_of == {"r": "e"}, "a recording of exactly 2 min pairs")
    res = one(-60, Fraction(11999, 100))
    check(res.pair_of == {} and "r" in res.short, "a recording under 2 min is short")
    check(one(-60, None).pair_of == {"r": "e"}, "an unknown duration pairs as usual")
    # A rival exactly 30 s further is not ambiguous; 29 s further is.
    res = pairing.pair_subject([R("r", 0, None)], [S("e1", -60), S("e2", -90)])
    check(res.pair_of == {"r": "e1"} and not res.ambiguous_sessions, "a rival 30 s further")
    res = pairing.pair_subject([R("r", 0, None)], [S("e1", -60), S("e2", -89)])
    check(res.pair_of == {} and res.ambiguous_sessions == {"e1", "e2"}
          and res.ambiguous_recordings == {"r"}, "a rival 29 s further is ambiguous")
    # Global one-to-one: two recordings, two sessions, no conflict.
    res = pairing.pair_subject([R("r1", 0, None), R("r2", 3600, None)],
                               [S("e1", -120), S("e2", 3600 - 200)])
    check(res.pair_of == {"r1": "e1", "r2": "e2"}, "two independent pairs")
    # A short recording claims nothing and makes nothing ambiguous.
    res = pairing.pair_subject([R("long", 0, None), R("short", 20, Fraction(60))],
                               [S("e", -100)])
    check(res.pair_of == {"long": "e"} and not res.ambiguous_sessions, "short takes no part")
    # Once a recording is taken, its other candidate is no rival.
    res = pairing.pair_subject([R("r1", 0, None), R("r2", 400, None)],
                               [S("e1", -10), S("e2", 250)])
    check(res.pair_of == {"r1": "e1", "r2": "e2"}, "greedy assignment after a take: %s" % res.pair_of)


# --------------------------------------------------------------------------- fixture tree
TS_GOOD = b"".join(bytes([0x47]) + bytes(187) for _ in range(10))
TS_BAD = TS_GOOD[:188] + b"\x00" + TS_GOOD[189:]
KNOWN = {"SUBJ-ID-1225", "SUBJ-ID-1255", "SUBJ-ID-1278", "SUBJ-ID-1154", "SUBJ-ID-2000"}
E = "epsych_files/Data"
I = "intan_files/Data"  # noqa: E741


def fixture(name):
    with open(os.path.join(TESTDATA, name), "rb") as fh:
        return fh.read()


def build_tree(root):
    n5, n0, n1, n3 = (fixture("epsych_n5_z.mat"), fixture("epsych_n0_z.mat"),
                      fixture("epsych_n1_z.mat"), fixture("epsych_n3_u.mat"))
    e = os.path.join(root, *E.split("/"))
    i = os.path.join(root, *I.split("/"))

    def ep(rel, data=b""):
        write(os.path.join(e, *rel.split("/")), data)

    def rec(rel, data=b""):
        write(os.path.join(i, *rel.split("/")), data)
    s = "SUBJ-ID-1255/"
    ep(s + "SUBJ-ID-1255_260307T101500.mat", n5)
    ep(s + "SUBJ-ID-1255_260307T101500_psych.mat", n5)           # twin: same bytes
    ep(s + "SUBJ-ID-1255_260307T101500.ts", TS_GOOD)
    ep(s + "SUBJ-ID-1255_260307T101500-2.ts", TS_GOOD)
    ep(s + "SUBJ-ID-1255_260307T101500_conv.mp4", b"not checked")
    ep(s + "SUBJ-ID-1255_260308T090000.mat", n0)                 # tiny session, 0 trials
    ep(s + "SUBJ-ID-1255_260309T090000.ts", TS_GOOD)             # orphan video
    ep(s + "SUBJ-ID-1255_260310T090000.mat", n1)
    ep(s + "SUBJ-ID-1255_260310T090000.ts")                      # zero-byte video
    ep(s + "SUBJ-ID-1255_260310T090000-2.ts", TS_BAD)            # no sync byte
    ep(s + "SUBJ-ID-1255_260310T090000-2_conv.mp4", b"x")        # its source is held
    ep(s + "SUBJ-ID-1255_260311T090000.mat")                     # zero-byte session file
    ep(s + "SUBJ-ID-1255_260312T090000.mat", fixture("no_info_z.mat"))
    ep(s + "SUBJ-ID-1255_260313T250000.mat", n1)                 # invalid time
    ep(s + "SUBJ-ID-1255_260314T090000.mat", fixture("v4.mat"))  # not MAT 5.0
    ep(s + "SUBJ-ID-1255_260315T090000_conv.mp4", b"x")          # no .ts, but a .mat
    ep(s + "SUBJ-ID-1255_260315T090000.mat", n1)
    ep(s + "SUBJ-ID-1255_07-Mar-2026_A.mat", n3)
    ep(s + "SUBJ-ID-1255_07-Mar-2026_B.mat", n1)
    ep(s + "SUBJ-ID-1255_260306.mat", n1)
    for stray in ("test.mat", "test3.mat", "SUBJ-ID-TEST.mat", "SUBJ-ID-TEST-2.mat", "notes.txt"):
        ep(s + stray, n1)
    ep(s + ".DS_Store", b"x")
    ep(s + "~$lock.docx", b"x")
    ep("loose_in_data.mat", n1)                                  # directly in Data
    ep("SUBJ-ID-1255/deeper/SUBJ-ID-1255_260320T090000.mat", n1)  # epsych is flat
    ep("TEST/TEST_260101T101010.mat", n1)
    ep("TEST_SUBJECT/whatever.mat", b"")
    ep("SUBJ-ID-TEST/SUBJ-ID-TEST_260101T101010.mat", n1)
    ep("videos/SUBJ-ID-1255_260101T101010.ts", TS_GOOD)
    ep("SUBJ-ID-1225/SUBJ-ID-1225_260709T094900.mat", n5)        # pairs with the mislabelled folder
    ep("SUBJ-ID-1278/SUBJ-ID-1278_261015T094500.mat", n5)        # pairs with the case variant
    ep("SUBJ-ID-2000/SUBJ-ID-2000_260401T100000.mat", n5)
    ep("SUBJ-ID-2000/SUBJ-ID-2000_260401T100000_delay.mat", n1)  # twin, other trial count
    ep("SUBJ-ID-2000/SUBJ-ID-2000_260402T095800.mat", n5)        # ambiguous pair
    ep("SUBJ-ID-2000/SUBJ-ID-2000_260402T095810.mat", n5)
    ep("SUBJ-ID-2000/SUBJ-ID-2000_260403T095900.mat", n5)        # only a short recording near
    ep("SUBJ-ID-2000/subj-id-2000_260408T100000.mat", n5)        # same stamp, subject case differs
    ep("SUBJ-ID-2000/SUBJ-ID-2000_260408T100000.mat", n5)

    rec("SUBJ-ID-1255/SUBJ-ID-1255_260307_101800/SUBJ-ID-1255_260307_101800.rhd", rhd_file(400))
    rec("SUBJ-ID-1255/SUBJ-ID-1255_260307_101800/SUBJ-ID-1255_260307_101900.rhd", rhd_file(400))
    rec("SUBJ-ID-1255/SUBJ-ID-1255_260307_101800/SUBJ-ID-1255_260307_102000.rhd", rhd_file(200))
    rec("SUBJ-ID-1255/SUBJ-ID-1255_260307_101800/settings.xml", b"<xml/>")
    rec("SUBJ-ID-1255/SUBJ-ID-1255_260307_101800/_manifest.json", b"{}")
    rec("SUBJ-ID-1255/SUBJ-ID-1255_260307_101800/notes_260307_101805.txt")   # RHX's, zero bytes
    rec("SUBJ-ID-1255/SUBJ-ID-1255_260307_101800/empty.txt")
    rec("SUBJ-ID-1255/SUBJ-ID-1255_260307_101800/sub/notes.txt", b"nested")
    rec("SUBJ-ID-1225/SUBJ-ID-1255_260709_095155/SUBJ-ID-1255_260709_095155.rhd", rhd_file(1000))
    rec("SUBJ-ID-1225/SUBJ-ID-1255_260709_095155/settings.xml", b"<xml subject='stale'/>")
    rec("SUBJ-ID-1278/SUBj-ID-1278_261015_094835/a.rhd", rhd_file(1000))
    rec("SUBJ-ID-1154/SUBJ-ID-1154_impedance_03182026.csv", b"ch,z\n")
    os.makedirs(os.path.join(i, "New folder"))
    rec("TEST_260619_144257/TEST_260619_144257.rhd", rhd_file(5))
    rec(".DS_Store", b"x")
    rec("@eaDir/thumb/a.jpg", b"x")
    rec("@eaDir/b.jpg", b"x")
    rec("SUBJ-ID-2000/SUBJ-ID-2000_260402_100000/a.rhd", rhd_file(1000))
    rec("SUBJ-ID-2000/SUBJ-ID-2000_260403_100000/a.rhd", rhd_file(500))         # short
    rec("SUBJ-ID-2000/SUBJ-ID-2000_260404_100000/a.rhd", rhd_file(10, extra=5))  # partial block
    rec("SUBJ-ID-2000/SUBJ-ID-2000_260405_100000/a.rhd", rhd_file(10))
    rec("SUBJ-ID-2000/SUBJ-ID-2000_260405_100000/b.rhd", rhd_file(10, n_amp=8))  # mismatch
    rec("SUBJ-ID-2000/SUBJ-ID-2000_260406_100000/a.rhd", rhd_file(10, magic=1))  # bad magic
    rec("SUBJ-ID-2000/SUBJ-ID-2000_260407_100000/settings.xml", b"<xml/>")        # no .rhd
    rec("SUBJ-ID-2000/notarecording/x.txt", b"x")
    rec("SUBJ-ID-2000/SUBJ-ID-2000_261332_100000/a.rhd", rhd_file(1))            # invalid date
    rec("SUBJ-ID-2000/SUBJ-ID-2000_260409_100000/a.rhd", rhd_file(10))
    rec("SUBJ-ID-2000/SUBJ-ID-2000_260409_100000/sub/b.rhd", rhd_file(10))        # nested .rhd
    rec("SUBJ-ID-2000/SUBJ-ID-2000_260410_100000/info.rhd", rhd_header())         # split, no time.dat
    rec("SUBJ-ID-2000/SUBJ-ID-2000_260410_100000/amplifier.dat", b"\0" * 16)
    rec("loose.txt", b"x")
    os.makedirs(os.path.join(root, "outside"))
    write(os.path.join(root, "outside", "target.mat"), n1)
    try:
        os.symlink(os.path.join(root, "outside", "target.mat"),
                   os.path.join(e, "SUBJ-ID-1255", "SUBJ-ID-1255_260316T090000.mat"))
        return True
    except (OSError, NotImplementedError):
        return False


SPECS = [DirectorySpec(ROOT, E, "epsych", rig="RIG3", time_zone="America/New_York", min_age_min=1440,
                       paired_by=I),
         DirectorySpec(ROOT, I, "intan", rig="RIG3", pair_with=E, time_zone="America/New_York",
                       min_age_min=1440)]


# The ePsych directory on its own (no pairing configured), for single-listing checks.
E_ALONE = dataclasses.replace(SPECS[0], paired_by=None)


def scan(root, overrides=()):
    listings = [walk.walk(root, spec) for spec in SPECS]
    return listings, interpret(listings, {ROOT: root}, KNOWN, overrides)


def by_key(result):
    return {g.key: g for g in result.groups}


def held_codes(result):
    return {h.path: h.reason_code for h in result.held}


def rk(path):
    return "recording:%s:%s/%s" % (ROOT, I, path)


def bk(path):
    return "behavior:%s:%s/%s" % (ROOT, E, path)


def check_tree(root, symlinked):
    listings, res = scan(root)
    check(res.complete and all(listing.complete for listing in listings), "complete listing")
    G = by_key(res)
    H = held_codes(res)
    RP = {r.path: r.reason_code for r in res.reported}

    # Accounting against an independent count of the tree (os.walk, no links followed).
    on_disk = 0
    for spec in SPECS:
        for _d, _dirs, files in os.walk(os.path.join(root, *spec.path.split("/"))):
            on_disk += len(files)
    in_groups = sum(len(g.files) + len(g.held_files) for g in res.groups)
    ignored = sum(i.file_count for i in res.ignored)
    total = in_groups + len(res.held) + len([r for r in res.reported if not r.is_dir]) + ignored
    check(total == on_disk, "registered + held + reported + ignored = %d, files on disk %d"
          % (total, on_disk))
    check({i.path.rsplit("/", 1)[1] for i in res.ignored} == {".DS_Store", "~$lock.docx", "@eaDir"},
          "ignored entries: %s" % [i.path for i in res.ignored])
    check([i.file_count for i in res.ignored if i.path.endswith("@eaDir")] == [2],
          "files beneath @eaDir counted")

    # The twin session with videos, paired with its recording.
    g = G[bk("SUBJ-ID-1255/SUBJ-ID-1255_260307T101500")]
    check(g.status == "ready" and g.subject_id == "SUBJ-ID-1255", "twin session ready")
    check(g.detail == {"trials_completed": 5}, "twin trials %s" % g.detail)
    check(len(g.files) == 5 and not g.held_files, "twin files: %s" % [f.path for f in g.files])
    roles = {f.path.rsplit("/", 1)[1]: (f.role, f.format, f.attributes.get("kind")) for f in g.files}
    check(roles["SUBJ-ID-1255_260307T101500.mat"] == ("raw", "mat", "epsych"), "mat role")
    check(roles["SUBJ-ID-1255_260307T101500_psych.mat"] == ("raw", "mat", "epsych"), "twin role")
    check(roles["SUBJ-ID-1255_260307T101500-2.ts"] == ("video", "ts", "video"), "ts role")
    conv = [f for f in g.files if f.path.endswith("_conv.mp4")][0]
    check(conv.role == "video" and conv.attributes["kind"] == "video_converted"
          and conv.attributes["converted_from"] == "%s/SUBJ-ID-1255/SUBJ-ID-1255_260307T101500.ts" % E,
          "converted video attributes %s" % conv.attributes)
    check(all("source_mtime" in f.attributes for f in g.files), "source_mtime on every file")
    check(g.pairing.status == "paired" and g.pairing.delta_s == -180, "paired %s" % (g.pairing,))
    rec = G[rk("SUBJ-ID-1255/SUBJ-ID-1255_260307_101800")]
    check(g.session_path == rec.session_path and g.label == rec.label, "joins the recording's session")
    check(ids.group_session_id(g) == ids.group_session_id(rec), "same session id")
    check(g.start_local == "2026-03-07 10:15:00" and g.precision == "second", "epsych start")
    check(g.source_value == "SUBJ-ID-1255_260307T101500", "source value %s" % g.source_value)
    check(any(n.code == "epsych_suffix" for n in g.notes), "suffix noted")

    # The recording: what RHX writes, raw/intan; a zero-byte file of it held inside it; any
    # other file, at any depth, held by itself, outside the group.
    check(rec.status == "ready" and rec.subject_id == "SUBJ-ID-1255", "recording ready")
    check(rec.detail == {"acquisition_system_code": "intan_rhx", "modality": "ephys",
                         "sample_rate_hz": "1000", "n_channels": 4, "duration_s": "128"},
          "recording detail %s" % rec.detail)
    check(rec.duration == Fraction(128) and rec.start_local == "2026-03-07 10:18:00", "duration/start")
    check(len(rec.files) == 4, "recording files %s" % [f.path for f in rec.files])
    for name in ("_manifest.json", "empty.txt", "sub/notes.txt"):
        check(H.get("%s/%s" % (rec.source_path, name)) == "not_acquisition_output",
              "%s in a recording folder: %s" % (name, H.get("%s/%s" % (rec.source_path, name))))
    check(all(f.role == "raw" and f.attributes["kind"] == "raw" and f.attributes["reader"] == "intan"
              for f in rec.files), "recording artifact attributes")
    fmts = sorted(f.format for f in rec.files)
    check(fmts == ["rhd", "rhd", "rhd", "xml"], "formats %s" % fmts)
    check([h.reason_code for h in rec.held_files] == ["zero_byte"], "zero-byte file held in group")
    check(rec.pairing.status == "paired", "recording paired")

    # Tiny session: registered with 0 trials, unpaired, own file-path session.
    g = G[bk("SUBJ-ID-1255/SUBJ-ID-1255_260308T090000")]
    check(g.status == "ready" and g.detail == {"trials_completed": 0}, "tiny session")
    check(g.session_path == "%s/SUBJ-ID-1255/SUBJ-ID-1255_260308T090000.mat" % E
          and g.label == "SUBJ-ID-1255_260308T090000", "unpaired session path/label")
    check(g.pairing.status == "unpaired", "tiny session unpaired")

    pre = "%s/SUBJ-ID-1255/" % E
    check(H[pre + "SUBJ-ID-1255_260309T090000.ts"] == "video_without_mat", "orphan video held")
    g = G[bk("SUBJ-ID-1255/SUBJ-ID-1255_260310T090000")]
    check(g.status == "ready", "session with bad videos still ready")
    hf = {h.path.rsplit("/", 1)[1]: h.reason_code for h in g.held_files}
    check(hf == {"SUBJ-ID-1255_260310T090000.ts": "zero_byte",
                 "SUBJ-ID-1255_260310T090000-2.ts": "video_not_mpeg_ts",
                 "SUBJ-ID-1255_260310T090000-2_conv.mp4": "converted_video_source_held"},
          "held files of the video session %s" % hf)
    g = G[bk("SUBJ-ID-1255/SUBJ-ID-1255_260311T090000")]
    check(g.status == "held" and g.hold.reason_code == "no_valid_epsych_file"
          and g.held_files[0].reason_code == "zero_byte", "zero-byte session file")
    g = G[bk("SUBJ-ID-1255/SUBJ-ID-1255_260312T090000")]
    check(g.status == "held" and g.held_files[0].reason_code == "mat_not_epsych", "no Info")
    g = G[bk("SUBJ-ID-1255/SUBJ-ID-1255_260314T090000")]
    check(g.held_files[0].reason_code == "mat_not_mat5", "v4 file held")
    g = G[bk("SUBJ-ID-1255/SUBJ-ID-1255_260315T090000")]
    check(g.status == "ready" and g.held_files[0].reason_code == "converted_video_without_source",
          "a _conv.mp4 without its .ts")
    check(H[pre + "SUBJ-ID-1255_260313T250000.mat"] == "invalid_name_time", "invalid time held")
    for stray in ("test.mat", "test3.mat", "SUBJ-ID-TEST.mat", "SUBJ-ID-TEST-2.mat", "notes.txt"):
        check(H[pre + stray] == "unrecognised_name", "stray %s held" % stray)
    check(H["%s/loose_in_data.mat" % E] == "not_in_subject_folder", "file directly in Data")
    check(H[pre + "deeper/SUBJ-ID-1255_260320T090000.mat"] == "unexpected_depth", "deeper file")
    if symlinked:
        check(H[pre + "SUBJ-ID-1255_260316T090000.mat"] == "symbolic_link", "a symlink is held")

    # Date-only sessions: their own sessions, 12:00, never paired.
    for stem, n in (("SUBJ-ID-1255_07-Mar-2026_A", 3), ("SUBJ-ID-1255_07-Mar-2026_B", 1),
                    ("SUBJ-ID-1255_260306", 1)):
        g = G[bk("SUBJ-ID-1255/" + stem)]
        check(g.status == "ready" and g.precision == "day" and g.start_local is None
              and g.detail == {"trials_completed": n}, "date-only %s" % stem)
        check(g.pairing.status == "date_only" and g.occurred_local.endswith(" 12:00:00"),
              "date-only %s not paired" % stem)
        attrs = ids.event_attributes(g, "abc123")
        check(attrs["occurred_precision"] == "day"
              and attrs["occurred_at_source"] == "ePsych file name (date only)", "date-only attrs")

    # Folders that are not known subjects: HELD (unknown_subject), never set aside silently.
    for path in ("%s/TEST/TEST_260101T101010.mat" % E, "%s/TEST_SUBJECT/whatever.mat" % E,
                 "%s/SUBJ-ID-TEST/SUBJ-ID-TEST_260101T101010.mat" % E,
                 "%s/videos/SUBJ-ID-1255_260101T101010.ts" % E,
                 "%s/TEST_260619_144257/TEST_260619_144257.rhd" % I):
        owner = [g for g in res.groups if path in g.all_paths()]
        if owner:
            check(owner[0].status == "held" and owner[0].hold.reason_code == "unknown_subject",
                  "%s in an unknown folder: %s %s" % (path, owner[0].status, owner[0].hold))
        else:
            check(H.get(path) == "unknown_subject", "%s held: %s" % (path, H.get(path)))
    check(not [r for r in res.reported if not r.is_dir], "nothing reported without an override")
    check(RP.get("%s/New folder" % I) == "empty_folder", "New folder reported as empty")

    # Mislabelled folder: held; its ePsych partner held too.
    g = G[rk("SUBJ-ID-1225/SUBJ-ID-1255_260709_095155")]
    check(g.status == "held" and g.hold.reason_code == "subject_mismatch", "mislabelled folder held")
    e = G[bk("SUBJ-ID-1225/SUBJ-ID-1225_260709T094900")]
    check(e.status == "held" and e.hold.reason_code == "paired_recording_held",
          "partner of the mislabelled folder: %s %s" % (e.status, e.hold))
    # Case variant: accepted and noted.
    g = G[rk("SUBJ-ID-1278/SUBj-ID-1278_261015_094835")]
    check(g.status == "ready" and g.subject_id == "SUBJ-ID-1278"
          and any(n.code == "subject_name_case_variant" for n in g.notes), "case variant")
    check(G[bk("SUBJ-ID-1278/SUBJ-ID-1278_261015T094500")].session_path == g.session_path,
          "case-variant recording pairs")
    check(H["%s/SUBJ-ID-1154/SUBJ-ID-1154_impedance_03182026.csv" % I] == "not_in_recording_folder",
          "impedance csv held")
    check(H["%s/loose.txt" % I] == "not_in_subject_folder", "loose file in Data")

    # Trials disagree; ambiguous pairing; short recording; duplicate subject spelling.
    check(G[bk("SUBJ-ID-2000/SUBJ-ID-2000_260401T100000")].hold.reason_code == "epsych_trials_disagree",
          "twin trial counts disagree")
    for stem in ("SUBJ-ID-2000_260402T095800", "SUBJ-ID-2000_260402T095810"):
        g = G[bk("SUBJ-ID-2000/" + stem)]
        check(g.status == "held" and g.hold.reason_code == "pairing_ambiguous", "%s ambiguous" % stem)
    g = G[rk("SUBJ-ID-2000/SUBJ-ID-2000_260402_100000")]
    check(g.status == "ready" and g.pairing.status == "ambiguous", "ambiguous recording stays ready")
    g = G[rk("SUBJ-ID-2000/SUBJ-ID-2000_260403_100000")]
    check(g.status == "ready" and g.pairing.status == "short", "short recording")
    g = G[bk("SUBJ-ID-2000/SUBJ-ID-2000_260403T095900")]
    check(g.status == "ready" and g.pairing.status == "unpaired"
          and "at least 120 s" in g.pairing.note, "near a short recording: %s" % g.pairing.note)
    for stem in ("subj-id-2000_260408T100000", "SUBJ-ID-2000_260408T100000"):
        if not case_sensitive(os.path.dirname(root)):
            break                       # one file on this file system (NTFS): no duplicate
        check(G[bk("SUBJ-ID-2000/" + stem)].hold.reason_code == "epsych_duplicate_session",
              "duplicate spelling %s" % stem)
    for folder, code in (("SUBJ-ID-2000_260404_100000", "rhd_partial_block"),
                         ("SUBJ-ID-2000_260405_100000", "rhd_header_mismatch"),
                         ("SUBJ-ID-2000_260406_100000", "rhd_bad_magic"),
                         ("SUBJ-ID-2000_260409_100000", "rhd_in_subfolder"),
                         ("SUBJ-ID-2000_260410_100000", "intan_split_no_time")):
        g = G[rk("SUBJ-ID-2000/" + folder)]
        check(g.status == "held" and g.hold.reason_code == code,
              "%s: %s %s" % (folder, g.status, g.hold))
    pre2 = "%s/SUBJ-ID-2000/" % I
    g = G[rk("SUBJ-ID-2000/SUBJ-ID-2000_260407_100000")]
    check(g.status == "held" and g.hold.reason_code == "recording_folder_without_rhd",
          "a recording folder without .rhd is a held group")
    check(H[pre2 + "notarecording/x.txt"] == "unrecognised_folder", "unrecognised folder")
    check(H[pre2 + "SUBJ-ID-2000_261332_100000/a.rhd"] == "invalid_name_time", "invalid folder date")

    for h in res.held:
        check(h.reason_code in REASON_CODES and h.sentence, "held item without code/sentence")
    for g in res.groups:
        if g.hold is not None:
            check(g.hold.reason_code in REASON_CODES, "group hold code")
    return listings, res


def check_overrides(root):
    good = ("﻿root,relative_path,subject_id,reason\n"
            "nas-test,intan_files/Data/SUBJ-ID-1225/SUBJ-ID-1255_260709_095155,SUBJ-ID-1225,"
            "\"folder and timing say 1225, name is a typo\"\n"
            "nas-test,epsych_files/Data/SUBJ-ID-1255/SUBJ-ID-1255_260308T090000.mat,skip,a test run\n"
            "nas-test,intan_files/Data/SUBJ-ID-2000/SUBJ-ID-2000_260403_100000,SUBJ-ID-9999,typo\n"
            "nas-test,intan_files/Data/no/such/folder,SUBJ-ID-1255,unused\n")
    ov = subjects.parse_overrides(good)
    check(len(ov) == 4 and ov[1].skip and ov[1].subject_id is None and ov[0].line == 2,
          "parsed overrides %s" % (ov,))
    for bad, why in (("root,path,subject_id,reason\n", "header"),
                     ("root,relative_path,subject_id,reason\nnas-test,a/b,S\n", "3 fields"),
                     ("root,relative_path,subject_id,reason\nnas-test,a/b,S,\n", "empty reason"),
                     ("root,relative_path,subject_id,reason\nnas-test,a/b, S,r\n", "space"),
                     ("root,relative_path,subject_id,reason\nnas-test,../b,S,r\n", "dot-dot"),
                     ("root,relative_path,subject_id,reason\nnas-test,a\\b,S,r\n", "backslash"),
                     ("root,relative_path,subject_id,reason\nnas-test,a/b,S,r\nnas-test,a/b,T,r\n",
                      "duplicate"), ("", "empty file")):
        try:
            subjects.parse_overrides(bad)
        except subjects.OverrideError:
            continue
        fail("a malformed overrides file was accepted (%s)" % why)

    _listings, res = scan(root, ov)
    G = by_key(res)
    g = G[rk("SUBJ-ID-1225/SUBJ-ID-1255_260709_095155")]
    check(g.status == "ready" and g.subject_id == "SUBJ-ID-1225" and g.override is not None,
          "the override names the subject")
    attrs = ids.event_attributes(g, "abc")
    check(attrs["import"]["override"] == {"subject_id": "SUBJ-ID-1225",
                                          "reason": "folder and timing say 1225, name is a typo"},
          "override stored on the event %s" % attrs["import"])
    e = G[bk("SUBJ-ID-1225/SUBJ-ID-1225_260709T094900")]
    check(e.status == "ready" and e.session_path == g.session_path, "partner joins after override")
    s = G[bk("SUBJ-ID-1255/SUBJ-ID-1255_260308T090000")]
    check(s.status == "skipped" and s.hold.reason_code == "override_skip", "skip override")
    u = G[rk("SUBJ-ID-2000/SUBJ-ID-2000_260403_100000")]
    check(u.status == "held" and u.hold.reason_code == "override_unknown_subject",
          "override naming an unknown subject")
    check([o.line for o in res.unused_overrides] == [5], "unused override reported")
    two = ("root,relative_path,subject_id,reason\n"
           "nas-test,intan_files/Data/SUBJ-ID-1225/SUBJ-ID-1255_260709_095155,SUBJ-ID-1225,r\n"
           "nas-test,intan_files/Data/SUBJ-ID-1225/SUBJ-ID-1255_260709_095155/settings.xml,"
           "SUBJ-ID-1225,r\n")
    try:
        scan(root, subjects.parse_overrides(two))
        fail("two overrides of one group were accepted")
    except subjects.OverrideError:
        pass


def check_ids_and_stability(root, first):
    _l, again = scan(root)
    check(again == first, "two scans of an unchanged tree differ")
    check([ids.signature(g) for g in again.groups] == [ids.signature(g) for g in first.groups],
          "signatures differ between identical scans")
    G = by_key(first)
    rec = G[rk("SUBJ-ID-1255/SUBJ-ID-1255_260307_101800")]
    path = "%s/SUBJ-ID-1255/SUBJ-ID-1255_260307_101800" % I
    check(ids.NAMESPACE == uuid.UUID("8061b6cb-00dc-44fb-b6a9-c3f8ac5ab649"), "namespace changed")
    check(ids.group_event_id(rec) == str(uuid.uuid5(ids.NAMESPACE, "event:recording:%s:%s"
                                                     % (ROOT, path))), "event id")
    check(ids.group_session_id(rec) == str(uuid.uuid5(ids.NAMESPACE, "session:%s:%s"
                                                       % (ROOT, path))), "session id")
    beh = G[bk("SUBJ-ID-1255/SUBJ-ID-1255_260307T101500")]
    check(ids.group_event_id(beh) == str(uuid.uuid5(ids.NAMESPACE, "event:behavior:%s:%s/%s"
          % (ROOT, E, "SUBJ-ID-1255/SUBJ-ID-1255_260307T101500"))), "behavior event id")
    src = ids.digest_source(rec)
    check(set(src) == {"digest_format", "event_type", "event_id", "subject_id", "session_id",
                       "occurred_at_local", "time_zone", "occurred_precision", "detail", "import"},
          "digest source keys %s" % sorted(src))
    check(ids.client_digest(rec) == ids.sha256_text(json.dumps(src, sort_keys=True,
                                                               separators=(",", ":"))),
          "digest is SHA-256 of canonical JSON")
    a1, a2 = ids.event_attributes(rec, "v1"), ids.event_attributes(rec, "v2-dirty")
    check(a1["client_digest"] == a2["client_digest"], "the tool's version changes the digest")
    check(a1["captured_by_tool"] == "import_nas_files" and a1["occurred_at_source"]
          == "recording folder name" and a1["code_version"] == "v1" and
          a1["import"] == {"tool": "import_nas_files", "layout": "intan", "root": ROOT, "path": path,
                           "source_value": "SUBJ-ID-1255_260307_101800"}, "attributes %s" % a1)
    try:
        ids.canonical_json({"x": 1.5})
        fail("a float passed canonical_json")
    except TypeError:
        pass
    check(ids.mtime_text(0) == "1970-01-01T00:00:00.000000000Z", "mtime_text(0)")
    check(ids.mtime_text(1_700_000_000_123_456_789) == "2023-11-14T22:13:20.123456789Z",
          "mtime_text keeps nanoseconds")

    # A file added to an Intan folder: signature changes, key and digest do not.
    folder = os.path.join(root, *path.split("/"))
    write(os.path.join(folder, "kilosort4", "spike_times.npy"), b"a sorter's")
    _l, res = scan(root)
    check(ids.signature(by_key(res)[rec.key]) == ids.signature(rec),
          "a file that is not the acquisition system's changed the recording's signature")
    write(os.path.join(folder, "notes_260307_102100.txt"), b"later")
    _l, res = scan(root)
    rec2 = by_key(res)[rec.key]
    check(rec2.key == rec.key and ids.signature(rec2) != ids.signature(rec),
          "an added file must change the signature but not the key")
    check(ids.client_digest(rec2) == ids.client_digest(rec), "an added non-.rhd file changed the digest")
    # A touched file (same bytes, new mtime) changes the signature.
    xml = os.path.join(folder, "settings.xml")
    st = os.stat(xml)
    os.utime(xml, ns=(st.st_atime_ns, st.st_mtime_ns + 1000))   # NTFS keeps 100 ns steps
    _l, res = scan(root)
    check(ids.signature(by_key(res)[rec.key]) != ids.signature(rec2), "touch changes the signature")
    # A twin added to an ePsych session keeps its key and event id.
    epath = os.path.join(root, *E.split("/"), "SUBJ-ID-1255")
    shutil.copyfile(os.path.join(epath, "SUBJ-ID-1255_260308T090000.mat"),
                    os.path.join(epath, "SUBJ-ID-1255_260308T090000_rand.mat"))
    _l, res = scan(root)
    tiny_old = G[bk("SUBJ-ID-1255/SUBJ-ID-1255_260308T090000")]
    tiny = by_key(res)[tiny_old.key]
    check(len(tiny.files) == 2 and ids.group_event_id(tiny) == ids.group_event_id(tiny_old)
          and ids.signature(tiny) != ids.signature(tiny_old), "a twin added later")
    # The pairing changes the session, hence the digest.
    lone = dataclasses.replace(beh, session_path="elsewhere.mat")
    check(ids.client_digest(lone) != ids.client_digest(beh), "the session is in the digest")


def check_walker(root):
    spec = E_ALONE
    # Spelling, missing, unclean paths, outside the root.
    for bad_path, exc in (("epsych_files/data", walk.SpellingMismatch),
                          ("epsych_files/Nope", walk.DirectoryMissing)):
        try:
            walk.walk(root, dataclasses.replace(spec, path=bad_path))
            fail("%s was not refused" % bad_path)
        except exc:
            pass
    for bad_path in ("../x", "/abs", "a//b", "a/", "a\\b", " a"):
        try:
            walk.walk(root, dataclasses.replace(spec, path=bad_path))
            fail("unclean path %r accepted" % bad_path)
        except ValueError:
            pass
    try:
        os.symlink(os.path.join(root, "outside"), os.path.join(root, "linked"))
        try:
            walk.walk(root, dataclasses.replace(spec, path="linked"))
            fail("a directory reached through a link was listed")
        except walk.OutsideRoot:
            pass
    except (OSError, NotImplementedError):
        pass
    # A folder that cannot be listed: the listing says so and is incomplete.
    target = os.path.join(root, *E.split("/"), "SUBJ-ID-2000")
    real = os.scandir

    def failing(path="."):
        if os.path.abspath(str(path)) == os.path.abspath(target):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)
    os.scandir = failing
    try:
        listing = walk.walk(root, spec)
    finally:
        os.scandir = real
    check(not listing.complete and [u.path for u in listing.unreadable] == ["%s/SUBJ-ID-2000" % E]
          and listing.unreadable[0].is_dir, "an unreadable folder: %s" % (listing.unreadable,))
    check(not any(f.path.startswith("%s/SUBJ-ID-2000/" % E) for f in listing.files),
          "files listed from an unreadable folder")
    res = interpret([listing], {ROOT: root}, KNOWN)
    check(not res.complete and res.unreadable, "interpretation of an incomplete listing")
    # A file that cannot be stat'ed is unreadable too.
    real_lstat = walk._lstat

    def failing_lstat(entry):
        if entry.name == "SUBJ-ID-1255_260306.mat":
            raise PermissionError(13, "Permission denied", entry.path)
        return real_lstat(entry)
    walk._lstat = failing_lstat
    try:
        listing = walk.walk(root, spec)
    finally:
        walk._lstat = real_lstat
    check(not listing.complete and [u.path for u in listing.unreadable]
          == ["%s/SUBJ-ID-1255/SUBJ-ID-1255_260306.mat" % E] and not listing.unreadable[0].is_dir,
          "an unstat-able file: %s" % (listing.unreadable,))
    # mtime_ns is the integer st_mtime_ns.
    listing = walk.walk(root, spec)
    f = listing.files[0]
    st = os.stat(os.path.join(root, *f.path.split("/")))
    check(isinstance(f.mtime_ns, int) and f.mtime_ns == st.st_mtime_ns and f.size == st.st_size,
          "size and mtime_ns as listed")


def check_changed_during_scan(root):
    spec = E_ALONE
    listing = walk.walk(root, spec)
    target = [f for f in listing.files if f.path.endswith("SUBJ-ID-1255_260306.mat")][0]
    with open(os.path.join(root, *target.path.split("/")), "ab") as fh:
        fh.write(b"\0" * 8)
    res = interpret([listing], {ROOT: root}, KNOWN)
    g = by_key(res)[bk("SUBJ-ID-1255/SUBJ-ID-1255_260306")]
    check(g.status == "held" and g.held_files[0].reason_code == "changed_during_scan",
          "a file that grew after the listing: %s" % (g.held_files,))


def check_ts():
    import io
    check(content.check_mpeg_ts(io.BytesIO(TS_GOOD), len(TS_GOOD)) == 8, "MPEG-TS packets checked")
    expect_problem(lambda: content.check_mpeg_ts(io.BytesIO(TS_BAD), len(TS_BAD)),
                   "video_not_mpeg_ts", "missing sync byte")
    expect_problem(lambda: content.check_mpeg_ts(io.BytesIO(b"\x47" * 100), 100),
                   "video_not_mpeg_ts", "shorter than a packet")


class CountingOpener:
    """Stands in for content.open_listed, counting the files opened."""

    def __init__(self, fail_paths=()):
        self.real = content.open_listed
        self.opened = []
        self.fail_paths = set(fail_paths)

    def __call__(self, root_path, listed):
        self.opened.append(listed.path)
        if listed.path in self.fail_paths:
            raise content.ContentProblem("unreadable_file", "made unreadable by the test")
        return self.real(root_path, listed)

    def __enter__(self):
        content.open_listed = self
        return self

    def __exit__(self, *exc):
        content.open_listed = self.real


def without_headers(res):
    return dataclasses.replace(res, headers={})


def check_cache(tmp):
    root = os.path.join(tmp, "cache_root")
    build_tree(root)
    listings = [walk.walk(root, spec) for spec in SPECS]
    with CountingOpener() as cold_open:
        cold = interpret(listings, {ROOT: root}, KNOWN)
    check(cold_open.opened and len(cold.headers) == len(set(cold_open.opened)),
          "every fresh read gives one header entry")
    for key, entry in cold.headers.items():
        check(isinstance(key, tuple) and len(key) == 4 and entry["reader"] in
              (mat5.READER, rhd.READER, rhd.INFO_READER, content.TS_READER),
              "header entry shape %r" % (key,))
        ids.canonical_json(entry)                      # JSON-ready, no float
    problems = {k[1].split("/", 2)[2]: e["problem"][0] for k, e in cold.headers.items()
                if "problem" in e}
    check(problems.get("SUBJ-ID-1255/SUBJ-ID-1255_260314T090000.mat") == "mat_not_mat5"
          and problems.get("SUBJ-ID-1255/SUBJ-ID-1255_260310T090000-2.ts") == "video_not_mpeg_ts"
          and problems.get("SUBJ-ID-2000/SUBJ-ID-2000_260406_100000/a.rhd") == "rhd_bad_magic"
          and problems.get("SUBJ-ID-2000/SUBJ-ID-2000_260404_100000/a.rhd") == "rhd_partial_block",
          "deterministic problems are cached: %s" % problems)

    # (e) save and load round-trip; missing and garbage files load empty.
    path = os.path.join(tmp, "headers.json")
    hc = cache.HeaderCache(cold.headers)
    hc.save(path)
    loaded = cache.HeaderCache.load(path)
    check(dict(loaded) == dict(hc) and len(loaded) == len(cold.headers), "save/load round-trip")
    check([n for n in os.listdir(tmp) if n.startswith(".header-cache-")] == [], "no temp file left")
    check(len(cache.HeaderCache.load(os.path.join(tmp, "missing.json"))) == 0, "missing cache")
    for garbage in (b"not json", b'{"format": "other", "entries": []}', b"[1, 2]",
                    b'{"format": "%s", "entries": [[1, 2]]}' % cache.FORMAT.encode(), b"\xff\xfe"):
        write(os.path.join(tmp, "garbage.json"), garbage)
        check(len(cache.HeaderCache.load(os.path.join(tmp, "garbage.json"))) == 0,
              "a garbage cache file must load empty: %r" % garbage)
    some = list(cold.headers)[:3]
    check(set(hc.restricted_to(some + [(ROOT, "nope", 1, 1)])) == set(some), "restricted_to")

    # (a) + (b) a warm cache (as loaded from JSON) gives the same result and opens nothing.
    with CountingOpener() as warm_open:
        warm = interpret(listings, {ROOT: root}, KNOWN, header_cache=loaded)
    check(warm_open.opened == [], "a warm cache still opened %s" % warm_open.opened[:3])
    check(warm.headers == {}, "a warm pass has no fresh headers")
    check(without_headers(warm) == without_headers(cold), "warm and cold interpretations differ")
    for a, b in zip(warm.groups, cold.groups):
        check(a.key == b.key and ids.signature(a) == ids.signature(b), "key/signature %s" % a.key)
        if a.status == "ready":
            check(ids.client_digest(a) == ids.client_digest(b), "digest %s" % a.key)
    check(warm.held == cold.held, "held items differ with a warm cache")
    # A partial cache (restricted to some keys) reads only the others.
    half = hc.restricted_to(list(cold.headers)[::2])
    with CountingOpener() as half_open:
        part = interpret(listings, {ROOT: root}, KNOWN, header_cache=half)
    check(len(half_open.opened) == len(cold.headers) - len(half)
          and without_headers(part) == without_headers(cold), "a partial cache")

    # (c) a stale reader tag, another size or another mtime_ns is a miss.
    key = [k for k in cold.headers if k[1].endswith("SUBJ-ID-1255_260307T101500.mat")][0]
    stale = dict(hc)
    stale[key] = dict(stale[key], reader="mat5/0")
    for label, changed in (("stale tag", stale),
                           ("size", {**{k: v for k, v in hc.items() if k != key},
                                     (key[0], key[1], key[2] + 1, key[3]): hc[key]}),
                           ("mtime", {**{k: v for k, v in hc.items() if k != key},
                                      (key[0], key[1], key[2], key[3] + 1): hc[key]})):
        with CountingOpener() as o:
            res = interpret(listings, {ROOT: root}, KNOWN, header_cache=changed)
        check(o.opened == [key[1]] and list(res.headers) == [key], "%s must be a miss: %s"
              % (label, o.opened))
        check(without_headers(res) == without_headers(cold), "%s: result differs" % label)
    # A malformed entry with the current tag is read again, not trusted.
    bad = dict(hc)
    bad[key] = {"reader": mat5.READER, "variables": "nonsense"}
    with CountingOpener() as o:
        res = interpret(listings, {ROOT: root}, KNOWN, header_cache=bad)
    check(o.opened == [key[1]] and without_headers(res) == without_headers(cold), "malformed entry")

    # (d) transient outcomes never become entries.
    unreadable = [k[1] for k in cold.headers if k[1].endswith("SUBJ-ID-1255_260308T090000.mat")][0]
    with CountingOpener(fail_paths=[unreadable]):
        res = interpret(listings, {ROOT: root}, KNOWN)
    check(all(k[1] != unreadable for k in res.headers), "unreadable_file was cached")
    g = by_key(res)[bk("SUBJ-ID-1255/SUBJ-ID-1255_260308T090000")]
    check(g.held_files and g.held_files[0].reason_code == "unreadable_file", "unreadable held")
    grown = [f for f in listings[0].files if f.path.endswith("SUBJ-ID-1255_260306.mat")][0]
    with open(os.path.join(root, *grown.path.split("/")), "ab") as fh:
        fh.write(b"\0" * 8)
    res = interpret(listings, {ROOT: root}, KNOWN)
    check(all(k[1] != grown.path for k in res.headers), "changed_during_scan was cached")
    for entry in res.headers.values():
        check("problem" not in entry or entry["problem"][0] not in content.TRANSIENT,
              "a transient problem in headers")
    # A cached transient problem (never written by the tool) is not trusted either.
    poisoned = {cache.file_key(ROOT, grown): {"reader": mat5.READER,
                                              "problem": ["unreadable_file", "x"]}}
    with CountingOpener() as o:
        interpret(listings, {ROOT: root}, KNOWN, header_cache=poisoned)
    check(grown.path in o.opened, "a cached transient problem was trusted")


# --------------------------------------------------------------------------- review round 2
def mini(tmp, name):
    """An empty storage root with both listed directories."""
    root = os.path.join(tmp, name)
    os.makedirs(os.path.join(root, *E.split("/")))
    os.makedirs(os.path.join(root, *I.split("/")))
    return root


def put(root, rel, data=b"x"):
    write(os.path.join(root, *rel.split("/")), data)
    return os.path.join(root, *rel.split("/"))


def scan_root(root, overrides=(), specs=None, header_cache=None):
    listings = [walk.walk(root, spec) for spec in (specs or SPECS)]
    return interpret(listings, {ROOT: root}, KNOWN, overrides, header_cache=header_cache)


def recording_folder(root, subject_folder, name, n_files=1, blocks=1000):
    base = "%s/%s/%s" % (I, subject_folder, name)
    put(root, base + "/settings.xml", b"<xml/>")
    for k in range(n_files):
        put(root, base + "/%s_%02d.rhd" % (name, k), rhd_file(blocks))
    return base


def identity(g):
    return (ids.group_event_id(g), ids.group_session_id(g), g.label, g.source_value,
            g.session_path, ids.client_digest(g) if g.status == "ready" else None)


def check_d1_transient_members(tmp):
    """D1: a member held for a transient reason holds the whole session."""
    root = mini(tmp, "d1")
    S = E + "/SUBJ-ID-1255/"
    plain = put(root, S + "SUBJ-ID-1255_260709T094800.mat", fixture("epsych_n5_z.mat"))
    put(root, S + "SUBJ-ID-1255_260709T094800_psych.mat", fixture("epsych_n1_z.mat"))
    listings = [walk.walk(root, E_ALONE)]
    os.utime(plain, ns=(1, 1))                       # touched between listing and reading
    g = interpret(listings, {ROOT: root}, KNOWN).groups[0]
    check(g.status == "held" and g.hold.reason_code == "changed_during_scan",
          "a twin that changed during the scan must hold the session: %s %s" % (g.status, g.hold))
    with CountingOpener(fail_paths=[S + "SUBJ-ID-1255_260709T094800_psych.mat"]):
        g = interpret([walk.walk(root, E_ALONE)], {ROOT: root}, KNOWN).groups[0]
    check(g.status == "held" and g.hold.reason_code == "unreadable_file" and g.detail == {},
          "an unreadable twin (5 vs 1 trials) must hold the session, not register 5: %s %s"
          % (g.status, g.detail))
    g = interpret([walk.walk(root, E_ALONE)], {ROOT: root}, KNOWN).groups[0]
    check(g.hold.reason_code == "epsych_trials_disagree", "next pass sees the disagreement")


def check_d2_identity(tmp):
    """D2: a session's ids, label, path and digest do not depend on which twins exist."""
    S = E + "/SUBJ-ID-1255/"
    stem = "SUBJ-ID-1255_260709T094800"
    members = {"plain": S + stem + ".mat", "psych": S + stem + "_psych.mat",
               "delay": S + stem + "_delay.mat", "video": S + stem + ".ts"}
    want = None
    orders = [("plain",), ("psych",), ("delay", "psych"), ("psych", "plain"), ("plain", "video"),
              ("psych", "video"), ("plain", "psych", "delay", "video")]
    for k, order in enumerate(orders):
        root = mini(tmp, "d2_%d" % k)
        for i, m in enumerate(order):
            put(root, members[m], TS_GOOD if m == "video" else fixture("epsych_n5_z.mat"))
            res = scan_root(root, specs=[E_ALONE])
            mats = [g for g in res.groups]
            if not any(x != "video" for x in order[:i + 1]):
                continue
            g = mats[0]
            check(g.status == "ready", "%s: %s %s" % (order, g.status, g.hold))
            got = identity(g)
            if want is None:
                want = got
            check(got == want, "the session identity changed with %s: %s != %s"
                  % (order[:i + 1], got, want))
            has_plain = "plain" in order[:i + 1]
            check(any(n.code == "epsych_no_plain_file" for n in g.notes) == (not has_plain),
                  "epsych_no_plain_file note for %s" % (order[:i + 1],))
    check(want[2] == stem and want[3] == stem and want[4] == S + stem + ".mat",
          "label, source value and session path are the base stem: %s" % (want[2:5],))
    # Date-only forms: the whole stem; _A and _B stay two sessions.
    root = mini(tmp, "d2_dmy")
    put(root, S + "SUBJ-ID-1255_07-Mar-2026_A.mat", fixture("epsych_n1_z.mat"))
    put(root, S + "SUBJ-ID-1255_07-Mar-2026_B.mat", fixture("epsych_n1_z.mat"))
    labels = sorted(g.label for g in scan_root(root, specs=[E_ALONE]).groups)
    check(labels == ["SUBJ-ID-1255_07-Mar-2026_A", "SUBJ-ID-1255_07-Mar-2026_B"], "dmy labels")


def check_d3_subject_folders(tmp):
    """D3: unknown folders are held; only a folder override skips; unstorable components."""
    root = mini(tmp, "d3")
    put(root, E + "/SUBJ-ID-9999/SUBJ-ID-9999_260709T094800.mat", fixture("epsych_n1_z.mat"))
    put(root, E + "/SUBJ-ID-9999/stray.txt", b"x")
    put(root, E + "/TEST/TEST_260709T094800.mat", fixture("epsych_n1_z.mat"))
    put(root, E + "/TEST/notes.txt", b"x")
    put(root, E + "/SUBJ-ID-1255 /SUBJ-ID-1255_260709T094800.mat", fixture("epsych_n1_z.mat"))
    put(root, E + "/SUBJ-ID-1255/sub dir /x.mat", b"x")
    recording_folder(root, "SUBJ-ID-1255 ", "SUBJ-ID-1255_260709_095155")
    res = scan_root(root)
    G, H = by_key(res), held_codes(res)
    check(G[bk("SUBJ-ID-9999/SUBJ-ID-9999_260709T094800")].hold.reason_code == "unknown_subject",
          "a subject missing from lab.subject is held")
    check(H["%s/SUBJ-ID-9999/stray.txt" % E] == "unknown_subject", "loose file of an unknown folder")
    check(G[bk("TEST/TEST_260709T094800")].hold.reason_code == "unknown_subject", "TEST held")
    for path in ("%s/SUBJ-ID-1255 /SUBJ-ID-1255_260709T094800.mat" % E,
                 "%s/SUBJ-ID-1255/sub dir /x.mat" % E,
                 "%s/SUBJ-ID-1255 /SUBJ-ID-1255_260709_095155/settings.xml" % I):
        check(H.get(path) == "path_not_storable", "%s: %s" % (path, H.get(path)))
    check(not [g for g in res.groups if " " in g.key], "no group under an unstorable folder")
    ov = subjects.parse_overrides("root,relative_path,subject_id,reason\n"
                                  "nas-test,%s/TEST,skip,a test folder\n" % E)
    res = scan_root(root, ov)
    G = by_key(res)
    t = G[bk("TEST/TEST_260709T094800")]
    check(t.status == "skipped" and t.hold.reason_code == "override_skip", "folder skip: group")
    check({r.path: r.reason_code for r in res.reported}.get("%s/TEST/notes.txt" % E)
          == "override_skip", "folder skip: loose file reported")
    check(G[bk("SUBJ-ID-9999/SUBJ-ID-9999_260709T094800")].status == "held",
          "another unknown folder stays held")
    check(not res.unused_overrides, "the folder override is used")
    try:
        scan_root(root, subjects.parse_overrides("root,relative_path,subject_id,reason\n"
                                                 "nas-test,%s/TEST,SUBJ-ID-1255,x\n" % E))
        fail("a folder-level override naming a subject was accepted")
    except subjects.OverrideError:
        pass


def check_d4_odd_entries(tmp):
    """D4: a link or odd name inside a group's folder holds the group and is in its signature."""
    root = mini(tmp, "d4")
    base = recording_folder(root, "SUBJ-ID-1255", "SUBJ-ID-1255_260709_095155", n_files=3)
    key = rk("SUBJ-ID-1255/SUBJ-ID-1255_260709_095155")
    full = by_key(scan_root(root))[key]
    check(full.status == "ready" and full.duration == Fraction(384), "three files: %s" % full.duration)
    third = os.path.join(root, *base.split("/"), "SUBJ-ID-1255_260709_095155_02.rhd")
    away = os.path.join(tmp, "d4_elsewhere.rhd")
    os.rename(third, away)
    cases = []
    try:
        os.symlink(away, third)
        cases.append(("link", "symbolic_link", third))
    except (OSError, NotImplementedError):
        pass
    for label, code, path in cases:
        g = by_key(scan_root(root))[key]
        check(g.status == "held" and g.hold.reason_code == code and g.detail == {},
              "%s .rhd: %s %s" % (label, g.status, g.hold))
        check(any(h.path.endswith("_02.rhd") for h in g.held_files)
              and ids.signature(g) != ids.signature(full), "%s .rhd in the signature" % label)
        os.unlink(path)
    os.rename(away, literal(third + " "))                         # trailing space
    g = by_key(scan_root(root))[key]
    check(g.status == "held" and g.hold.reason_code == "path_not_storable",
          "an .rhd named with a trailing space: %s %s" % (g.status, g.hold))
    if os.name != "nt":                         # NTFS names are UTF-16: no Latin-1 bytes
        os.rename(third + " ", os.path.join(os.fsencode(os.path.dirname(third)).decode(
            "utf-8", "surrogateescape"), b"caf\xe9.rhd".decode("utf-8", "surrogateescape")))
        g = by_key(scan_root(root))[key]
        check(g.status == "held" and g.hold.reason_code == "path_not_storable", "a Latin-1 name")
    # ePsych: a twin that is a link holds the session.
    S = E + "/SUBJ-ID-1255/"
    put(root, S + "SUBJ-ID-1255_260709T094800.mat", fixture("epsych_n5_z.mat"))
    target = put(root, "elsewhere/x.mat", fixture("epsych_n5_z.mat"))
    try:
        os.symlink(target, os.path.join(root, *(S + "SUBJ-ID-1255_260709T094800_psych.mat").split("/")))
    except (OSError, NotImplementedError):
        return
    g = by_key(scan_root(root, specs=[E_ALONE]))[bk("SUBJ-ID-1255/SUBJ-ID-1255_260709T094800")]
    check(g.status == "held" and g.hold.reason_code == "symbolic_link", "ePsych twin link")


def check_r1_pair_specs(tmp):
    root = mini(tmp, "r1")
    for label, specs in (("ePsych alone", [SPECS[0]]), ("Intan alone", [SPECS[1]]),
                         ("no paired_by", [E_ALONE, SPECS[1]]),
                         ("wrong paired_by", [dataclasses.replace(SPECS[0], paired_by="x/y"),
                                              SPECS[1]])):
        try:
            interpret([walk.walk(root, s) for s in specs], {ROOT: root}, KNOWN)
            fail("%s was accepted" % label)
        except ValueError:
            pass
    scan_root(root)                                              # both: accepted


def check_r2_recordings_in_sight(tmp):
    root = mini(tmp, "r2")
    S = E + "/SUBJ-ID-1255/"
    put(root, S + "SUBJ-ID-1255_260709T094800.mat", fixture("epsych_n5_z.mat"))
    put(root, I + "/SUBJ-ID-1255/SUBJ-ID-1255_260709_095155/settings.xml", b"<xml/>")
    res = scan_root(root)
    e = by_key(res)[bk("SUBJ-ID-1255/SUBJ-ID-1255_260709T094800")]
    check(e.status == "held" and e.hold.reason_code == "paired_recording_held",
          "an ePsych session near a folder without .rhd: %s %s" % (e.status, e.hold))
    ov = subjects.parse_overrides("root,relative_path,subject_id,reason\nnas-test,%s/SUBJ-ID-1255/"
                                  "SUBJ-ID-1255_260709_095155,skip,aborted\n" % I)
    e = by_key(scan_root(root, ov))[bk("SUBJ-ID-1255/SUBJ-ID-1255_260709T094800")]
    check(e.status == "ready" and any(n.code == "pairing_skipped_recording" for n in e.notes),
          "near a skipped recording: %s %s" % (e.status, [n.code for n in e.notes]))
    # M3: a ':' in folder names does not break the notes (no ':' in a Windows name).
    if os.name == "nt":
        return
    root = mini(tmp, "r2b")
    recording_folder(root, "S:1", "S:1_260709_095155")
    put(root, E + "/S:1/S:1_260709T094800.mat", fixture("epsych_n1_z.mat"))
    put(root, E + "/S:1/S:1_260709T094810.mat", fixture("epsych_n1_z.mat"))
    listings = [walk.walk(root, spec) for spec in SPECS]
    res = interpret(listings, {ROOT: root}, KNOWN | {"S:1"})
    check(all(g.hold.reason_code == "pairing_ambiguous" for g in res.groups if g.kind == "behavior"),
          "a ':' in a name")


def check_m8_case_conflicts(tmp):
    if not case_sensitive(tmp):
        return                          # names differing only in case are one file here
    root = mini(tmp, "m8")
    recording_folder(root, "SUBJ-ID-1255", "SUBJ-ID-1255_260709_095155")
    recording_folder(root, "SUBJ-ID-1255", "SUBj-ID-1255_260709_095155")
    put(root, I + "/SUBJ-ID-1255/SUBJ-ID-1278_260710_095155/a.rhd", rhd_file(10))
    put(root, I + "/SUBJ-ID-1255/SUBJ-ID-1278_260710_095155/A.RHD", rhd_file(10))
    res = scan_root(root)
    for g in res.groups:
        check(g.status == "held" and "name_case_conflict" in
              [g.hold.reason_code] + [n.code for n in g.notes], "%s: %s" % (g.key, g.hold))


def check_m13_incomplete(tmp):
    root = mini(tmp, "m13")
    put(root, E + "/SUBJ-ID-1255/SUBJ-ID-1255_260709T094800.mat", fixture("epsych_n5_z.mat"))
    put(root, E + "/SUBJ-ID-1278/SUBJ-ID-1278_260709T094800.mat", fixture("epsych_n5_z.mat"))
    target = os.path.join(root, *E.split("/"), "SUBJ-ID-1278")
    real = os.scandir

    def failing(path="."):
        if os.path.abspath(str(path)) == os.path.abspath(target):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)
    os.scandir = failing
    try:
        res = scan_root(root, specs=[E_ALONE])
    finally:
        os.scandir = real
    check(not res.complete and all(g.status == "held" and g.hold.reason_code == "listing_incomplete"
                                   for g in res.groups) and res.groups, "incomplete listing")


def check_minor():
    from nas_import.layouts import _common
    check(_common.file_format("a/b/name.") is None and _common.file_format("a/x.TAR.GZ") == "gz"
          and _common.file_format("a/.hidden") is None, "M11 file_format")
    # What lab's path CHECKs take: printable ASCII without < > : " | ? *, every component.
    ok = "Data/SUBJ-ID-1255/x !#$%&'()+,-.;=@[]^_`{}~ Az09.mat"
    check(_common.unstorable_reason(ok) is None, "M13 every other printable ASCII character")
    # A period or a space is refused only at the END of a name (the CHECKs' [. ](/|$)).
    for fine in ("Data/.hidden/x.mat", "Data/a.b/c d.mat", "Data/REV-1.0/x..mat", "Data/a .b/x"):
        check(_common.unstorable_reason(fine) is None, "M13 %r is storable: %s"
              % (fine, _common.unstorable_reason(fine)))
    stored = re.compile(r"[. ](/|$)")
    for path in ("Data/REV-1./x.mat", "Data/REV-1 /x.mat", "Data/x.mat.", "Data/x.mat ",
                 "Data/.hidden/x.mat", "Data/a.b/c d.mat", "Data/REV-1.0/x..mat", "a. b/c", ok):
        check((_common.unstorable_reason(path) is not None) == bool(stored.search(path)),
              "M13 %r: the importer and the CHECKs' rule [. ](/|$) disagree" % path)
    for bad, said in (("Data/caf\u00e9/x.mat", "U+00E9"), ("Data/cafe\u0301.mat", "U+0301"),
                      ("Data/a\u00a0b.mat", "U+00A0"), ("D\u0130/x.mat", "U+0130"),
                      ("Data/a\U0001F42D.mat", "U+1F42D"), ("Data/a<b>.mat", "< >"),
                      ("Data/a:b.mat", ":"), ('Data/a"b.mat', '"'), ("Data/a|b.mat", "|"),
                      ("Data/a?.mat", "?"), ("Data/*.mat", "*"), ("Data/a\x7fb.mat", "control"),
                      ("Data/a\tb.mat", "control"), ("Data/x.mat ", "white space"),
                      ("Data/REV-1 /x.mat", "white space"), ("Data/ x.mat", "white space"),
                      ("Data/REV-1./x.mat", "ends in a period"),
                      ("Data/REV-1/x.mat.", "ends in a period"),
                      ("Data/REV-1../x.mat", "ends in a period"),
                      ("Data/REV-1. /x.mat", "white space"), ("Data/REV-1 ./x.mat", "period"),
                      ("REV-1./Data/x.mat", "'REV-1.' ends in a period"),
                      ("Data/a\\b.mat", "backslash"),
                      ("Data/caf\udce9.mat", "'caf\\xe9.mat' is not valid UTF-8")):
        why = _common.unstorable_reason(bad)
        check(why is not None and said in why, "M13 %r: %s" % (bad, why))
    check(ids.shown("caf\udce9") == "caf\\xe9" and ids.shown("caf\u00e9") == "caf\u00e9",
          "M13 shown")
    for name in (".ds_store", "THUMBS.DB", "desktop.ini", "Desktop.INI", "@EADIR", "~$x.docx"):
        check(walk.is_ignored_name(name), "M12 %s ignored" % name)
    for name, want in ((".a.rhd.caraslabdb-partial-0123abcd", True),
                       (".A.RHD.CarasLabDB-Partial-0123ABCD", True),
                       ("..x.caraslabdb-partial-00000000", True),
                       ("a.rhd.caraslabdb-partial-0123abcd", False),         # not hidden
                       (".a.rhd.caraslabdb-partial-0123abc", False),         # 7 digits
                       (".a.rhd.caraslabdb-partial-0123abcde", False),
                       (".a.rhd.caraslabdb-partial-0123abcg", False),
                       (".caraslabdb-partial-0123abcd", False),              # no name
                       (".a.rhd.caraslabdb-partial-0123abcd.rhd", False)):
        check(walk.is_partial_copy(name) == want, "a cut-off copy: %s" % name)
    check(not walk.is_ignored_name("data.mat"), "M12 ordinary name")
    for bad in ("SUBJ-ID-1255_07-Mar-0026.mat", "SUBJ-ID-1255_07-Mar-2100.mat",
                "SUBJ-ID-1255_07-Mar-1989.mat"):
        try:
            names.parse_epsych(bad)
            fail("M6 %s accepted" % bad)
        except names.BadNameTime:
            pass
    check(names.parse_epsych("SUBJ-ID-1255_07-Mar-1990.mat").date == "1990-03-07", "M6 1990")
    check(names.ascii_fold("ſUBJ") != names.ascii_fold("SUBJ") and
          names.ascii_fold("SUBj") == names.ascii_fold("subJ"), "M7 ASCII fold only")
    g = dataclasses.replace(
        Group(key="k", kind="behavior", layout="epsych", root=ROOT, directory=E, rig=None,
              time_zone="America/New_York", source_path="p", source_value="v",
              subject_folder="SUBJ-ID-1255", subject_in_name="ſUBJ-ID-1255", label="l",
              session_path="p.mat", start_local=None, date="2026-01-01", precision="day",
              duration=None, files=(), held_files=(), detail={}))
    check(subjects.resolve_group(g, KNOWN, None).hold.reason_code == "subject_mismatch",
          "M7 long s is not S")
    try:
        subjects.parse_overrides('root,relative_path,subject_id,reason\nnas-test,a/b,skip,"why\n')
        fail("M2 unterminated quote accepted")
    except subjects.OverrideError as exc:
        check("line 2" in str(exc), "M2 names the line: %s" % exc)
    try:
        subjects.parse_overrides('root,relative_path,subject_id,reason\nnas-test,a/b,skip,"l1\nl2"\n'
                                 'nas-test,c/d,skip\n')
        fail("a short row after a multi-line one accepted")
    except subjects.OverrideError as exc:
        check("line 4" in str(exc), "the line of a row after a multi-line one: %s" % exc)
    # R4, M4, M10, R5 on the .rhd reader.
    for v in ((0, 9), (4, 0), (-1, 0)):
        expect_problem(lambda: parse_rhd_bytes(rhd_file(1, version=v)), "rhd_unknown_version",
                       "version %s" % (v,))
    h = rhd_header()
    big = h[:48] + struct.pack("<I", 800_000_000) + h[52:]
    expect_problem(lambda: parse_rhd_bytes(big), "rhd_bad_header", "M4 a huge QString")
    hd = parse_rhd_bytes(rhd_file(2, group_enabled=0))
    check(hd.num_amplifier_channels == 4 and hd.num_data_blocks == 2,
          "M10 channel records of a disabled group are read and counted")
    for rate in rhd.RHX_RATES:
        got = parse_rhd_bytes(rhd_header(fs=float(rate))).sample_rate
        check(got == rate, "R5 rate %s read as %s" % (rate, got))
    for bad in (0.0, -25000.0, float("nan"), float("inf"), 25000.5, 24999.0, 128.0):
        expect_problem(lambda: parse_rhd_bytes(rhd_header(fs=bad)), "rhd_bad_header",
                       "R5 rate %r" % bad)
    check(parse_rhd_bytes(_groups_header(12)).num_amplifier_channels == 0, "12 groups read")
    expect_problem(lambda: parse_rhd_bytes(_groups_header(13)), "rhd_bad_header", "13 groups")


def _groups_header(n):
    h = rhd_header(n_amp=0, n_dig=0)
    cut = h.rfind(struct.pack("<h", 1) + qstring("Port A"))
    return h[:cut] + struct.pack("<h", n) + (qstring("G") + qstring("G") + struct.pack("<hhh", 1, 0, 0)) * n


def check_r7_hostile_cache(tmp):
    root = mini(tmp, "r7")
    recording_folder(root, "SUBJ-ID-1255", "SUBJ-ID-1255_260709_095155")
    put(root, E + "/SUBJ-ID-1255/SUBJ-ID-1255_260709T094800.mat", fixture("epsych_n5_z.mat"))
    put(root, E + "/SUBJ-ID-1255/SUBJ-ID-1255_260709T094800.ts", TS_GOOD)
    listings = [walk.walk(root, spec) for spec in SPECS]
    cold = interpret(listings, {ROOT: root}, KNOWN)
    good = dict(cold.headers)
    want = without_headers(cold)
    n = 0
    for key, e in good.items():
        variants = [{"reader": e["reader"]}, {"reader": e["reader"], "problem": 5},
                    {"reader": e["reader"], "problem": ["no_such_code", "x"]},
                    {"reader": e["reader"], "problem": ["unreadable_file", "x"]},
                    {"reader": e["reader"], "problem": ["mat_corrupt"]},
                    {"reader": e["reader"], "problem": ["rhd_bad_magic" if "variables" in e
                                                        else "mat_corrupt", "wrong reader"]},
                    dict(e, extra=1)]
        if "header" in e:
            for rate in ("1/0", "0/1", "-5/1", "abc", "", "nan", "inf", "1e400", 25000, None,
                         "25000/1/1", " 25000 ", "1000/1", "128/1"):
                variants.append({"reader": e["reader"], "header": dict(e["header"], sample_rate=rate)})
            for f in ("num_amplifier_channels", "num_data_blocks", "samples_per_block", "file_size"):
                for v in (None, "64", 64.0, True, [], -1, 10 ** 30):
                    variants.append({"reader": e["reader"], "header": dict(e["header"], **{f: v})})
            variants.append({"reader": e["reader"], "header": dict(
                e["header"], num_data_blocks=5, num_amplifier_channels=32)})
        if "variables" in e:
            for rows in (None, [5], [["Data", "struct"]], [["Data", "struct", "12", False]],
                         [["Data", "struct", [1.0, 2.0], False]], [["Data", "struct", [True, 5], False]],
                         [["Data", "struct", [10 ** 30, 5], False], ["Info", "struct", [1, 1], False]],
                         [[5, "struct", [1, 2], False]], [["Data", ["struct"], [1, 2], False]],
                         [{"a": 1}], [["Data", "struct", [1, 7], False], ["Info", "struct", [1, 1], False],
                                      ["Data", "struct", [1, 9], False]]):
                variants.append({"reader": e["reader"], "variables": rows})
        if "packets" in e:
            for v in (None, -1, "8", 8.0, True, [], 3, 10 ** 9):
                variants.append({"reader": e["reader"], "packets": v})
        for bad in variants:
            c = dict(good)
            c[key] = bad
            try:
                r = interpret(listings, {ROOT: root}, KNOWN, header_cache=c)
            except Exception as exc:  # noqa: BLE001
                fail("a hostile cache entry crashed the interpretation: %r -> %r" % (bad, exc))
            check(without_headers(r) == want, "a hostile cache entry changed the result: %r" % (bad,))
            n += 1
    check(n > 60, "hostile entries tried: %d" % n)
    path = os.path.join(tmp, "r7.json")
    for text in ("[" * 100000, '{"format":"%s","entries":[[' % cache.FORMAT, "null", "\x00\x01",
                 '{"format":"%s","entries":5}' % cache.FORMAT):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        check(len(cache.HeaderCache.load(path)) == 0, "a damaged cache file must load empty")


def check_r8_mat_integrity(tmp):
    with open(os.path.join(TESTDATA, "expected.json"), encoding="utf-8") as fh:
        expected = json.load(fh)["files"]
    for name, want in expected.items():
        if isinstance(want, str):
            continue
        path = os.path.join(TESTDATA, name)
        with open(path, "rb") as fh:
            mat5.verify_file(fh, os.path.getsize(path))           # every valid fixture verifies
    good_u = fixture("epsych_n3_u.mat")
    # (a) an uncompressed Data whose dimensions claim more elements than its bytes can hold
    dims_at = [i for i in range(140, 200) if good_u[i:i + 8] == struct.pack("<ii", 1, 3)][0]
    big = good_u[:dims_at] + struct.pack("<ii", 1, 100000) + good_u[dims_at + 8:]
    expect_problem(lambda: mat_bytes(big), "mat_corrupt", "R8a implausible numel")
    # the cheap pass cannot see 1x3 -> 1x4 in a struct; verify_file counts the fields
    four = good_u[:dims_at] + struct.pack("<ii", 1, 4) + good_u[dims_at + 8:]
    check(mat5.epsych_trials(mat_bytes(four)) == 4, "the cheap pass is fooled by 1x4")
    import io
    expect_problem(lambda: mat5.verify_file(io.BytesIO(four), len(four)), "mat_corrupt",
                   "R8b verify_file sees 1x4 fields of a 1x3 struct")
    # (b) compressed: zero-filled stream tail, bytes after the stream, bit flips
    good_z = fixture("epsych_n5_z.mat")
    n = struct.unpack_from("<I", good_z, 132)[0]
    for keep in (n // 2, n - 5, n - 1):
        b = bytearray(good_z)
        b[136 + keep:136 + n] = b"\x00" * (n - keep)
        expect_problem(lambda: mat5.verify_file(io.BytesIO(bytes(b)), len(b)), "mat_corrupt",
                       "zero-filled stream tail keep=%d" % keep)
    import zlib
    inflated = zlib.decompress(good_z[136:136 + n])
    flips = 0
    for pos in range(136, 136 + n):
        for bit in range(8):
            b = bytearray(good_z)
            b[pos] ^= 1 << bit
            try:
                mat5.verify_file(io.BytesIO(bytes(b)), len(b))
            except mat5.MatProblem:
                flips += 1
                continue
            # Not caught: only a flip that changes nothing (a padding bit of the last
            # deflate byte, which zlib ignores) may pass.
            check(zlib.decompress(bytes(b[136:136 + n])) == inflated,
                  "a bit flip at byte %d bit %d changed the data and passed verify_file" % (pos, bit))
    check(flips >= 0.95 * 8 * n, "bit flips caught: %d of %d" % (flips, 8 * n))


# --------------------------------------------------------------------------- review round 3
def check_n1_unencodable_names(tmp):
    """N1: a group with a member whose name is not UTF-8 still has a signature."""
    check(ids.sha256_text("caf\udce9") != ids.sha256_text("caf\udce8"), "surrogates hash apart")
    check(ids.sha256_text("café") == __import__("hashlib").sha256("café".encode()).hexdigest(),
          "valid text hashes as plain UTF-8")
    check(ids.event_id("recording", ROOT, "a/b") == str(uuid.uuid5(ids.NAMESPACE,
                                                                  "event:recording:%s:a/b" % ROOT)),
          "ids are uuid5 for valid text")
    ids.session_id(ROOT, "a/caf\udce9")                          # must not raise
    ids.canonical_json({"p": "caf\udce9"})
    if os.name == "nt":
        return
    sigs = []
    for k, raw in enumerate((b"caf\xe9.rhd", b"caf\xe8.rhd")):
        root = mini(tmp, "n1_%d" % k)
        base = recording_folder(root, "SUBJ-ID-1255", "SUBJ-ID-1255_260709_095155")
        folder = os.path.join(root, *base.split("/"))
        with open(os.path.join(os.fsencode(folder), raw), "wb") as fh:
            fh.write(b"x")
        g = by_key(scan_root(root))[rk("SUBJ-ID-1255/SUBJ-ID-1255_260709_095155")]
        check(g.status == "held" and g.hold.reason_code == "path_not_storable", "N1 held")
        sig = ids.signature(g)
        check(sig == ids.signature(by_key(scan_root(root))[g.key]), "N1 signature is deterministic")
        sigs.append(sig)
    check(sigs[0] != sigs[1], "N1 distinct names give distinct signatures")
    hc = cache.HeaderCache({(ROOT, "a/caf\udce9.rhd", 1, 2): {"reader": "x"}})
    path = os.path.join(tmp, "n1.json")
    hc.save(path)
    check(dict(cache.HeaderCache.load(path)) == dict(hc), "a surrogate key round-trips the cache file")


def _mat_inner(data):
    """The inflated miMATRIX of the first compressed variable of DATA, and its element bounds."""
    import zlib
    n = struct.unpack_from("<I", data, 132)[0]
    return zlib.decompress(data[136:136 + n]), 128, 136 + n


def _recompressed(data, inner):
    import zlib
    _, start, end = _mat_inner(data)
    c = zlib.compress(inner)
    return data[:start] + struct.pack("<II", 15, len(c)) + c + data[end:]


def check_n2_nested_damage():
    """N2: damage inside struct fields is found, uncompressed and (inflated) compressed."""
    import io
    good_u = fixture("epsych_n3_u.mat")
    good_z = fixture("epsych_n5_z.mat")
    flags = struct.pack("<II", 6, 8)
    damaged = []
    # a field name with a byte that is not ASCII
    at = good_u.index(b"TrialID")
    damaged.append(("field name, uncompressed", good_u[:at + 2] + b"\xf2" + good_u[at + 3:]))
    # the first nested matrix (a field value) turned from double into char
    first = good_u.index(flags, good_u.index(b"TrialID"))
    damaged.append(("nested class, uncompressed",
                    good_u[:first + 8] + b"\x04" + good_u[first + 9:]))
    # a nested dimension changed
    dims = good_u.index(struct.pack("<IIii", 5, 8, 1, 1), first)
    damaged.append(("nested dims, uncompressed",
                    good_u[:dims + 8] + struct.pack("<i", 3) + good_u[dims + 12:]))
    inner, _s, _e = _mat_inner(good_z)
    i_first = inner.index(flags, inner.index(b"TrialID"))
    damaged.append(("nested class, compressed",
                    _recompressed(good_z, inner[:i_first + 8] + b"\x04" + inner[i_first + 9:])))
    i_dims = inner.index(struct.pack("<IIii", 5, 8, 1, 1), i_first)
    damaged.append(("nested dims, compressed", _recompressed(
        good_z, inner[:i_dims + 8] + struct.pack("<i", 7) + inner[i_dims + 12:])))
    at = inner.index(b"TrialID")
    damaged.append(("field name, compressed",
                    _recompressed(good_z, inner[:at] + b"1rialID" + inner[at + 7:])))
    check(_recompressed(good_z, inner) != good_z or True, "recompression helper")
    mat5.verify_file(io.BytesIO(_recompressed(good_z, inner)), len(_recompressed(good_z, inner)))
    for label, data in damaged:
        mat_bytes(data)                                   # the header pass does not see it
        expect_problem(lambda: mat5.verify_file(io.BytesIO(data), len(data)), "mat_corrupt",
                       "N2 " + label)


def check_n3_verify_cost(tmp):
    """N3: verify_file seeks past data: constant memory, time by elements, not bytes."""
    import time
    import tracemalloc

    def tag(t, payload):
        return struct.pack("<II", t, len(payload)) + payload + b"\0" * ((-len(payload)) % 8)
    head = b"MATLAB 5.0 MAT-file, Platform: test".ljust(116) + bytes(8) + struct.pack("<H", 0x0100) + b"IM"
    info = tag(6, struct.pack("<II", 2, 0)) + tag(5, struct.pack("<ii", 1, 1)) + tag(1, b"Info") \
        + tag(5, struct.pack("<i", 8)) + tag(1, b"")
    info = struct.pack("<II", 14, len(info)) + info
    path = os.path.join(tmp, "n3.mat")
    n = 8 << 20                                           # 8 Mi doubles: a 64 MiB body
    body = tag(6, struct.pack("<II", 6, 0)) + tag(5, struct.pack("<ii", 1, n)) + tag(1, b"Data")
    with open(path, "wb") as fh:
        fh.write(head + struct.pack("<II", 14, len(body) + 8 + 8 * n) + body
                 + struct.pack("<II", 9, 8 * n))
        fh.seek(8 * n, 1)
        fh.write(info)
    tracemalloc.start()
    t0 = time.perf_counter()
    with open(path, "rb") as fh:
        mat5.verify_file(fh, os.path.getsize(path))
    dt, peak = time.perf_counter() - t0, tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    check(dt < 5 and peak < 4 << 20, "N3 64 MiB body: %.2f s, peak %d B" % (dt, peak))
    # a struct array of 100000 elements, one field each, every value an empty matrix
    m = 100000
    body = tag(6, struct.pack("<II", 2, 0)) + tag(5, struct.pack("<ii", 1, m)) + tag(1, b"Data") \
        + tag(5, struct.pack("<i", 8)) + tag(1, b"a".ljust(8, b"\0")) + struct.pack("<II", 14, 0) * m
    data = head + struct.pack("<II", 14, len(body)) + body + info
    with open(path, "wb") as fh:
        fh.write(data)
    tracemalloc.start()
    with open(path, "rb") as fh:
        mat5.verify_file(fh, len(data))
        check(mat5.epsych_trials(mat5.read_variables(fh, len(data))) == m, "N3 struct read")
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    check(peak < 4 << 20, "N3 struct of 100000 elements: peak %d B" % peak)
    bad = data[:-len(info) - 8] + struct.pack("<II", 1, 0) + info  # last element is no matrix
    expect_problem(lambda: mat5.verify_file(__import__("io").BytesIO(bad), len(bad)), "mat_corrupt",
                   "N3 a struct element that is not a matrix")


def check_n4_unresolved_pools(tmp):
    """N4: an unresolved recording blocks the ePsych sessions of its folder AND its name."""
    root = mini(tmp, "n4")
    recording_folder(root, "SUBJ-ID-1225", "SUBJ-ID-1255_260709_095155")
    for subj in ("SUBJ-ID-1255", "SUBJ-ID-1225"):
        put(root, "%s/%s/%s_260709T094800.mat" % (E, subj, subj), fixture("epsych_n5_z.mat"))
    G = by_key(scan_root(root))
    for subj in ("SUBJ-ID-1255", "SUBJ-ID-1225"):
        e = G[bk("%s/%s_260709T094800" % (subj, subj))]
        check(e.status == "held" and e.hold.reason_code == "paired_recording_held",
              "N4 the %s session near a mislabelled recording: %s %s" % (subj, e.status, e.hold))
    ov = subjects.parse_overrides("root,relative_path,subject_id,reason\nnas-test,%s/SUBJ-ID-1225/"
                                  "SUBJ-ID-1255_260709_095155,SUBJ-ID-1225,folder is right\n" % I)
    G = by_key(scan_root(root, ov))
    check(G[bk("SUBJ-ID-1225/SUBJ-ID-1225_260709T094800")].status == "ready"
          and G[bk("SUBJ-ID-1255/SUBJ-ID-1255_260709T094800")].status == "ready"
          and G[bk("SUBJ-ID-1255/SUBJ-ID-1255_260709T094800")].pairing.status == "unpaired",
          "N4 once the override names the subject, the other subject's session is free")
    root = mini(tmp, "n4b")
    recording_folder(root, "SUBJ-ID-9", "SUBJ-ID-1255_260709_095155")
    put(root, "%s/SUBJ-ID-1255/SUBJ-ID-1255_260709T094800.mat" % E, fixture("epsych_n5_z.mat"))
    e = by_key(scan_root(root))[bk("SUBJ-ID-1255/SUBJ-ID-1255_260709T094800")]
    check(e.status == "held" and e.hold.reason_code == "paired_recording_held",
          "N4 a recording under an unknown folder blocks the subject in its name")


def check_roots_on_two_windows_drives(tmp):
    """--root: roots on two Windows drives or UNC shares are not nested; one in another is.

    On Windows, ``os.path.commonpath`` raises ValueError for paths on two
    drives or shares. ``import_nas_files.parse_roots`` is called here with
    ``ntpath``'s ``commonpath`` and ``normcase``, and a ``realpath`` that gives
    the Windows path each (real, non-empty) folder stands for.
    """
    import ntpath
    import import_nas_files as tool
    windows = {"c": "C:\\Lab\\NAS", "d": "D:\\Lab", "unc": "\\\\nas1\\data",
               "unc2": "\\\\nas2\\data", "inner": "c:\\LAB\\nas\\Rig3"}
    folder = {k: os.path.join(tmp, "windows_root_" + k) for k in windows}
    for path in folder.values():
        write(os.path.join(path, "x.txt"), b"x")            # a root is refused when empty
    real = {folder[k]: v for k, v in windows.items()}
    saved = os.path.realpath, os.path.normcase, os.path.commonpath
    os.path.realpath, os.path.normcase, os.path.commonpath = (
        real.__getitem__, ntpath.normcase, ntpath.commonpath)
    try:
        got = tool.parse_roots(["%s=%s" % (k, folder[k]) for k in ("c", "d", "unc", "unc2")])
        check(sorted(got) == ["c", "d", "unc", "unc2"], "roots on two drives: %s" % got)
        try:
            tool.parse_roots(["c=" + folder["c"], "inner=" + folder["inner"]])
        except tool.Usage as exc:
            check("contain each other" in str(exc), "nested roots on one drive: %s" % exc)
        else:
            fail("a root inside another on one drive (other letter case) was accepted")
    finally:
        os.path.realpath, os.path.normcase, os.path.commonpath = saved


def check_g_group_amp_count():
    """G: a v3 group's amplifier-count field must equal its type-0 records."""
    h = rhd_header(n_amp=4, n_adc=1)
    cut = h.rfind(qstring("A")) + len(qstring("A"))
    for main, ok in ((3, False), (2, True), (1, True)):
        hb = rhd_header(n_amp=4, n_adc=1, version=(main, 0))
        c = hb.rfind(qstring("A")) + len(qstring("A"))
        bad = hb[:c + 4] + struct.pack("<h", 3) + hb[c + 6:]
        spb = 60 if main == 1 else 128
        data = bad + b"\0" * block_bytes(spb, 4, n_adc=1, n_temp=0)
        if ok:
            check(parse_rhd_bytes(data).num_amplifier_channels == 4, "G not checked for v%d" % main)
        else:
            expect_problem(lambda: parse_rhd_bytes(data), "rhd_bad_header", "G v3 count mismatch")
    # Every single-byte change of a v3 header with 4 amplifier and 1 ADC channels, the data
    # blocks not zeros (as recorded data is not): none may be accepted with another
    # amplifier-channel count or block count -- the changed type of a channel included.
    # Not detectable from one header, and not asserted: a rate changed into another
    # RHX rate (the sibling check of a recording catches it when it has two files) and a
    # swap between board types of equal block size (an ADC and the only digital input).
    nb = 3 * block_bytes(128, 4, n_adc=1)
    full = h + (bytes(range(1, 256)) * (nb // 255 + 1))[:nb]
    want = parse_rhd_bytes(full)
    facts = lambda x: (x.num_amplifier_channels, x.num_data_blocks)  # noqa: E731
    wrong = []
    for pos in range(len(h)):
        for v in {full[pos] ^ (1 << b) for b in range(8)} | {0, 0xFF, 3, 1}:
            if v == full[pos]:
                continue
            b = bytearray(full)
            b[pos] = v
            try:
                got = parse_rhd_bytes(bytes(b))
            except rhd.RhdProblem:
                continue
            if facts(got) != facts(want):
                wrong.append((pos, v, facts(got)))
    check(not wrong, "G single-byte header changes accepted with other facts: %s" % wrong[:5])
    del cut


def check_e_hooks(tmp):
    """E1 stats, E2 session id, E3 codes."""
    root = mini(tmp, "e")
    recording_folder(root, "SUBJ-ID-1255", "SUBJ-ID-1255_260709_095155", n_files=2)
    put(root, E + "/SUBJ-ID-1255/SUBJ-ID-1255_260709T094800.mat", fixture("epsych_n5_z.mat"))
    listings = [walk.walk(root, spec) for spec in SPECS]
    stats = {}
    with CountingOpener() as o:
        cold = interpret(listings, {ROOT: root}, KNOWN, stats=stats)
    check(stats.get("files_opened") == len(o.opened) == 3 and stats.get("bytes_read", 0) > 0,
          "E1 stats %s" % stats)

    class Stats:
        pass
    st = Stats()
    interpret(listings, {ROOT: root}, KNOWN, header_cache=cold.headers, stats=st)
    check(getattr(st, "files_opened", 0) == 0 and getattr(st, "bytes_read", 0) == 0,
          "E1 a warm cache reads nothing")
    beh = [g for g in cold.groups if g.kind == "behavior"][0]
    other = "00000000-0000-5000-8000-000000000001"
    src = ids.digest_source(beh, session_id=other)
    check(src["session_id"] == other and ids.digest_source(beh)["session_id"] == ids.group_session_id(beh),
          "E2 digest_source session id")
    check(ids.client_digest(beh, session_id=other) != ids.client_digest(beh)
          and ids.event_attributes(beh, "v", session_id=other)["client_digest"]
          == ids.client_digest(beh, session_id=other), "E2 digest and attributes")
    for code in ("would_correct", "content_changed", "late_recording", "path_case_conflict",
                 "registered_but_withdrawn", "copy_ambiguous", "copy_event_mismatch",
                 "duplicate_content", "session_conflict", "local_time_nonexistent",
                 "local_time_ambiguous", "unknown_subject", "name_case_conflict",
                 "copy_session_mismatch"):
        check(code in REASON_CODES, "E3 %s" % code)


# --------------------------------------------------------------------------- Intan split formats
I_ALONE = dataclasses.replace(SPECS[1], pair_with=None)


def check_intan_split(tmp):
    """One file per signal type and one file per channel (info.rhd + .dat files)."""
    from nas_import import engine
    root = os.path.join(tmp, "split")
    base = I + "/SUBJ-ID-1255/SUBJ-ID-1255_2605%02d_100000"
    n = 2000                                     # samples at 1000 Hz: 2 s

    def folder(day, files):
        for name, data in files.items():
            put(root, (base % day) + "/" + name, data)

    info4 = rhd_header(fs=1000.0, n_amp=4, disabled=1, n_aux=3, n_supply=1)
    time_ok = struct.pack("<%di" % n, *range(n))
    folder(1, {"info.rhd": info4, "time.dat": time_ok, "amplifier.dat": b"\1" * (2 * 4 * n),
               "auxiliary.dat": b"\2" * (2 * 3 * n), "supply.dat": b"\3" * 7,
               "digitalin.dat": b"\4" * (2 * n), "settings.xml": b"<xml/>"})
    per_channel = {"info.rhd": info4, "time.dat": time_ok,
                   "board-DIGITAL-IN-00.dat": b"\4" * (2 * n)}
    per_channel.update({"amp-A-%03d.dat" % k: bytes([k + 1]) * (2 * n) for k in range(4)})
    folder(2, per_channel)
    folder(3, {"info.rhd": info4, "time.dat": time_ok, "amplifier.dat": b"\1" * (2 * 4 * n - 2)})
    folder(4, {"info.rhd": info4, "time.dat": time_ok[:-1], "amplifier.dat": b"\1" * 8})
    folder(5, {k: v for k, v in per_channel.items() if k != "amp-A-003.dat"})
    folder(6, dict(per_channel, **{"amp-A-099.dat": b"\5" * (2 * n)}))
    folder(7, dict(per_channel, **{"amplifier.dat": b"\1" * (2 * 4 * n)}))
    folder(8, {"info.rhd": info4, "a.rhd": rhd_file(3, fs=1000.0), "time.dat": time_ok,
               "amplifier.dat": b"\1" * (2 * 4 * n)})
    folder(9, {"info.rhd": rhd_file(2, fs=1000.0, n_amp=4), "time.dat": time_ok,
               "amplifier.dat": b"\1" * (2 * 4 * n)})
    folder(10, {"info.rhd": info4, "time.dat": time_ok, "auxiliary.dat": b"\2" * 8})
    folder(11, {"info.rhd": rhd_header(fs=30000.0, n_amp=4), "time.dat": b"\0" * (4 * 1000),
                "amplifier.dat": b"\1" * (2 * 4 * 1000)})
    folder(12, {"info.rhd": rhd_header(fs=1000.0, n_amp=0), "time.dat": time_ok})
    folder(13, dict(per_channel, **{"amp-A-002.dat": b"\3" * (2 * n + 2)}))
    folder(14, {"info.rhd": info4, "amplifier.dat": b"\1" * 8})
    folder(15, {"INFO.RHD": info4, "Time.dat": time_ok, "AMPLIFIER.DAT": b"\1" * (2 * 4 * n)})
    folder(16, dict(per_channel, **{"sub/info.rhd": info4}))
    listing = walk.walk(root, I_ALONE)
    res = interpret([listing], {ROOT: root}, KNOWN)
    G = by_key(res)

    def g(day):
        return G["recording:%s:%s" % (ROOT, base % day)]

    x = g(11)                                    # 1000 samples at 30 kHz: 1/30 s
    check(x.status == "ready" and x.detail == {
        "acquisition_system_code": "intan_rhx", "modality": "ephys", "sample_rate_hz": "30000",
        "n_channels": 4} and x.duration == Fraction(1, 30), "split 11: %s %s" % (x.hold, x.detail))
    check([n.sentence for n in x.notes if n.code == "duration_inexact"]
          == ["the duration, 1000 samples at 30000 Hz, has no exact decimal and is left empty"],
          "the exact numbers of a duration left empty: %s" % (x.notes,))
    for day in (1, 2, 15):
        x = g(day)
        check(x.status == "ready", "split %d: %s %s" % (day, x.status, x.hold))
        check(x.detail == {"acquisition_system_code": "intan_rhx", "modality": "ephys",
                           "sample_rate_hz": "1000", "n_channels": 4, "duration_s": "2"},
              "split %d detail %s" % (day, x.detail))
        check(x.duration == 2 and not x.held_files, "split %d duration" % day)
        check(all(f.role == "raw" and f.attributes["kind"] == "raw"
                  and f.attributes["reader"] == "intan" for f in x.files), "split %d roles" % day)
    check(len(g(1).files) == 7 and len(g(2).files) == 7, "every file of a split recording")
    for day, code in ((3, "intan_dat_size_mismatch"), (4, "intan_dat_partial_sample"),
                      (5, "intan_dat_channel_mismatch"), (6, "intan_dat_channel_mismatch"),
                      (7, "intan_mixed_format"), (8, "intan_mixed_format"),
                      (9, "intan_info_has_data"), (10, "intan_split_no_amplifier_data"),
                      (12, "rhd_no_amplifier_channels"),
                      (13, "intan_dat_size_mismatch"), (14, "intan_split_no_time"),
                      (16, "rhd_in_subfolder")):
        x = g(day)
        check(x.status == "held" and x.hold.reason_code == code,
              "split %d: expected %s, got %s %s" % (day, code, x.status, x.hold))
    check("A-003" in g(5).hold.sentence and "amp-A-099.dat" in g(6).hold.sentence,
          "the channel mismatch names the files: %s / %s" % (g(5).hold.sentence,
                                                             g(6).hold.sentence))

    # info.rhd keeps the names of the enabled amplifier channels only, in header order.
    import io
    h, names_ = rhd.read_info(io.BytesIO(info4), len(info4))
    check(names_ == ("A-000", "A-001", "A-002", "A-003") and h.num_data_blocks == 0,
          "read_info names %s" % (names_,))
    check(rhd.read_header(io.BytesIO(info4), len(info4)) == h, "read_info's header is read_header's")
    entry = rhd.to_info_entry((h, names_))
    check(rhd.from_info_entry(json.loads(json.dumps(entry)), len(info4)) == (h, names_),
          "info entry round-trip")
    for bad in (dict(entry, amplifier_names=None), dict(entry, amplifier_names=["A-000"]),
                dict(entry, amplifier_names=[1, 2, 3, 4]), dict(entry, extra=1)):
        try:
            rhd.from_info_entry(bad, len(info4))
        except ValueError:
            continue
        fail("a bad info entry was accepted: %r" % (bad,))

    # Which files carry the recording's data (a copy of these is the recording).
    for layout, path, fmt, want in (
            ("intan", "x/info.rhd", "rhd", False), ("intan", "x/INFO.rhd", "rhd", False),
            ("intan", "x/a.rhd", "rhd", True), ("intan", "x/time.dat", "dat", False),
            ("intan", "x/amplifier.dat", "dat", True), ("intan", "x/amp-A-000.dat", "dat", True),
            ("intan", "x/auxiliary.dat", "dat", False), ("intan", "x/settings.xml", "xml", False),
            ("openephys", "x/continuous.dat", "dat", True),
            ("openephys", "x/structure.oebin", "oebin", False),
            ("openephys", "x/sample_numbers.npy", "npy", False),
            ("openephys", "x/100_CH1.continuous", "continuous", True),
            ("openephys", "x/experiment1.nwb", "nwb", True),
            ("epsych", "x/a.mat", "mat", True), ("epsych", "x/a.ts", "ts", False)):
        check(engine.is_data_file(layout, path, fmt) == want,
              "is_data_file(%s, %s) is not %s" % (layout, path, want))

    # A warm cache gives the same result and opens nothing.
    with CountingOpener():
        cold = interpret([listing], {ROOT: root}, KNOWN)
    with CountingOpener() as o:
        warm = interpret([listing], {ROOT: root}, KNOWN,
                         header_cache=cache.HeaderCache(json.loads(json.dumps(
                             [[list(k), v] for k, v in cold.headers.items()]))
                             and {tuple(k): v for k, v in cold.headers.items()}))
    check(o.opened == [] and without_headers(warm) == without_headers(cold),
          "split: a warm cache differs or opened %s" % o.opened[:3])
    check(any(e["reader"] == rhd.INFO_READER for e in cold.headers.values()), "rhdinfo cached")


# --------------------------------------------------------------------------- Open Ephys
O = "openephys_files/Data"  # noqa: E741
O_SPEC = DirectorySpec(ROOT, O, "openephys", rig="RIG3", time_zone="America/New_York",
                       min_age_min=1440)
RHYTHM = "Acquisition_Board-100.Rhythm Data"
NIDAQ = "NI-DAQmx-101.PXIe-6341"


def oebin_text(streams, gui="0.6.7"):
    """structure.oebin with (folder, rate as written, channels[, num_channels]) streams."""
    parts = []
    for s in streams:
        folder, rate, n = s[:3]
        given = s[3] if len(s) > 3 else n
        chans = ", ".join('{"channel_name": "CH%d", "bit_volts": 0.195, "units": "uV"}' % (k + 1)
                          for k in range(n))
        parts.append('{"folder_name": %s, "sample_rate": %s, "source_processor_id": 100, '
                     '"num_channels": %s, "channels": [%s]}'
                     % (json.dumps(folder + "/"), rate, json.dumps(given), chans))
    return ('{"GUI version": "%s", "continuous": [%s], "events": [], "spikes": []}'
            % (gui, ", ".join(parts))).encode("utf-8")


def cont_header(rate="30000", version="0.4", fmt="Open Ephys Data Format", block="1024"):
    text = ("header.format = '%s';\nheader.version = %s;\nheader.header_bytes = 1024;\n"
            "header.description = 'each record contains one 64-bit timestamp, one 16-bit sample "
            "count (N), 1 uint16 recordingNumber, N 16-bit samples, and one 10-byte record marker "
            "(0 1 2 3 4 5 6 7 8 255)';\nheader.date_created = '1-Mar-2026 120000';\n"
            "header.channel = 'CH1';\nheader.channelType = 'Continuous';\n"
            "header.sampleRate = %s;\nheader.blockLength = %s;\nheader.bufferSize = 1024;\n"
            "header.bitVolts = 0.195;\n" % (fmt, version, rate, block))
    return text.encode("ascii").ljust(1024, b" ")


def cont_file(records, rate="30000", salt=b"", n_last=1024, **kw):
    def rec(n):
        return (struct.pack("<qHH", 0, n, 0) + salt.ljust(2048, b"\0")[:2048]
                + bytes(range(9)) + b"\xff")
    if records == 0:
        return cont_header(rate=rate, **kw)
    return cont_header(rate=rate, **kw) + rec(1024) * (records - 1) + rec(n_last)


def check_openephys_readers():
    import io
    from nas_import import openephys as oe

    def oebin(data):
        return oe.read_oebin(io.BytesIO(data), len(data))

    def cont(data):
        return oe.read_continuous(io.BytesIO(data), len(data))

    s = oebin(oebin_text([(RHYTHM, "30000.0", 4), (NIDAQ, "40000", 8)]))
    check(s == (oe.OebinStream(RHYTHM, Fraction(30000), 4), oe.OebinStream(NIDAQ, Fraction(40000), 8)),
          "oebin streams %s" % (s,))
    check(oebin(b"\xef\xbb\xbf" + oebin_text([("a", "2500.5", 1)]))[0].sample_rate
          == Fraction(5001, 2), "a BOM and a decimal rate, read exactly")
    check(oebin(oebin_text([("a", "3333.3333333333335", 1)]))[0].sample_rate
          == Fraction("3333.3333333333335"), "a rate as written, never a float")
    check(oebin(b'{"GUI version": "0.6.7"}') == (), "an oebin without continuous streams")
    for data, what in ((b"{", "not JSON"), (b"[]", "not an object"), (b"\xff\xfe", "not UTF-8"),
                       (b'{"continuous": 5}', "continuous not a list"),
                       (b'{"continuous": [5]}', "an entry not an object"),
                       (oebin_text([("a", "NaN", 1)]), "NaN"),
                       (oebin_text([("a", "Infinity", 1)]), "Infinity"),
                       (oebin_text([("a", "0", 1)]), "zero rate"),
                       (oebin_text([("a", "-30000", 1)]), "negative rate"),
                       (oebin_text([("a", '"30000"', 1)]), "rate as text"),
                       (oebin_text([("a", "true", 1)]), "rate as a boolean"),
                       (oebin_text([("a", "30000", 0)]), "no channel"),
                       (oebin_text([("a", "30000", 2, 3)]), "num_channels disagrees"),
                       (oebin_text([("a", "30000", 2, True)]), "num_channels a boolean"),
                       (oebin_text([("a", "30000", 1), ("a", "30000", 1)]), "two streams, one folder"),
                       (oebin_text([("..", "30000", 1)]), "a '..' folder"),
                       (oebin_text([("a//b", "30000", 1)]), "an empty component"),
                       (oebin_text([("a\\b", "30000", 1)]), "a backslash"),
                       (oebin_text([("", "30000", 1)]), "an empty folder"),
                       (b'{"continuous": [{"sample_rate": 1, "channels": [{}]}]}', "no folder_name"),
                       (b"[" * 100000, "deeply nested")):
        expect_problem(lambda: oebin(data), "openephys_oebin_bad", "oebin " + what)
    entry = oe.oebin_to_entry(s)
    check(oe.oebin_from_entry(json.loads(json.dumps(entry)), 10) == s, "oebin entry round-trip")

    h = cont(cont_file(3, rate="25000"))
    check(h == oe.ContinuousHeader(Fraction(25000), 3) and h.num_samples == 3072,
          "continuous header %s" % (h,))
    check(cont(cont_file(0)).records == 0, "a .continuous with a header only")
    check(cont(cont_file(1, rate="30000.0", version="0.2")).sample_rate == 30000, "version 0.2")
    for data, code, what in (
            (cont_file(2)[:-1], "openephys_partial_record", "a record cut short"),
            (cont_file(2) + b"\0", "openephys_partial_record", "a byte more"),
            (cont_file(1)[:1000], "openephys_continuous_bad", "shorter than the header"),
            (cont_file(1, fmt="Other Format"), "openephys_continuous_bad", "another format"),
            (cont_file(1, version="0.1"), "openephys_continuous_bad", "version 0.1"),
            (cont_file(1, version="x"), "openephys_continuous_bad", "a version that is no number"),
            (cont_file(1, rate="0"), "openephys_continuous_bad", "a zero rate"),
            (cont_file(1, rate="NaN"), "openephys_continuous_bad", "a NaN rate"),
            (cont_file(1, block="512"), "openephys_continuous_bad", "another block length"),
            (cont_file(3, n_last=1000), "openephys_continuous_bad", "a short last record"),
            (b"\xff" * 1024, "openephys_continuous_bad", "a header that is not ASCII"),
            (cont_header().replace(b"header.sampleRate = 30000;", b"header.channelX = 30000;  "),
             "openephys_continuous_bad", "no sampleRate")):
        expect_problem(lambda: cont(data), code, "continuous " + what)
    entry = oe.continuous_to_entry(h)
    size = len(cont_file(3, rate="25000"))
    check(oe.continuous_from_entry(json.loads(json.dumps(entry)), size) == h, "continuous entry")
    for bad in (dict(entry, records=4), dict(entry, records=-1), dict(entry, records=True),
                dict(entry, sample_rate="0/1"), dict(entry, sample_rate="50000/2"),
                dict(entry, sample_rate=25000), dict(entry, extra=1)):
        try:
            oe.continuous_from_entry(bad, size)
        except ValueError:
            continue
        fail("a bad continuous entry was accepted: %r" % (bad,))
    check(oe.check_nwb(io.BytesIO(oe.HDF5_SIGNATURE + b"\0" * 8), 16), "an HDF5 signature")
    for data in (b"", b"\x89HDF", b"PK\x03\x04" + b"\0" * 12):
        expect_problem(lambda: oe.check_nwb(io.BytesIO(data), len(data)),
                       "openephys_nwb_not_hdf5", "nwb %r" % data[:4])

    for name, want in (("100_CH1.continuous", ("100", "CH1", 1)),
                       ("100_CH12_2.continuous", ("100", "CH12", 2)),
                       ("100_AUX3.continuous", ("100", "AUX3", 1)),
                       ("100_RhythmData-A_CH0.continuous", ("100_RhythmData-A", "CH0", 1)),
                       ("100_RhythmData-A_CH0_3.continuous", ("100_RhythmData-A", "CH0", 3)),
                       ("CH1.continuous", None), ("x_CH1.continuous", None),
                       ("100_1.continuous", None), ("100__CH1.continuous", None),
                       ("100_CH1_0.continuous", None)):
        from nas_import.layouts import openephys as oel
        check(oel.parse_continuous_name(name) == want, "continuous name %s: %s"
              % (name, oel.parse_continuous_name(name)))
    for name, want in (("2026-03-01_12-00-00", (None, None, "2026-03-01 12:00:00")),
                       ("S-1_2026-03-01_12-00-00", ("S-1", None, "2026-03-01 12:00:00")),
                       ("2026-03-01_12-00-00_S-1", (None, "S-1", "2026-03-01 12:00:00")),
                       ("a_b_2026-03-01_12-00-00", None), ("2026-03-01_12-00-00_", None),
                       ("2026-03-01 12-00-00", None), ("26-03-01_12-00-00", None)):
        p = names.parse_openephys_folder(name)
        check((p and (p.pre, p.post, p.start_local)) == want, "folder %s: %s" % (name, p))
    for name in ("2026-02-30_12-00-00", "2026-03-01_24-00-00", "1989-03-01_12-00-00"):
        try:
            names.parse_openephys_folder(name)
        except names.BadNameTime:
            continue
        fail("%s is not a valid time" % name)


def build_openephys(root):
    s = "SUBJ-ID-1255/"

    def put_oe(rel, data):
        put(root, O + "/" + s + rel, data)

    def binary(folder, node, segments, streams):
        """SEGMENTS: [(experiment, recording, {stream folder: samples})]; STREAMS: folder ->
        (rate text, channels)."""
        for exp, rec, samples in segments:
            seg = "%s/%sexperiment%d/recording%d" % (folder, node + "/" if node else "", exp, rec)
            put_oe(seg + "/structure.oebin",
                   oebin_text([(f, streams[f][0], streams[f][1]) for f in samples]))
            for f, n in samples.items():
                put_oe(seg + "/continuous/%s/continuous.dat" % f,
                       (b"%s/%s" % (seg.encode(), f.encode()) * 99999)[:2 * streams[f][1] * n])
                put_oe(seg + "/continuous/%s/sample_numbers.npy" % f, b"\x93NUMPY" + bytes(10))
            put_oe(seg + "/sync_messages.txt", b"Start Time for ... @ 30000 Hz: 0\n")
        put_oe(folder + "/" + (node + "/" if node else "") + "settings.xml", b"<SETTINGS/>")

    rhythm = {RHYTHM: ("30000.0", 4)}
    binary("2026-03-01_12-00-00", "Record Node 101",
           [(1, 1, {RHYTHM: 15000}), (1, 2, {RHYTHM: 7500})], rhythm)
    binary("SUBJ-ID-1255_2026-03-02_12-00-00", "Record Node 101", [(1, 1, {RHYTHM: 3000})], rhythm)
    binary("SUBJ-ID-1255_2026-03-02_12-00-00", "Record Node 102", [(1, 1, {RHYTHM: 3000})], rhythm)
    put_oe("SUBJ-ID-1255_2026-03-02_12-00-00/notes.txt", b"")               # not the GUI's
    put_oe("SUBJ-ID-1255_2026-03-02_12-00-00/Record Node 101/experiment1/recording1/events/"
           "%s/TTL/full_words.npy" % RHYTHM, b"")                            # zero bytes
    binary("2026-03-03_12-00-00", "Record Node 101", [(1, 1, {RHYTHM: 30000, NIDAQ: 40000})],
           {RHYTHM: ("30000", 4), NIDAQ: ("40000", 8)})
    binary("2026-03-18_12-00-00", "", [(1, 1, {RHYTHM: 30000})], {RHYTHM: ("30000", 2)})
    for seg, records in (("", 3), ("_2", 2)):                               # Open Ephys format
        for ch in ("CH1", "CH2"):
            put_oe("2026-03-04_12-00-00/100_%s%s.continuous" % (ch, seg),
                   cont_file(records, salt=(ch + seg).encode()))
    put_oe("2026-03-04_12-00-00/all_channels.events", b"events")
    put_oe("2026-03-04_12-00-00/settings.xml", b"<SETTINGS/>")
    for ch in ("CH1", "CH2"):
        put_oe("2026-03-05_12-00-00/Record Node 101/100_RhythmData-A_%s.continuous" % ch,
               cont_file(25, rate="25000", salt=ch.encode()))
    put_oe("2026-03-06_12-00-00/Record Node 101/experiment1.nwb",
           b"\x89HDF\r\n\x1a\n" + bytes(100))
    put_oe("2026-03-06_12-00-00/Record Node 101/settings.xml", b"<SETTINGS/>")
    binary("2026-03-07_12-00-00", "Record Node 101", [(1, 1, {RHYTHM: 10})], rhythm)
    os.remove(os.path.join(root, *(O + "/" + s + "2026-03-07_12-00-00/Record Node 101/experiment1/"
                                   "recording1/continuous/%s/continuous.dat" % RHYTHM).split("/")))
    binary("2026-03-08_12-00-00", "Record Node 101", [(1, 1, {RHYTHM: 10})], rhythm)
    with open(os.path.join(root, *(O + "/" + s + "2026-03-08_12-00-00/Record Node 101/experiment1/"
                                   "recording1/continuous/%s/continuous.dat" % RHYTHM).split("/")),
              "ab") as fh:
        fh.write(b"\0")
    binary("2026-03-09_12-00-00", "Record Node 101", [(1, 1, {RHYTHM: 10})], rhythm)
    put_oe("2026-03-09_12-00-00/Record Node 101/experiment1/recording1/continuous/other/"
           "continuous.dat", b"\0" * 16)
    put_oe("2026-03-10_12-00-00/settings.xml", b"<SETTINGS/>")
    put_oe("2026-03-11_12-00-00/Record Node 101/experiment1/recording1/structure.oebin", b"{")
    put_oe("2026-03-12_12-00-00/100_CH1.continuous", cont_file(2)[:-7])
    put_oe("2026-03-13_12-00-00/foo.continuous", cont_file(2))
    put_oe("2026-03-14_12-00-00/experiment1.nwb", b"not hdf5 at all")
    binary("OTHER-SUBJ_2026-03-15_12-00-00", "Record Node 101", [(1, 1, {RHYTHM: 10})], rhythm)
    binary("subj-id-1255_2026-03-16_12-00-00", "Record Node 101", [(1, 1, {RHYTHM: 10})], rhythm)
    put_oe("2026-03-17_12-00-00/100_CH1.continuous", cont_file(3, salt=b"a"))
    put_oe("2026-03-17_12-00-00/100_CH2.continuous", cont_file(2, salt=b"b"))  # shorter
    put_oe("2026-02-30_12-00-00/settings.xml", b"<SETTINGS/>")
    put_oe("notarecording/x.txt", b"x")
    put_oe("loose.txt", b"x")
    put(root, O + "/TEST/2026-03-01_12-00-00/experiment1.nwb", b"\x89HDF\r\n\x1a\n" + bytes(8))


def check_openephys(tmp):
    root = os.path.join(tmp, "oe")
    build_openephys(root)
    listing = walk.walk(root, O_SPEC)
    res = interpret([listing], {ROOT: root}, KNOWN)
    G = by_key(res)
    H = held_codes(res)
    pre = O + "/SUBJ-ID-1255/"

    def g(folder):
        return G["recording:%s:%s%s" % (ROOT, pre, folder)]

    def codes(x):
        return {n.code for n in x.notes}

    base = {"acquisition_system_code": "open_ephys", "modality": "ephys"}
    x = g("2026-03-01_12-00-00")
    check(x.status == "ready" and x.detail == dict(base, sample_rate_hz="30000", n_channels=4,
                                                    duration_s="0.75"),
          "binary, two segments: %s %s %s" % (x.status, x.hold, x.detail))
    check(x.duration == Fraction(3, 4) and x.start_local == "2026-03-01 12:00:00"
          and x.label == "2026-03-01_12-00-00" and x.subject_in_name == "SUBJ-ID-1255"
          and x.subject_id == "SUBJ-ID-1255" and x.kind == "recording" and x.layout == "openephys",
          "binary group values")
    check(len(x.files) == 9 and not x.held_files and all(
        f.role == "raw" and f.attributes["kind"] == "raw" and f.attributes["reader"] == "openephys"
        for f in x.files), "every file of the recording, raw: %s" % [f.path for f in x.files])
    check(not codes(x) & {"detail_not_single", "duration_inexact"}, "no note: %s" % (x.notes,))

    x = g("SUBJ-ID-1255_2026-03-02_12-00-00")
    check(x.status == "ready" and x.detail == dict(base, sample_rate_hz="30000", n_channels=4,
                                                    duration_s="0.1"),
          "two record nodes agreeing: %s %s" % (x.hold, x.detail))
    check([h.reason_code for h in x.held_files] == ["zero_byte"], "a zero-byte array held alone")
    check(H[pre + "SUBJ-ID-1255_2026-03-02_12-00-00/notes.txt"] == "not_acquisition_output",
          "a notes.txt in a recording folder")

    x = g("2026-03-03_12-00-00")
    check(x.status == "ready" and x.detail == dict(base, duration_s="1")
          and "detail_not_single" in codes(x), "two streams: %s %s" % (x.detail, x.notes))
    x = g("2026-03-18_12-00-00")
    check(x.status == "ready" and x.detail == dict(base, sample_rate_hz="30000", n_channels=2,
                                                    duration_s="1"), "GUI 0.5 layout: %s" % x.detail)

    x = g("2026-03-04_12-00-00")
    check(x.status == "ready" and x.detail == dict(base, sample_rate_hz="30000", n_channels=2)
          and "duration_inexact" in codes(x) and x.duration is None,
          "Open Ephys format, 5120 samples at 30 kHz: %s %s" % (x.detail, x.notes))
    x = g("2026-03-05_12-00-00")
    check(x.status == "ready" and x.detail == dict(base, sample_rate_hz="25000", n_channels=2,
                                                    duration_s="1.024"),
          "named stream in a Record Node: %s %s" % (x.hold, x.detail))
    x = g("2026-03-06_12-00-00")
    check(x.status == "ready" and x.detail == base
          and {"openephys_nwb_not_read", "detail_not_single"} <= codes(x), "NWB: %s" % (x.notes,))
    x = g("2026-03-17_12-00-00")
    check(x.status == "ready" and x.detail == base and "detail_not_single" in codes(x),
          "channels of different lengths: %s %s" % (x.detail, x.notes))

    for folder, code in (("2026-03-07_12-00-00", "openephys_missing_continuous_dat"),
                         ("2026-03-08_12-00-00", "openephys_partial_sample"),
                         ("2026-03-09_12-00-00", "openephys_unindexed_data"),
                         ("2026-03-10_12-00-00", "openephys_no_data"),
                         ("2026-03-11_12-00-00", "openephys_oebin_bad"),
                         ("2026-03-12_12-00-00", "openephys_partial_record"),
                         ("2026-03-13_12-00-00", "openephys_unrecognised_continuous"),
                         ("2026-03-14_12-00-00", "openephys_nwb_not_hdf5"),
                         ("OTHER-SUBJ_2026-03-15_12-00-00", "subject_mismatch")):
        x = g(folder)
        check(x.status == "held" and x.hold.reason_code == code
              and (x.detail == {}) == code.startswith("openephys_"),
              "%s: expected %s, got %s %s" % (folder, code, x.status, x.hold))
    x = g("subj-id-1255_2026-03-16_12-00-00")
    check(x.status == "ready" and "subject_name_case_variant" in codes(x), "case variant")
    check(H[pre + "2026-02-30_12-00-00/settings.xml"] == "invalid_name_time"
          and H[pre + "notarecording/x.txt"] == "unrecognised_folder"
          and H[pre + "loose.txt"] == "not_in_recording_folder", "loose items %s"
          % {k: v for k, v in H.items() if k.startswith(pre)})
    t = G["recording:%s:%s/TEST/2026-03-01_12-00-00" % (ROOT, O)]
    check(t.status == "held" and t.hold.reason_code == "unknown_subject", "unknown subject")
    check(res.complete, "complete listing")

    # Ready groups have a digest; the sighting is deterministic.
    again = interpret([walk.walk(root, O_SPEC)], {ROOT: root}, KNOWN)
    check(without_headers(again) == without_headers(res), "a second interpretation differs")
    for x in res.groups:
        if x.status == "ready":
            ids.client_digest(x)

    # A warm cache gives the same result and opens nothing; hostile entries are misses.
    with CountingOpener() as o:
        cold = interpret([listing], {ROOT: root}, KNOWN)
    readers = {e["reader"] for e in cold.headers.values()}
    check({"oebin/2", "oecontinuous/2", "nwb/1"} <= readers, "readers cached: %s" % readers)
    for entry in cold.headers.values():
        ids.canonical_json(entry)
    loaded = cache.HeaderCache({k: json.loads(json.dumps(v)) for k, v in cold.headers.items()})
    with CountingOpener() as o:
        warm = interpret([listing], {ROOT: root}, KNOWN, header_cache=loaded)
    check(o.opened == [] and without_headers(warm) == without_headers(cold),
          "openephys: a warm cache differs or opened %s" % o.opened[:3])
    want = without_headers(cold)
    tried = 0
    for key, e in cold.headers.items():
        variants = [{"reader": e["reader"]}, dict(e, extra=1),
                    {"reader": e["reader"], "problem": ["unreadable_file", "x"]},
                    {"reader": e["reader"], "problem": ["rhd_bad_magic", "wrong reader"]}]
        if "streams" in e:
            for rows in (None, 5, [5], [["a", "30000/1"]], [["a", "0/1", 4]], [["a", "1/0", 4]],
                         [["a", "60000/2", 4]], [["a", "30000/1", 0]], [["a", "30000/1", True]],
                         [["..", "30000/1", 4]], [["", "30000/1", 4]], [["a", 30000, 4]],
                         [["a", "30000/1", 4], ["a", "30000/1", 4]], [["a", "30000/1", 4.0]]):
                variants.append({"reader": e["reader"], "streams": rows})
        if "records" in e:
            for v in (None, -1, "3", 3.0, True, e["records"] + 1):
                variants.append(dict(e, records=v))
            for v in ("0/1", "1/0", "-1/1", "30000", 30000, "60000/2"):
                variants.append(dict(e, sample_rate=v))
        if "hdf5" in e:
            for v in (False, 1, "true", None):
                variants.append(dict(e, hdf5=v))
        for bad in variants:
            c = dict(cold.headers)
            c[key] = bad
            try:
                r = interpret([listing], {ROOT: root}, KNOWN, header_cache=c)
            except Exception as exc:  # noqa: BLE001
                fail("a hostile cache entry crashed the interpretation: %r -> %r" % (bad, exc))
            check(without_headers(r) == want, "a hostile cache entry changed the result: %r"
                  % (bad,))
            tried += 1
    check(tried > 100, "hostile openephys entries tried: %d" % tried)


def _struct_var(name, dims):
    """An uncompressed miMATRIX: a struct array of DIMS with no field."""
    def el(t, data):
        return struct.pack("<II", t, len(data)) + data + b"\0" * (-len(data) % 8)
    body = (el(6, struct.pack("<II", 2, 0)) + el(5, struct.pack("<%di" % len(dims), *dims))
            + el(1, name.encode()) + el(5, struct.pack("<i", 0)) + el(1, b""))
    return struct.pack("<II", 14, len(body)) + body


def check_hostile_numbers(tmp):
    """A number in a file too large to convert holds that file, quickly; never the run."""
    import io
    import time
    from nas_import import openephys as oe
    started = time.monotonic()
    rates = ("1e99999", "1e999999999999999999999", "1e9999999", "1e-99999", "1e13",
             "0.0000001", "3" * 33, "30000." + "0" * 40, '"%s"' % ("9" * 20000))
    for rate in rates:
        data = oebin_text([("a", rate, 1)])
        expect_problem(lambda: oe.read_oebin(io.BytesIO(data), len(data)),
                       "openephys_oebin_bad", "oebin sample_rate %s" % rate[:30])
    for rate in ("1e12", "0.000001", "1" + "0" * 11 + "." + "0" * 19):
        data = oebin_text([("a", rate, 1)])
        oe.read_oebin(io.BytesIO(data), len(data))            # the bounds themselves are read
    for rate in ("1e5000", "1e-5000", "1e999999999999999999999", "1e13"):
        data = cont_file(1, rate=rate)
        expect_problem(lambda: oe.read_continuous(io.BytesIO(data), len(data)),
                       "openephys_continuous_bad", ".continuous sampleRate %s" % rate)
    for text in ("10000000000000/1", "1/10000000"):
        try:
            oe.rate_from_text(text)
            fail("a cached rate a read refuses was accepted: %s" % text)
        except ValueError:
            pass
    # MAT: a struct array with no field claims as many elements as its dimensions say.
    head = b"MATLAB 5.0 MAT-file, a test".ljust(116, b" ") + b"\0" * 8 + b"\x00\x01IM"
    info = _struct_var("Info", [1, 1])
    for dims in ([2 ** 31 - 1] * 2, [2 ** 31 - 1] * 600):
        data = head + _struct_var("Data", dims) + info
        expect_problem(lambda: mat_bytes(data), "mat_corrupt", "MAT dims %d x 2^31-1" % len(dims))
        expect_problem(lambda: mat5.verify_file(io.BytesIO(data), len(data)), "mat_corrupt",
                       "MAT verify dims %d x 2^31-1" % len(dims))
    data = head + _struct_var("Data", [65536, 65536]) + info             # 2^32: a MATLAB size
    expect_problem(lambda: mat5.epsych_trials(mat_bytes(data)), "mat_corrupt", "2^32 trials")
    check(mat5.epsych_trials(mat_bytes(head + _struct_var("Data", [1, 7]) + info)) == 7,
          "a struct without fields still counts its trials")
    check(time.monotonic() - started < 10, "hostile numbers took %.1f s" % (time.monotonic()
                                                                           - started))

    # Through the interpretation: the bad recordings are held, the good one beside them is ready.
    root = os.path.join(tmp, "hostile")
    pre = O + "/SUBJ-ID-1255/"
    put(root, pre + "2026-03-01_12-00-00/structure.oebin", oebin_text([("a", "30000", 1)]))
    put(root, pre + "2026-03-01_12-00-00/continuous/a/continuous.dat", b"\0" * 60)
    for k, rate in enumerate(("1e99999", "1e999999999999999999999", "1e9999999",
                              '"%s"' % ("9" * 20000))):
        folder = pre + "2026-03-%02d_12-00-00/" % (k + 2 if k < 3 else 6)
        put(root, folder + "structure.oebin", oebin_text([("a", rate, 1)]))
        put(root, folder + "continuous/a/continuous.dat", b"\0" * 60)
    put(root, pre + "2026-03-05_12-00-00/100_CH1.continuous", cont_file(1, rate="1e5000"))
    started = time.monotonic()
    res = interpret([walk.walk(root, O_SPEC)], {ROOT: root}, KNOWN)
    check(time.monotonic() - started < 10, "the interpretation took %.1f s"
          % (time.monotonic() - started))
    G = by_key(res)
    key = "recording:%s:%s%s" % (ROOT, pre, "%s")
    check(G[key % "2026-03-01_12-00-00"].status == "ready", "the good recording is ready")
    for day, code in (("02", "openephys_oebin_bad"), ("03", "openephys_oebin_bad"),
                      ("04", "openephys_oebin_bad"), ("05", "openephys_continuous_bad"),
                      ("06", "openephys_oebin_bad")):
        g = G[key % ("2026-03-%s_12-00-00" % day)]
        check(g.status == "held" and g.hold.reason_code == code,
              "recording of 2026-03-%s: %s %s" % (day, g.status, g.hold))
    held = G[key % "2026-03-06_12-00-00"].hold.sentence
    check(len(held) <= cache.SENTENCE_MAX + 100, "a 20000-digit text kept as a %d-character "
          "reason" % len(held))

    # The safety net: anything else a reader raises holds the file, and is not cached.
    f = walk.walk(root, O_SPEC).files[0]
    real = oe.read_oebin
    for raised in (ValueError("Exceeds the limit (4300 digits)"), RecursionError(),
                   MemoryError(), OverflowError("x"), struct.error("unpack"), KeyError("k"),
                   __import__("decimal").InvalidOperation()):
        def boom(fh, size, raised=raised):
            raise raised
        oe.read_oebin = boom
        try:
            reader = cache.HeaderReader(ROOT, root)
            exc = expect_problem(lambda: reader.read(f, "oebin"), "openephys_oebin_bad",
                                 "a reader raising %r" % raised)
            check(type(raised).__name__ in exc.sentence and reader.fresh == {},
                  "unforeseen %r: %s; cached %s" % (raised, exc.sentence, reader.fresh))
        finally:
            oe.read_oebin = real
    for raised in (OSError(5, "I/O error"), KeyboardInterrupt()):
        def boom(fh, size, raised=raised):
            raise raised
        oe.read_oebin = boom
        try:
            cache.HeaderReader(ROOT, root).read(f, "oebin")
            fail("%r became a hold" % raised)
        except content.ContentProblem as exc:          # an OSError: transient, as ever
            check(isinstance(raised, OSError) and exc.code == "unreadable_file",
                  "%r: %s" % (raised, exc.code))
        except KeyboardInterrupt:
            check(isinstance(raised, KeyboardInterrupt), "KeyboardInterrupt")
        finally:
            oe.read_oebin = real


def check_zone_mismatch(tmp):
    """A pairing of two time zones is refused before anything is read, and check tells it."""
    from nas_import import engine
    from nas_import.database import Directory
    root = mini(tmp, "zones")
    for zone in ("America/Chicago", "US/Eastern"):
        specs = [SPECS[0], dataclasses.replace(SPECS[1], time_zone=zone)]
        try:
            interpret([walk.walk(root, s) for s in specs], {ROOT: root}, KNOWN)
            fail("a pairing of America/New_York with %s was accepted" % zone)
        except ValueError as exc:
            check(all(t in str(exc) for t in (E, I, zone, "America/New_York")),
                  "the refusal does not name both directories and zones: %s" % exc)
    interpret([walk.walk(root, s) for s in SPECS], {ROOT: root}, KNOWN)       # one zone: fine

    def d(id_, path, layout, zone, pair_with=None, mode="register"):
        return Directory(id_, 1, ROOT, path, layout, "RIG3", pair_with, zone, 0, mode)
    same = [d(1, E, "epsych", "America/New_York"), d(2, I, "intan", "America/New_York", 1)]
    check(engine.pairing_problems(same) == [], "one zone is no problem")
    two = [d(1, E, "epsych", "America/New_York"), d(2, I, "intan", "US/Eastern", 1)]
    told = engine.pairing_problems(two)
    check(len(told) == 1 and "US/Eastern" in told[0] and "America/New_York" in told[0]
          and "1 %s:%s" % (ROOT, E) in told[0] and "2 %s:%s" % (ROOT, I) in told[0],
          "check's sentence: %s" % told)
    check(len(engine.pairing_problems([two[0], dataclasses.replace(two[1], mode="off")])) == 1,
          "a directory in use judged with an off partner of another zone is told")
    check(engine.pairing_problems([dataclasses.replace(two[0], mode="off"),
                                   dataclasses.replace(two[1], mode="off")]) == [],
          "two directories both off are not told")


def check_what_is_a_recordings_file(tmp):
    """What the acquisition system writes is the recording; anything else in its folder is
    held by itself, whatever its depth, and neither holds nor changes the recording."""
    root = mini(tmp, "ours")
    n = 2000
    info = rhd_header(fs=1000.0, n_amp=1)
    time_dat = struct.pack("<%di" % n, *range(n))
    base = I + "/SUBJ-ID-1255/SUBJ-ID-1255_2607%02d_095155"
    own = {
        1: {"a.rhd": rhd_file(10), "B.RHD": rhd_file(10), "settings.xml": b"<xml/>",
            "notes_260701_095200.txt": b"x"},
        2: {"info.rhd": info, "time.dat": time_dat, "amplifier.dat": b"\1" * (2 * n),
            "lowpass.dat": b"l", "highpass.dat": b"h", "spike.dat": b"s", "auxiliary.dat": b"a",
            "supply.dat": b"v", "analogin.dat": b"i", "analogout.dat": b"o", "digitalin.dat": b"d",
            "digitalout.dat": b"e", "settings.xml": b"<xml/>"},
        3: {"info.rhd": info, "time.dat": time_dat, "amp-A-000.dat": b"\1" * (2 * n),
            "low-A-000.dat": b"l", "high-A-000.dat": b"h", "spike-A-000.dat": b"s",
            "aux-A-AUX1.dat": b"a", "vdd-A-VDD1.dat": b"v", "board-ANALOG-IN-1.dat": b"b",
            "board-DIGITAL-IN-00.dat": b"\4"}}
    foreign = ("kilosort4/spike_times.npy", "kilosort4/amplifier.dat", "kilosort4/settings.xml",
               "_manifest.json", "notes.txt", "notes_mine.txt", "temp_wh.dat", "empty.bin",
               "analysis/deep/er/x.png")
    for day, files in own.items():
        for name, data in files.items():
            put(root, base % day + "/" + name, data)
    clean = by_key(scan_root(root, specs=[I_ALONE]))
    linked = True
    for day in own:
        for name in foreign:
            put(root, base % day + "/" + name, b"" if name == "empty.bin" else b"foreign")
        try:                                      # a link and an unstorable name: not RHX's
            os.symlink(os.path.join(root, "nowhere"),
                       os.path.join(root, *(base % day).split("/"), "sorted"))
        except (OSError, NotImplementedError):
            linked = False
        put(root, base % day + "/kilosort4/caf\u00e9.npy", b"x")
    # The split formats' names mean nothing beside a traditional recording's files.
    put(root, base % 1 + "/amplifier.dat", b"converted for a sorter")
    res = scan_root(root, specs=[I_ALONE])
    G, H = by_key(res), held_codes(res)
    for day, files in own.items():
        key = "recording:%s:%s" % (ROOT, base % day)
        g = G[key]
        check(g.status == "ready" and {f.path.rsplit("/", 1)[1] for f in g.files} == set(files)
              and not g.held_files and all(f.role == "raw" for f in g.files),
              "the files of recording %d: %s %s" % (day, g.hold, [f.path for f in g.files]))
        check(g == clean[key] and ids.signature(g) == ids.signature(clean[key]),
              "foreign files changed recording %d" % day)
        for name in foreign:
            check(H.get(base % day + "/" + name) == "not_acquisition_output", "%s: %s"
                  % (name, H.get(base % day + "/" + name)))
        check(H.get(base % day + "/sorted") == ("symbolic_link" if linked else None)
              and H[base % day + "/kilosort4/caf\u00e9.npy"] == "path_not_storable",
              "odd entries that are not RHX's are loose")
    check(H.get(base % 1 + "/amplifier.dat") == "not_acquisition_output",
          "an amplifier.dat beside a traditional recording")
    # A recording's folder with only foreign files is still in sight (pairing), held.
    put(root, base % 4 + "/kilosort4/spike_times.npy", b"foreign")
    g = by_key(scan_root(root, specs=[I_ALONE]))["recording:%s:%s" % (ROOT, base % 4)]
    check(g.hold.reason_code == "recording_folder_without_rhd" and not g.all_paths(),
          "a folder with a sorter's files only: %s" % (g.hold,))
    # An override that skips the recording settles what lies in its folder.
    ov = subjects.parse_overrides("root,relative_path,subject_id,reason\nnas-test,%s,skip,aborted\n"
                                  % (base % 2))
    res = scan_root(root, ov, specs=[I_ALONE])
    told = {r.path: r.reason_code for r in res.reported}
    check(all(told.get(base % 2 + "/" + name) == "override_skip" for name in foreign)
          and held_codes(res)[base % 3 + "/notes.txt"] == "not_acquisition_output",
          "a skipped recording's folder: %s" % told)

    # Open Ephys: the binary format with GUI 0.5's and today's names and a sorter's output
    # beside its files; then the two other formats.
    pre = O + "/SUBJ-ID-1255/"
    one = pre + "2026-03-01_12-00-00/"
    seg = one + "Record Node 101/experiment1/recording1/"
    ours = {seg + "structure.oebin": oebin_text([(RHYTHM, "30000", 1)]),
            seg + "sync_messages.txt": b"m", one + "Record Node 101/settings.xml": b"<x/>",
            one + "Record Node 101/settings_2.xml": b"<x/>",
            seg + "continuous/%s/continuous.dat" % RHYTHM: b"\0" * 60}
    for name in ("sample_numbers", "timestamps", "synchronized_timestamps"):
        ours[seg + "continuous/%s/%s.npy" % (RHYTHM, name)] = b"n"
    for name in ("states", "sample_numbers", "timestamps", "full_words", "channel_states",
                 "channels"):
        ours[seg + "events/%s/TTL/%s.npy" % (RHYTHM, name)] = b"n"
    ours[seg + "events/MessageCenter/text.npy"] = b"n"
    for name in ("waveforms", "sample_numbers", "timestamps", "electrode_indices", "clusters"):
        ours[seg + "spikes/Spike_Detector-102.Rhythm/Electrode1/%s.npy" % name] = b"n"
    for name in ("spike_waveforms", "spike_times", "spike_electrode_indices", "spike_clusters",
                 "metadata"):
        ours[seg + "spikes/Spike_Detector-102.0/spike_group_1/%s.npy" % name] = b"n"
    two = pre + "2026-03-02_12-00-00/"
    ours.update({two + "100_CH1.continuous": cont_file(3), two + "all_channels.events": b"e",
                 two + "messages.events": b"e", two + "TTp106.0n0.spikes": b"s",
                 two + "Continuous_Data.openephys": b"<x/>", two + "settings.xml": b"<x/>"})
    three = pre + "2026-03-03_12-00-00/"
    ours[three + "Record Node 101/experiment_1.nwb"] = b"\x89HDF\r\n\x1a\n" + bytes(8)
    theirs = [seg + "continuous/%s/%s" % (RHYTHM, name) for name in
              ("spike_times.npy", "params.py", "temp_wh.dat", "kilosort4/spike_times.npy",
               "kilosort4/timestamps.npy", "kilosort4/settings.xml")]
    theirs += [seg + "spikes/phy/spike_times.npy", seg + "notes.txt", one + "notes.txt",
               one + "sorted/spike_clusters.npy", two + "kilosort4/spike_times.npy",
               two + "analysis.json", three + "derived.nwb", three + "Record Node 101/out.mat"]
    root = os.path.join(tmp, "ours_oe")
    for rel, data in ours.items():
        put(root, rel, data)
    before = by_key(interpret([walk.walk(root, O_SPEC)], {ROOT: root}, KNOWN))
    for rel in theirs:
        put(root, rel, b"foreign")
    res = interpret([walk.walk(root, O_SPEC)], {ROOT: root}, KNOWN)
    placed = {f.path for g in res.groups for f in g.files}
    check(placed == set(ours), "the GUI's files: missing %s, too many %s"
          % (sorted(set(ours) - placed), sorted(placed - set(ours))))
    check(by_key(res) == before and all(g.status == "ready" for g in res.groups),
          "foreign files changed an Open Ephys recording: %s" % [g.hold for g in res.groups])
    check(held_codes(res) == dict.fromkeys(theirs, "not_acquisition_output"),
          "what is not the GUI's: %s" % held_codes(res))
    try:                                          # a link where the GUI has a folder of data
        os.symlink(os.path.join(root, "nowhere"),
                   os.path.join(root, *(one + "Record Node 102").split("/")))
    except (OSError, NotImplementedError):
        return
    g = by_key(interpret([walk.walk(root, O_SPEC)], {ROOT: root}, KNOWN))[
        "recording:%s:%s" % (ROOT, one[:-1])]
    check(g.status == "held" and g.hold.reason_code == "symbolic_link",
          "a linked Record Node holds the recording: %s %s" % (g.status, g.hold))


def check_modification_times(tmp):
    """A modification time a bigint cannot hold holds the file's group, never the listing."""
    from types import SimpleNamespace

    from nas_import.layouts import _common
    root = mini(tmp, "mtimes")
    good = recording_folder(root, "SUBJ-ID-1255", "SUBJ-ID-1255_260709_095155")
    bad = recording_folder(root, "SUBJ-ID-1255", "SUBJ-ID-1255_260710_095155")
    twin = E + "/SUBJ-ID-1255/SUBJ-ID-1255_260801T094800%s.mat"
    put(root, twin % "", fixture("epsych_n5_z.mat"))
    put(root, twin % "_psych", fixture("epsych_n5_z.mat"))
    real = walk._lstat
    for ns, ok in ((2 ** 63 - 1, True), (2 ** 63, False), (-2 ** 63, True), (-2 ** 63 - 1, False),
                   (10_413_792_000 * 10 ** 9, False),           # 2300-01-01
                   (-11_644_473_600 * 10 ** 9, False),          # 1601-01-01, a Windows zero
                   (253_402_300_800 * 10 ** 9, False)):         # 10000-01-01
        check((_common.unstorable_mtime(ns) is None) == ok, "unstorable_mtime(%d)" % ns)
        if ok:
            continue

        def lstat(entry, ns=ns):
            st = real(entry)
            if entry.path.endswith("_psych.mat") or ("_260710_" in entry.path
                                                     and entry.name == "settings.xml"):
                return SimpleNamespace(st_mode=st.st_mode, st_size=st.st_size, st_mtime_ns=ns)
            return st
        walk._lstat = lstat
        try:
            res = scan_root(root)
        finally:
            walk._lstat = real
        G = by_key(res)
        check(G["recording:%s:%s" % (ROOT, good)].status == "ready", "the recording beside it")
        for key in ("recording:%s:%s" % (ROOT, bad), bk("SUBJ-ID-1255/SUBJ-ID-1255_260801T094800")):
            check(G[key].status == "held" and G[key].hold.reason_code == "mtime_not_storable"
                  and str(ns) in G[key].hold.sentence, "%s at %d: %s" % (key, ns, G[key].hold))


def mat_with_a_name(name):
    """A MAT 5.0 file with one double matrix called NAME and too few bytes for its elements."""
    def el(t, data):
        return struct.pack("<II", t, len(data)) + data + b"\0" * (-len(data) % 8)
    body = (el(6, struct.pack("<II", 6, 0)) + el(5, struct.pack("<ii", 1, 500)) + el(1, name)
            + b"\0" * 8)
    return (b"MATLAB 5.0 MAT-file".ljust(116) + b"\0" * 8 + b"\x00\x01IM"
            + struct.pack("<II", 14, len(body)) + body)


def check_told_text(tmp):
    """Text copied from a file into a sentence is safe to store, wherever it is made."""
    from nas_import.database import MemoryWrite, _safe
    from nas_import.model import HeldItem, Hold, Note, ReportedItem
    raw = "Da\0a\n\x7f\x85 \ud800 \u00e9"
    want = "Da\\x00a\\x0a\\x7f\\x85 \\ud800 \u00e9"
    check(ids.shown(raw) == want and ids.shown(want) == want, "shown: %r" % ids.shown(raw))
    for made in (content.ContentProblem("mat_corrupt", raw), Hold("mat_corrupt", raw),
                 Note("x", raw), HeldItem("p", "mat_corrupt", raw),
                 ReportedItem("p", "empty_folder", raw)):
        check(made.sentence == want, "%s keeps %r" % (type(made).__name__, made.sentence))
    check(MemoryWrite("p", "held", reason=raw).reason == want, "MemoryWrite")
    check(_safe({"a\0": ["x\ny\0", 3, None, {"b": "\ud800"}]})
          == {"a\\x00": ["x\ny\\x00", 3, None, {"b": "\\ud800"}]}, "a run's details")

    # Through the readers and the header cache: the cached sentence is the safe one.
    root = mini(tmp, "told")
    put(root, E + "/SUBJ-ID-1255/SUBJ-ID-1255_260709T094800.mat", mat_with_a_name(b"Da\0a"))
    res = scan_root(root, specs=[E_ALONE])
    h = res.groups[0].held_files[0]
    check(h.reason_code == "mat_corrupt" and "Da\\x00a" in h.sentence and "\0" not in h.sentence,
          "a NUL in a variable's name: %r" % h.sentence)
    (entry,) = res.headers.values()
    check(entry["problem"][1] == h.sentence, "the cached sentence: %r" % (entry,))
    hostile = {k: dict(v, problem=["mat_corrupt", "x\0y"]) for k, v in res.headers.items()}
    again = scan_root(root, specs=[E_ALONE], header_cache=hostile)
    check(again.groups[0].held_files[0].sentence == "x\\x00y", "a hostile cached sentence")
    try:
        subjects.parse_overrides("root,relative_path,subject_id,reason\nr,a/b,skip,a\0b\n")
        fail("an override's reason with a NUL was accepted")
    except subjects.OverrideError as exc:
        check("line 2" in str(exc) and "NUL" in str(exc), "the refusal: %s" % exc)


def check_partial_copies(tmp):
    """A copy the desktop app did not finish is ignored and counted, never a recording's file."""
    root = mini(tmp, "partial")
    base = recording_folder(root, "SUBJ-ID-1255", "SUBJ-ID-1255_260709_095155")
    clean = by_key(scan_root(root))
    left = base + "/.x.rhd.caraslabdb-partial-0123abcd"
    put(root, left, b"\0" * 100)
    put(root, base + "/.y.caraslabdb-partial-0123abcd/z.txt", b"a folder of the name is listed")
    res = scan_root(root)
    check([(i.path, i.reason_code, i.file_count) for i in res.ignored]
          == [(left, "ignored_name", 1)], "ignored: %s" % (res.ignored,))
    check(by_key(res) == clean and list(held_codes(res).values()) == ["not_acquisition_output"],
          "a cut-off copy changed the recording: %s" % held_codes(res))


def check_inexact_rate(tmp):
    """3333 1/3 Hz has no decimal: the rate is left empty and said, the duration is exact."""
    root = mini(tmp, "rate")
    base = I + "/SUBJ-ID-1255/SUBJ-ID-1255_260709_095155"
    put(root, base + "/a.rhd", rhd_file(25, fs=10000 / 3))
    g = by_key(scan_root(root, specs=[I_ALONE]))["recording:%s:%s" % (ROOT, base)]
    check(g.status == "ready" and g.detail == {
        "acquisition_system_code": "intan_rhx", "modality": "ephys", "n_channels": 4,
        "duration_s": "0.96"}, "a rate without a decimal: %s %s" % (g.hold, g.detail))
    said = ["the sample rate, 10000/3 Hz, has no exact decimal and is left empty"]
    check([n.sentence for n in g.notes if n.code == "sample_rate_inexact"] == said
          and ids.event_attributes(g, "v")["left_empty"] == said, "said: %s" % (g.notes,))


def main():
    check_rhd()
    check_mat()
    check_names()
    check_pairing_rule()
    check_ts()
    check_minor()
    check_openephys_readers()
    tmp = tempfile.mkdtemp(prefix="nas_import_")
    try:
        root = os.path.join(tmp, "root")
        symlinked = build_tree(root)
        _listings, first = check_tree(root, symlinked)
        check_overrides(root)
        check_walker(root)
        check_ids_and_stability(root, first)
        check_changed_during_scan(root)
        check_cache(tmp)
        check_d1_transient_members(tmp)
        check_d2_identity(tmp)
        check_d3_subject_folders(tmp)
        check_d4_odd_entries(tmp)
        check_r1_pair_specs(tmp)
        check_r2_recordings_in_sight(tmp)
        check_m8_case_conflicts(tmp)
        check_m13_incomplete(tmp)
        check_r7_hostile_cache(tmp)
        check_r8_mat_integrity(tmp)
        check_n1_unencodable_names(tmp)
        check_n2_nested_damage()
        check_n3_verify_cost(tmp)
        check_n4_unresolved_pools(tmp)
        check_roots_on_two_windows_drives(tmp)
        check_g_group_amp_count()
        check_e_hooks(tmp)
        check_intan_split(tmp)
        check_openephys(tmp)
        check_hostile_numbers(tmp)
        check_zone_mismatch(tmp)
        check_what_is_a_recordings_file(tmp)
        check_modification_times(tmp)
        check_told_text(tmp)
        check_partial_copies(tmp)
        check_inexact_rate(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("check_nas_import_parsing: OK")


if __name__ == "__main__":
    main()

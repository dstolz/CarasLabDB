"""The database-free parts of the client: values, tags, names, JSON, files, Rows."""

import datetime
import decimal
import hashlib
import os
import pathlib
import re
import zoneinfo

import pytest

from caraslabdb import (
    JsonText,
    Rows,
    display_tag,
    file_checksum,
    normalize_tag,
    normalize_variable_name,
    parse_tag,
    record_event_columns,
)
from caraslabdb import _values as V

from conftest import raises

REPO = pathlib.Path(__file__).resolve().parents[2]
MATLAB_CLASS = REPO / "@CarasLabDB" / "CarasLabDB.m"


# --- tags -------------------------------------------------------------------

@pytest.mark.parametrize("given, expected", [
    (" Stage:Raw ", "stage:raw"),
    ("Auditory_Cortex", "tag:auditory_cortex"),
    ("tag:pilot", "tag:pilot"),
    ("topic:a1.b-2", "topic:a1.b-2"),
])
def test_normalize_tag(given, expected):
    assert normalize_tag(given) == expected


def test_parse_and_display_tag():
    assert parse_tag("Stage:Raw") == ("stage", "raw")
    assert parse_tag("auditory_cortex") == ("tag", "auditory_cortex")
    assert display_tag("tag:auditory_cortex") == "auditory_cortex"
    assert display_tag("stage:raw") == "stage:raw"


@pytest.mark.parametrize("bad", ["", "  ", "stage:", ":raw", "9ns:x", "stage:raw:x", "a b",
                                 "stage:*", "\tstage:raw", "n" * 33 + ":x", "tag:" + "v" * 65,
                                 None, 7])
def test_invalid_tags_are_refused(bad):
    with raises("invalidTag"):
        normalize_tag(bad)


def test_wildcard_only_in_filters():
    assert normalize_tag("QC:*", allow_wildcard=True) == "qc:*"
    assert V.tag_tokens(["qc:*", None, "  ", "Pilot"]) == ["qc:*", "tag:pilot"]
    assert V.tag_tokens("stage:raw") == ["stage:raw"]
    assert V.tag_tokens(None) == []


def test_applies_to_is_checked_and_ordered():
    assert V.applies_to(["session", "event", "session"]) == ["event", "session"]
    assert V.applies_to("subject") == ["subject"]
    for bad in ([], ["events"], None):
        with raises("invalidValue"):
            V.applies_to(bad)


# --- variable names ---------------------------------------------------------

def test_normalize_variable_name():
    assert normalize_variable_name(" Probe   Depth ") == "probe depth"
    assert normalize_variable_name("ISI_ms") == "isi_ms"
    assert normalize_variable_name("a\tb\n c") == "a b c"
    assert normalize_variable_name(" A\vB\fC\r ") == "a b c"
    # Nothing outside ASCII is folded (the database folds nothing outside it): a
    # no-break space, other Unicode white space, a letter whose lower case is ASCII
    # under some collations (U+0130, the Kelvin sign) and accented letters are refused.
    for bad in ["", "9lives", "probe.depth", "a" * 64, "naïve", None, "probe\u200bdepth",
                "Probe\u00a0Depth", "\u3000probe", "probe\u2003depth", "depth\x85",
                "\u0130d", "\u212aelvin", "\u00c9TAT"]:
        with raises("invalidVariableName"):
            normalize_variable_name(bad)


# --- what must stay in step with the MATLAB class ----------------------------

def test_record_event_columns_are_the_matlab_class_ones():
    source = MATLAB_CLASS.read_text(encoding="utf-8")
    body = source[source.index("function cols = recordEventColumns"):]
    body = body[:body.index("function tags = normalizeTag")]
    found = {}
    for match in re.finditer(r'case "(\w+)"\s+cols = \[(.*?)\];', body, flags=re.S):
        found[match.group(1)] = tuple(re.findall(r'"(\w+)"', match.group(2)))
    assert set(found) == {"analysis", "recording", "behavior", "husbandry"}
    for event_type, columns in found.items():
        assert record_event_columns(event_type) == columns
    with raises("invalidValue"):
        record_event_columns("surgery")


def test_event_types_and_patterns_are_the_matlab_class_ones():
    source = MATLAB_CLASS.read_text(encoding="utf-8")
    known = source[source.index('known = ["birth"'):]
    known = known[:known.index("];")]
    assert tuple(re.findall(r'"(\w+)"', known)) == V.EVENT_TYPES
    for pattern in (V._TAG_NAMESPACE_RE, V._TAG_VALUE_RE, V._VARIABLE_RE):
        assert "'" + pattern.pattern + "'" in source
    assert V.detail_table("husbandry") == "husbandry_event"
    with raises("unknownEventType"):
        V.detail_table("event; DROP TABLE lab.event")


# --- JSON -------------------------------------------------------------------

def test_json_text_is_kept_as_written():
    text = '{"Th": [9, 3], "fs": 30000.0, "gain": 0.19500}'
    assert JsonText(text).text == text
    assert V.bind(JsonText(text)) == ("%s::jsonb", [text])
    assert JsonText(text).is_object() and not JsonText("[1]").is_object()
    for bad in ["", "  ", "{", '{"a": NaN}', '{"a": Infinity}', None]:
        with raises("invalidJson"):
            JsonText(bad)


def test_json_text_with_member_edits_only_the_front():
    j = JsonText(' {"fs": 30000.0, "b": [1,  2]} ')
    assert j.with_member("client_digest", "ab").text == \
        '{"client_digest":"ab","fs": 30000.0, "b": [1,  2]}'
    assert JsonText("{}").with_member("ids", ["x"], array=True).text == '{"ids":["x"]}'
    assert JsonText("{ }").with_member("ids", [], array=True).text == '{"ids":[] }'
    with raises("invalidJson"):
        j.with_member("fs", "x")
    with raises("invalidJson"):
        JsonText("[1]").with_member("a", "x")
    with raises("invalidValue"):
        j.with_member("Bad Name", "x")


def test_json_encode_keeps_digits():
    value = {"gain": 0.1 + 0.2, "n": 2**60, "d": decimal.Decimal("1.50"), "ok": True,
             "none": None, "list": (1, "a"), "t": datetime.date(2026, 7, 2)}
    assert V.json_encode(value) == ('{"gain": 0.30000000000000004, "n": 1152921504606846976, '
                                    '"d": 1.50, "ok": true, "none": null, "list": [1, "a"], '
                                    '"t": "2026-07-02"}')
    assert V.json_encode({"é": "ü\n"}) == '{"é": "ü\\n"}'
    # a whole float is the whole number, as MATLAB's jsonencode and the R client write it
    assert V.json_encode({"w": 72.0, "big": 2.0**53, "e": 1e22}) == (
        '{"w": 72, "big": 9007199254740992, "e": 10000000000000000000000}')
    for bad in ({"x": float("nan")}, {"x": float("inf")}, {1: "a"}, {"x": object()},
                {"x": decimal.Decimal("NaN")}):
        with raises("invalidJson"):
            V.json_encode(bad)


def test_a_json_date_time_names_its_zone():
    zone = zoneinfo.ZoneInfo("America/New_York")
    t = datetime.datetime(2026, 7, 2, 10, 0, 0, 123456, tzinfo=zone)
    assert V.json_encode({"t": t}) == '{"t": "2026-07-02T10:00:00.123456-04:00"}'
    # Without a zone it is refused, as every other time is: written as it is,
    # the text would name no instant.
    with raises("unzonedTime"):
        V.json_encode({"t": datetime.datetime(2026, 7, 2, 10, 0)})
    with raises("unzonedTime"):
        V.bind({"times": [t, datetime.datetime(2026, 7, 2, 10, 0)]})


# --- binding ----------------------------------------------------------------

def test_bind_leaves_out_what_is_not_given():
    assert V.bind(None) == ("NULL", [])
    assert V.bind(float("nan")) == ("NULL", [])
    assert not V.is_provided(None) and V.is_provided(0) and V.is_provided("") \
        and V.is_provided(False)


def test_bind_numbers_keep_their_digits():
    assert V.bind(71.9) == ("%s", [decimal.Decimal("71.9")])
    assert V.bind(0.1 + 0.2) == ("%s", [decimal.Decimal("0.30000000000000004")])
    assert V.bind(64) == ("%s", [64])
    # A float that is a whole number is that whole number: 72.0 is stored as
    # 72, as the MATLAB class and the R client store it, not as 72.0.
    # At any size: from 2**53 to 1e16 repr writes "9007199254740992.0", which
    # a numeric would keep with a decimal place; beyond, the whole number the
    # shortest decimal names (2**70 prints as 1.1805916207174113e+21).
    for whole, expected in ((72.0, 72), (1.2e10, 12000000000), (-3.0, -3), (0.0, 0),
                            (2.0**52, 2**52), (2.0**53, 2**53), (9.5e15, 9500000000000000),
                            (-2.0**53, -2**53), (1e16, 10**16), (1e22, 10**22),
                            (2.0**70, 1180591620717411300000)):
        placeholder, (bound,) = V.bind(whole)
        assert type(bound) is int and bound == expected, whole
        assert float(bound) == whole                                # the same double
    assert V.bind(decimal.Decimal("72.0")) == ("%s", [decimal.Decimal("72.0")])
    assert str(V.bind(decimal.Decimal("72.0"))[1][0]) == "72.0"       # a Decimal keeps its digits
    assert V.bind(True) == ("%s", [True])
    assert V.bind(decimal.Decimal("1.50")) == ("%s", [decimal.Decimal("1.50")])
    for bad in (float("inf"), float("-inf"), decimal.Decimal("Infinity")):
        with raises("nonFiniteValue"):
            V.bind(bad)
    with raises("invalidValue"):
        V.bind(object())


def test_a_datetime_without_a_zone_is_refused():
    with raises("unzonedTime"):
        V.bind(datetime.datetime(2026, 7, 2, 10, 0))
    zone = zoneinfo.ZoneInfo("America/New_York")
    t = datetime.datetime(2026, 7, 2, 10, 0, 0, 123456, tzinfo=zone)
    assert V.bind(t) == ("%s", [t])
    assert V.bind(datetime.date(2026, 7, 2)) == ("%s", [datetime.date(2026, 7, 2)])


def test_numpy_and_pandas_scalars_are_taken_as_python_values():
    np = pytest.importorskip("numpy")
    pd = pytest.importorskip("pandas")
    assert V.bind(np.int64(7)) == ("%s", [7])
    assert V.bind(np.float64(71.9)) == ("%s", [decimal.Decimal("71.9")])
    assert V.bind(np.bool_(True)) == ("%s", [True])
    assert V.bind(np.float64("nan")) == ("NULL", [])
    assert V.bind(pd.NA) == ("NULL", []) and V.bind(pd.NaT) == ("NULL", [])
    stamp = pd.Timestamp("2026-07-02T10:00:00.123456", tz="America/New_York")
    placeholder, (bound,) = V.bind(stamp)
    assert type(bound) is datetime.datetime and bound == stamp.to_pydatetime()
    with raises("unzonedTime"):
        V.bind(pd.Timestamp("2026-07-02T10:00:00"))
    assert V.json_encode({"a": np.array([1, 2]), "b": np.float64(0.5)}) == '{"a": [1, 2], "b": 0.5}'
    # A datetime64 names no zone. One finer than microseconds (pandas' unit)
    # is a bare count of nanoseconds to numpy, never to be written as a number.
    for unit in ("us", "ns"):
        moment = np.datetime64("2026-07-02T10:00:00", unit)
        with raises("unzonedTime"):
            V.bind(moment)
        with raises("unzonedTime"):
            V.json_encode({"t": moment})
        with raises("unzonedTime"):
            V.json_encode({"t": np.array([moment])})
    with raises("invalidValue"):
        V.bind(np.timedelta64(5, "ns"))
    assert V.bind(np.datetime64("NaT", "ns")) == ("NULL", [])
    assert V.bind(np.datetime64("2026-07-02")) == ("%s", [datetime.date(2026, 7, 2)])


def test_a_trailing_newline_does_not_pass_validation():
    # "$" alone also matches before a final newline; the checks use fullmatch.
    uuid_text = "0190d7a4-7c4a-7b1e-9d3c-0123456789ab"
    with raises("invalidValue"):
        V.check_uuid(uuid_text + "\n", "id")
    with raises("invalidValue"):
        V.check_identifier("weight_g\n", "column")
    for bad in ("stage:raw\n", "stage\n:raw", "pilot\n"):
        with raises("invalidTag"):
            normalize_tag(bad)
    with raises("invalidVariableName"):
        normalize_variable_name("probe depth\x0b\x1c")
    with raises("invalidJson"):
        V.json_encode({"x": decimal.Decimal("sNaN")})


def test_a_column_named_by_the_caller_is_held_to_its_kind():
    zone = zoneinfo.ZoneInfo("America/New_York")
    t = datetime.datetime(2026, 7, 2, 10, 0, tzinfo=zone)
    assert V.column_value("started_at", t, "detail") == t
    assert V.column_value("notes", "2026-07-02 10:00", "overrides") == "2026-07-02 10:00"
    assert V.column_value("n_channels", 64.0, "detail") == 64
    assert V.column_value("occurred_at", None, "overrides") is None
    carried = V.Text("2026-07-02 14:00:00+00")
    assert V.column_value("occurred_at", carried, "overrides") is carried
    for name in ("occurred_at", "recorded_at", "started_at", "finished_at", "created_at"):
        with raises("invalidValue"):            # text would be read in the session's zone
            V.column_value(name, "2026-07-02 10:00", "overrides")
        with raises("unzonedTime"):
            V.column_value(name, datetime.datetime(2026, 7, 2, 10, 0), "overrides")
    for name in sorted(V.WHOLE_NUMBER_COLUMNS):
        with raises("invalidValue"):            # PostgreSQL would round it
            V.column_value(name, 64.5, "detail")
        with raises("invalidValue"):
            V.column_value(name, "64", "detail")


def test_typed_arguments():
    assert V.as_integer(64.0, "n") == 64 and V.as_integer(None, "n") is None
    for bad in (64.5, "64", True):
        with raises("invalidValue"):
            V.as_integer(bad, "n")
    with raises("invalidValue"):
        V.as_integer(-1, "n", minimum=0)
    assert V.as_date("2026-07-02", "d") == datetime.date(2026, 7, 2)
    assert V.as_date(datetime.datetime(2026, 7, 2, 23, 0), "d") == datetime.date(2026, 7, 2)
    with raises("invalidValue"):
        V.as_date("07/02/2026", "d")
    assert V.check_uuid("0190D7A4-7C4A-7B1E-9D3C-0123456789AB", "id") == \
        "0190d7a4-7c4a-7b1e-9d3c-0123456789ab"
    for bad in ("not-a-uuid", "0190d7a47c4a7b1e9d3c0123456789ab", 5):
        with raises("invalidValue"):
            V.check_uuid(bad, "id")
    with raises("invalidValue"):
        V.check_identifier("weight_g; DROP", "column")
    with raises("unknownEntityKind"):
        V.check_kind("events")


# --- files ------------------------------------------------------------------

def test_file_checksum_matches_known_hashes(tmp_path):
    abc = tmp_path / "abc.bin"
    abc.write_bytes(b"abc")
    assert file_checksum(abc) == \
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert file_checksum(abc, algo="md5") == "900150983cd24fb0d6963f7d28e17f72"
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    assert file_checksum(empty) == \
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    # Longer than one 8 MiB chunk.
    data = bytes(range(256)) * (8 * 2**20 // 256) + b"12345"
    big = tmp_path / "big.bin"
    big.write_bytes(data)
    seen = []
    assert file_checksum(big, progress=seen.append) == hashlib.sha256(data).hexdigest()
    assert seen == [8 * 2**20, len(data)]
    with raises("fileNotFound"):
        file_checksum(tmp_path / "nope.bin")
    with raises("invalidValue"):
        file_checksum(abc, algo="sha1")


def test_relative_to_root(tmp_path):
    root = tmp_path / "data"
    (root / "G-0421" / "s 1").mkdir(parents=True)
    (tmp_path / "database").mkdir()
    inside = root / "G-0421" / "s 1" / "raw_100%.dat"
    inside.write_bytes(b"x")
    outside = tmp_path / "database" / "x.dat"
    outside.write_bytes(b"x")
    absolute, relative = V.relative_to_root(inside, str(root) + os.sep)
    assert relative == "G-0421/s 1/raw_100%.dat" and absolute == str(inside)
    with raises("fileNotUnderRoot"):
        V.relative_to_root(outside, root)       # "data" is not the parent of "database"
    with raises("fileNotFound"):
        V.relative_to_root(root / "missing.dat", root)
    with raises("rootNotFound"):
        V.relative_to_root(inside, tmp_path / "nope")


# --- Rows -------------------------------------------------------------------

def test_rows_know_their_columns():
    rows = Rows([{"a": 1, "b": "x"}, {"a": None, "b": "y"}], ["a", "b"])
    assert rows.columns == ("a", "b") and len(rows) == 2 and rows[1]["b"] == "y"
    assert rows.column("a") == [1, None]
    assert isinstance(rows[:1], Rows) and rows[:1].columns == ("a", "b")
    empty = Rows([], ["a", "b"])
    assert empty == [] and empty.columns == ("a", "b") and empty.column("a") == []
    with pytest.raises(KeyError):
        rows.column("c")


def test_rows_to_frame_keeps_exact_values():
    pd = pytest.importorskip("pandas")
    big = 2**60 + 1
    rows = Rows([{"n": big, "w": decimal.Decimal("71.900"), "s": "x", "ok": True},
                 {"n": None, "w": None, "s": None, "ok": None}], ["n", "w", "s", "ok"])
    frame = rows.to_frame()
    assert list(frame.columns) == ["n", "w", "s", "ok"]
    assert str(frame["n"].dtype) == "Int64" and int(frame["n"][0]) == big
    assert pd.isna(frame["n"][1])
    assert frame["w"][0] == decimal.Decimal("71.900") and str(frame["w"][0]) == "71.900"
    assert str(frame["ok"].dtype) == "boolean"
    floats = rows.to_frame(decimal_as_float=True)
    assert floats["w"][0] == 71.9 and str(floats["w"].dtype).lower().startswith("float")
    # ... which leaves the whole-number columns whole.
    assert str(floats["n"].dtype) == "Int64" and int(floats["n"][0]) == big
    # NaN is a value and NULL is not one; a float8 column keeps them apart.
    nan = float("nan")
    only_nan = Rows([{"f": 0.5}, {"f": nan}], ["f"]).to_frame()
    assert str(only_nan["f"].dtype) == "float64" and only_nan["f"][1] != only_nan["f"][1]
    both = Rows([{"f": 0.5}, {"f": nan}, {"f": None}], ["f"]).to_frame()
    assert both["f"][2] is None and both["f"][1] != both["f"][1] and both["f"][0] == 0.5
    empty = Rows([], ["a", "b"]).to_frame()
    assert list(empty.columns) == ["a", "b"] and len(empty) == 0


def test_a_flag_that_is_not_given_takes_its_default():
    # None or NaN for a flag whose default is True is "not given", never False
    for missing in (None, float("nan")):
        assert V.flag_or(missing, True) is True
        assert V.flag_or(missing, False) is False
    assert V.flag_or(False, True) is False and V.flag_or(True, False) is True
    assert V.flag_or(0, True) is False and V.flag_or(1, False) is True


def test_flags_not_given_take_their_default():
    nan = float("nan")
    for given in (None, nan):
        assert V.flag_or(given, True) is True
        assert V.flag_or(given, False) is False
    assert V.flag_or(False, True) is False


@pytest.mark.parametrize("use_active_views", [True, False])
def test_active_only_not_given_follows_the_client_setting(use_active_views):
    from caraslabdb import CarasLabDB
    client = CarasLabDB.__new__(CarasLabDB)
    client.use_active_views = use_active_views
    assert client._active(None) is use_active_views
    assert client._active(float("nan")) is use_active_views
    assert client._active(True) is True
    assert client._active(False) is False

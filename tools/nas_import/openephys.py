"""Headers of Open Ephys GUI recordings: ``structure.oebin``, ``.continuous`` and ``.nwb``.

Sources: the Open Ephys GUI's documentation of its record formats and the
readers of the neo package (0.14.6: ``rawio/openephysbinaryrawio.py`` and
``rawio/openephysrawio.py``), which agree on what is read here. No file from
the lab's rigs has been read by this code (``design_docs/nas-import.md``
§13).

**Binary format** (``structure.oebin``): a JSON file in each recording
segment's folder (``[Record Node N/]experimentK/recordingM/``). Its
``continuous`` list names one entry per stream: ``folder_name`` (the stream's
folder under ``continuous/``, written with a trailing ``/``),
``sample_rate`` (a JSON number), ``channels`` (one object per channel) and,
in most versions, ``num_channels``. :func:`read_oebin` gives, per stream,
the folder name without its trailing ``/``, the rate as an exact
:class:`Fraction` of the number AS WRITTEN (the JSON text is read as a
decimal, never as a binary float) and the channel count (``len(channels)``,
which must equal ``num_channels`` when that is given). The stream's samples
are ``continuous.dat``'s size over 2 bytes x channels (interleaved int16):
the layout does that arithmetic. Events and spikes are not read. Refused
(``openephys_oebin_bad``): a file over :data:`OEBIN_MAX` bytes, text that is
not UTF-8 JSON, a top level that is not an object, a ``continuous`` that is
not a list, an entry without a usable folder name (empty, ``.`` or ``..``,
a backslash, an empty component), a rate that is not a positive finite
number, or is outside :data:`RATE_MIN` to :data:`RATE_MAX` Hz or written
with more than :data:`RATE_DIGITS_MAX` digits (decided before any arithmetic,
:func:`rate_problem`), no channel, a ``num_channels`` that disagrees, two
entries naming one folder.

**Open Ephys format** (``*.continuous``, one file per channel): a 1024-byte
ASCII header of ``header.<key> = <value>;`` fields, then records of 2070
bytes: an int64 timestamp, a uint16 sample count (1024), a uint16 recording
number, 1024 big-endian int16 samples and a 10-byte marker.
:func:`read_continuous` requires ``format = 'Open Ephys Data Format'``, a
``version`` of at least 0.2 (the record holds the recording number from
0.2 on), ``sampleRate`` a positive decimal within the same bounds as the
binary format's rate, ``blockLength`` and
``header_bytes``, when given, 1024, a size that is the header plus whole
records (``openephys_partial_record`` otherwise), and a sample count of 1024
in the first and the last record. It gives the rate (exact, as written) and
the number of records. Not read: the timestamps, so gaps are not detected;
the samples are records x 1024.

**NWB** (``*.nwb``): HDF5, which the standard library cannot read.
:func:`check_nwb` only checks the HDF5 signature at byte 0
(``openephys_nwb_not_hdf5`` otherwise); nothing else is taken from the file.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from .content import ContentProblem

# Versions of what each reader makes of a file's bytes (cache.py): raise one
# whenever its result for the same bytes could change.
OEBIN_READER = "oebin/2"
CONTINUOUS_READER = "oecontinuous/2"
NWB_READER = "nwb/1"

OEBIN_MAX = 16 * 1024 * 1024            # bytes; a larger structure.oebin is refused
CONTINUOUS_HEADER = 1024
CONTINUOUS_SAMPLES = 1024
CONTINUOUS_RECORD = 8 + 2 + 2 + 2 * CONTINUOUS_SAMPLES + 10      # 2070
CONTINUOUS_FORMAT = "Open Ephys Data Format"
CONTINUOUS_MIN_VERSION = Decimal("0.2")
HDF5_SIGNATURE = b"\x89HDF\r\n\x1a\n"
FOLDER_MAX = 4096                       # characters of a cached folder name
RATE_TEXT_MAX = 128                     # characters of a cached "num/den"
# The sample rates accepted, decided from the number as written BEFORE any
# arithmetic: a rate of 1e99999 would take seconds to expand into a Fraction and
# then could not be written as text at all. Generous for any acquisition system
# (a microhertz to a terahertz, 32 significant digits, where a double has 17);
# with these bounds a rate's "num/den" text stays well under RATE_TEXT_MAX.
RATE_MIN = Decimal("0.000001")          # Hz
RATE_MAX = Decimal("1000000000000")     # Hz
RATE_DIGITS_MAX = 32                    # digits of the number as written


class OpenEphysProblem(ContentProblem):
    """An Open Ephys file cannot be read or accepted (reason code in ``code``)."""


@dataclass(frozen=True)
class OebinStream:
    folder: str                  # under continuous/, without the trailing "/"
    sample_rate: Fraction
    n_channels: int


@dataclass(frozen=True)
class ContinuousHeader:
    sample_rate: Fraction
    records: int

    @property
    def num_samples(self) -> int:
        return self.records * CONTINUOUS_SAMPLES


# --------------------------------------------------------------------------- structure.oebin
def _bad(sentence: str) -> OpenEphysProblem:
    return OpenEphysProblem("openephys_oebin_bad", sentence)


def _reject_constant(name):
    raise ValueError("%s is not a number" % name)


def rate_problem(value) -> str | None:
    """Why VALUE (a positive int, or a positive finite Decimal as written) is not a sample
    rate this reader accepts; None when it is.

    Decided by comparison and by counting digits only -- no arithmetic -- so a
    number like 1e99999 costs nothing (see RATE_MIN, RATE_MAX, RATE_DIGITS_MAX).
    """
    if isinstance(value, Decimal) and len(value.as_tuple().digits) > RATE_DIGITS_MAX:
        return "is written with more than %d digits" % RATE_DIGITS_MAX
    if type(value) is int:
        inside = int(RATE_MIN) <= value <= int(RATE_MAX)
    else:
        inside = RATE_MIN <= value <= RATE_MAX
    if not inside:
        return "is outside %s to %s Hz" % (RATE_MIN, RATE_MAX)
    return None


def _rate(value, what: str) -> Fraction:
    if type(value) is int or isinstance(value, Decimal):
        if isinstance(value, Decimal) and not value.is_finite():
            raise _bad("%s: sample_rate %s is not a finite number" % (what, value))
        if value > 0:
            why = rate_problem(value)
            if why is not None:
                raise _bad("%s: sample_rate %s %s" % (what, _shown_number(value), why))
            return Fraction(value)
    raise _bad("%s: sample_rate %r is not a positive number" % (what, value))


def _shown_number(value) -> str:
    """VALUE for a sentence: as written when short, else its first digits and its size."""
    text = str(value)
    if len(text) <= 40:
        return text
    if isinstance(value, Decimal):
        return "%s... (%d digits, magnitude 1E%+d)" % (text[:20], len(value.as_tuple().digits),
                                                       value.adjusted())
    return "%s... (%d digits)" % (text[:20], len(text))


def folder_problem(folder: str) -> str | None:
    """Why FOLDER (a stream's folder under continuous/, trailing "/" removed) is unusable."""
    if not folder:
        return "an empty folder name"
    if "\\" in folder:
        return "a backslash in the folder name %r" % folder
    for part in folder.split("/"):
        if part in ("", ".", ".."):
            return "the folder name %r has an empty, '.' or '..' component" % folder
    return None


def read_oebin(fh, size: int) -> tuple[OebinStream, ...]:
    """The continuous streams of the structure.oebin open as FH (SIZE bytes)."""
    if size > OEBIN_MAX:
        raise _bad("%d bytes, more than the %d this reader accepts" % (size, OEBIN_MAX))
    data = fh.read(size)
    if len(data) != size:
        raise ContentProblem("unreadable_file", "the file ended early while reading it")
    try:
        text = data.decode("utf-8-sig")
        doc = json.loads(text, parse_float=Decimal, parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise _bad("not UTF-8 JSON: %s" % str(exc)[:200]) from None
    except ArithmeticError:            # decimal.InvalidOperation: a number Decimal cannot hold
        raise _bad("a JSON number beyond what a decimal can hold") from None
    if not isinstance(doc, dict):
        raise _bad("the top level is not a JSON object")
    entries = doc.get("continuous", [])
    if not isinstance(entries, list):
        raise _bad("'continuous' is not a list")
    out: list[OebinStream] = []
    seen: set[str] = set()
    for k, e in enumerate(entries):
        what = "continuous[%d]" % k
        if not isinstance(e, dict):
            raise _bad("%s is not an object" % what)
        folder = e.get("folder_name")
        if not isinstance(folder, str):
            raise _bad("%s has no folder_name text" % what)
        folder = folder[:-1] if folder.endswith("/") else folder
        why = folder_problem(folder)
        if why is not None:
            raise _bad("%s: %s" % (what, why))
        if folder in seen:
            raise _bad("two streams name the folder %r" % folder)
        seen.add(folder)
        rate = _rate(e.get("sample_rate"), what)
        channels = e.get("channels")
        if not isinstance(channels, list) or not channels:
            raise _bad("%s has no channel" % what)
        n = len(channels)
        given = e.get("num_channels")
        if given is not None and (type(given) is not int or given != n):
            raise _bad("%s: num_channels %r, but %d channels are listed" % (what, given, n))
        out.append(OebinStream(folder, rate, n))
    return tuple(out)


def rate_text(rate: Fraction) -> str:
    return "%d/%d" % (rate.numerator, rate.denominator)


def rate_from_text(text) -> Fraction:
    """A positive rate from cached "num/den" text; ValueError otherwise."""
    if not isinstance(text, str) or len(text) > RATE_TEXT_MAX:
        raise ValueError("rate is not short text")
    num, sep, den = text.partition("/")
    if (sep != "/" or not num.isascii() or not den.isascii() or not num.isdigit()
            or not den.isdigit()):
        raise ValueError("rate is not num/den")
    if int(den) == 0 or int(num) == 0:
        raise ValueError("rate is zero or has a zero denominator")
    rate = Fraction(int(num), int(den))
    if rate_text(rate) != text:
        raise ValueError("rate is not in lowest terms")
    if not RATE_MIN <= rate <= RATE_MAX:
        raise ValueError("rate is outside what a read accepts")
    return rate


def oebin_to_entry(streams: tuple[OebinStream, ...]) -> dict:
    return {"reader": OEBIN_READER,
            "streams": [[s.folder, rate_text(s.sample_rate), s.n_channels] for s in streams]}


def oebin_from_entry(entry: dict, size: int) -> tuple[OebinStream, ...]:
    """read_oebin's result from a cache entry; ValueError unless a fresh read could give it."""
    if set(entry) != {"reader", "streams"} or size > OEBIN_MAX:
        raise ValueError("unexpected keys or size")
    rows = entry["streams"]
    if not isinstance(rows, list):
        raise ValueError("streams")
    out = []
    seen = set()
    for row in rows:
        if not isinstance(row, list) or len(row) != 3:
            raise ValueError("a stream row")
        folder, rate, n = row
        if (not isinstance(folder, str) or len(folder) > FOLDER_MAX or folder_problem(folder)
                or folder in seen):
            raise ValueError("a folder name")
        seen.add(folder)
        if type(n) is not int or n < 1:
            raise ValueError("a channel count")
        out.append(OebinStream(folder, rate_from_text(rate), n))
    return tuple(out)


# --------------------------------------------------------------------------- .continuous
def _cbad(sentence: str) -> OpenEphysProblem:
    return OpenEphysProblem("openephys_continuous_bad", sentence)


def _header_fields(raw: bytes) -> dict[str, str]:
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        raise _cbad("the 1024-byte header is not ASCII text") from None
    fields: dict[str, str] = {}
    for part in text.split(";"):
        if "=" not in part:
            continue                    # padding and line ends, as neo skips them
        key, _, value = part.partition("=")
        key = key.strip()
        if key.startswith("header."):
            key = key[len("header."):]
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] == "'":
            value = value[1:-1]
        if key in fields:
            raise _cbad("the header gives %s twice" % key)
        fields[key] = value
    return fields


def _decimal(text: str | None, what: str) -> Decimal:
    if text is None:
        raise _cbad("the header gives no %s" % what)
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise _cbad("%s %r is not a number" % (what, text)) from None
    if not value.is_finite():
        raise _cbad("%s %r is not a finite number" % (what, text))
    return value


def read_continuous(fh, size: int) -> ContinuousHeader:
    """The header of the .continuous file open as FH (SIZE bytes); see the module docstring."""
    if size < CONTINUOUS_HEADER:
        raise _cbad("%d bytes, shorter than the 1024-byte header" % size)
    raw = fh.read(CONTINUOUS_HEADER)
    if len(raw) != CONTINUOUS_HEADER:
        raise ContentProblem("unreadable_file", "the file ended early while reading it")
    fields = _header_fields(raw)
    if fields.get("format") != CONTINUOUS_FORMAT:
        raise _cbad("format %r, not %r" % (fields.get("format"), CONTINUOUS_FORMAT))
    version = _decimal(fields.get("version"), "version")
    if version < CONTINUOUS_MIN_VERSION:
        raise _cbad("version %s; records hold a recording number only from 0.2 on" % version)
    for key in ("blockLength", "header_bytes"):
        if key in fields and fields[key] != "1024":
            raise _cbad("%s %r, not 1024" % (key, fields[key]))
    rate = _decimal(fields.get("sampleRate"), "sampleRate")
    if rate <= 0:
        raise _cbad("sampleRate %s is not positive" % rate)
    why = rate_problem(rate)
    if why is not None:
        raise _cbad("sampleRate %s %s" % (_shown_number(rate), why))
    records, rest = divmod(size - CONTINUOUS_HEADER, CONTINUOUS_RECORD)
    if rest:
        raise OpenEphysProblem(
            "openephys_partial_record", "%d bytes after the header are %d whole records of %d "
            "bytes and %d bytes more" % (size - CONTINUOUS_HEADER, records, CONTINUOUS_RECORD, rest))
    for k in sorted({0, records - 1}) if records else ():
        fh.seek(CONTINUOUS_HEADER + k * CONTINUOUS_RECORD + 8)
        head = fh.read(2)
        if len(head) != 2:
            raise ContentProblem("unreadable_file", "the file ended early while reading it")
        n = struct.unpack("<H", head)[0]
        if n != CONTINUOUS_SAMPLES:
            raise _cbad("record %d says %d samples, not %d" % (k + 1, n, CONTINUOUS_SAMPLES))
    return ContinuousHeader(Fraction(rate), records)


def continuous_to_entry(h: ContinuousHeader) -> dict:
    return {"reader": CONTINUOUS_READER, "sample_rate": rate_text(h.sample_rate),
            "records": h.records}


def continuous_from_entry(entry: dict, size: int) -> ContinuousHeader:
    if set(entry) != {"reader", "sample_rate", "records"}:
        raise ValueError("unexpected keys")
    records = entry["records"]
    if type(records) is not int or records < 0:
        raise ValueError("records")
    if CONTINUOUS_HEADER + records * CONTINUOUS_RECORD != size:
        raise ValueError("sizes")
    return ContinuousHeader(rate_from_text(entry["sample_rate"]), records)


# --------------------------------------------------------------------------- .nwb
def check_nwb(fh, size: int) -> bool:
    """True when the file starts with the HDF5 signature; OpenEphysProblem otherwise."""
    head = fh.read(len(HDF5_SIGNATURE)) if size >= len(HDF5_SIGNATURE) else b""
    if size >= len(HDF5_SIGNATURE) and len(head) != len(HDF5_SIGNATURE):
        raise ContentProblem("unreadable_file", "the file ended early while reading it")
    if head != HDF5_SIGNATURE:
        raise OpenEphysProblem("openephys_nwb_not_hdf5", "no HDF5 signature at the start of "
                               "the file (%d bytes)" % size)
    return True


def nwb_to_entry(_ok: bool) -> dict:
    return {"reader": NWB_READER, "hdf5": True}


def nwb_from_entry(entry: dict, size: int) -> bool:
    if set(entry) != {"reader", "hdf5"} or entry["hdf5"] is not True:
        raise ValueError("unexpected entry")
    if size < len(HDF5_SIGNATURE):
        raise ValueError("size")
    return True

"""Values on their way to the database, and the helpers that need no database.

Everything here mirrors a static helper of the MATLAB class (@CarasLabDB):
normalize_tag / parse_tag / display_tag mirror lab.fn_canonical_tag,
normalize_variable_name mirrors lab.fn_canonical_variable, JsonText is
CarasLabDB.jsonText, file_checksum is CarasLabDB.fileChecksum and
record_event_columns is CarasLabDB.recordEventColumns. Keep them in step.

A value is never formatted into SQL text. `bind` turns it into a placeholder
and a bound parameter, and the text of a statement holds identifiers that
this package supplies itself.
"""

from __future__ import annotations

import datetime
import decimal
import hashlib
import json
import math
import numbers
import os
import re
import uuid
from typing import Any, Callable, Iterable, Sequence

from ._errors import CarasLabDBError

ENTITY_KINDS = ("event", "artifact", "subject", "session", "project")

# The id column of each taggable kind: also the column of that kind in
# lab.tag_assignment / lab.tag_current and in the variable tables. A caller's
# kind can only select one of these five identifiers, never become one.
ENTITY_PK = {
    "event": "event_id",
    "artifact": "artifact_id",
    "subject": "subject_id",
    "session": "session_id",
    "project": "project_id",
}

# The event types that have a detail table ('observation' is an entry made on
# a form; it is here so that supersede_event and the readers can handle one).
EVENT_TYPES = ("birth", "surgery", "recording", "behavior", "husbandry",
               "endpoint", "histology", "analysis", "observation")

_RECORD_EVENT_COLUMNS = {
    "analysis": ("pipeline_id", "pipeline_name", "code_version", "parameters",
                 "environment", "started_at", "finished_at", "status"),
    "recording": ("acquisition_system_code", "probe_id", "modality", "sample_rate_hz",
                  "n_channels", "duration_s", "stimulus_protocol", "hardware_config"),
    "behavior": ("task", "paradigm", "stage", "trials_completed", "performance", "reward"),
    "husbandry": ("measure", "weight_g", "water_ml", "health_status"),
}

# Used with fullmatch: "$" alone also matches before a trailing newline.
_IDENTIFIER_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_UUID_RE = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")
_TAG_NAMESPACE_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_TAG_VALUE_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
_VARIABLE_RE = re.compile(r"^[a-z][a-z0-9_-]*( [a-z0-9_-]+)*$")
# White space in a variable name: the ASCII white space only, as
# lab.fn_canonical_variable folds it. Nothing outside ASCII is folded (the
# database's lower() and \s would follow its collation), so a name with such
# a character is refused, never turned into another.
_WHITESPACE_RE = re.compile("[ \t\n\r\f\v]+")
_ASCII_UPPER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_JSON_NUMBER_RE = re.compile(r"^-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?$")


def invalid(message: str) -> CarasLabDBError:
    return CarasLabDBError("invalidValue", message)


# ---------------------------------------------------------------------------
# "Provided" values
# ---------------------------------------------------------------------------

def is_provided(value: Any) -> bool:
    """Whether a value is to be written (rather than left to the default / NULL).

    None is "not given". So are a float NaN and pandas' NA / NaT, which is
    how a table read from a spreadsheet says the same thing.
    """
    if value is None:
        return False
    if type(value).__name__ in ("NAType", "NaTType"):
        return False
    if isinstance(value, float) and math.isnan(value):
        return False
    if isinstance(value, decimal.Decimal) and value.is_nan():
        return False
    return True


def flag_or(value: Any, default: bool) -> bool:
    """A True / False argument, or DEFAULT when it is not given (is_provided).

    None (or NaN / pandas NA) for a flag whose default is True must not mean
    False: carry_inputs=None would drop a correction's input edges and
    latest_per_file=None read the whole scan log. The R client's flag_or is
    the same rule for NULL and NA.
    """
    if not is_provided(value):
        return default
    return bool(plain(value))


def plain(value: Any) -> Any:
    """A numpy or pandas scalar as the Python value it holds; anything else as it is."""
    if isinstance(value, (str, bytes, bool, int, float, decimal.Decimal,
                          datetime.datetime, datetime.date, dict, list, tuple)):
        if hasattr(value, "to_pydatetime"):      # pandas.Timestamp is a datetime
            return value.to_pydatetime()
        return value
    item = getattr(value, "item", None)          # numpy scalars
    if callable(item) and getattr(value, "shape", None) == ():
        held = item()
        if getattr(getattr(value, "dtype", None), "kind", "") in ("M", "m") \
                and isinstance(held, int):
            # numpy gives a datetime64 / timedelta64 finer than microseconds
            # (pandas' datetime64[ns]) as a bare count of its units, which
            # would be written as a number. A datetime64 names no zone either.
            if value.dtype.kind == "M":
                raise CarasLabDBError(
                    "unzonedTime",
                    f"A numpy {value.dtype} has no time zone. Give a datetime with its "
                    "zone, e.g. pandas.Timestamp(value).tz_localize('America/New_York') "
                    "for a time read in that zone.")
            raise invalid(f"A numpy {value.dtype} cannot be written to the database.")
        return held
    return value


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------

def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def _json_loads(text: str) -> Any:
    return json.loads(text, parse_constant=_refuse_constant)


def json_encode(value: Any) -> str:
    """JSON text of a Python value, with every number's digits kept.

    A float is written as the shortest decimal that reads back as the same
    double, and a whole one as that whole number (72.0 as 72, as
    exact_number sends it to a column and as the MATLAB class and the R
    client write it), a decimal.Decimal with the digits it has, a datetime or date as
    ISO 8601 text and a uuid as its text. NaN and infinities are refused:
    they are not JSON, and jsonb would reject them. A datetime must name its
    zone and is written with its offset; one without is refused
    ("unzonedTime"), as everywhere else in this client.
    """
    value = plain(value)
    if value is None:
        return "null"
    if isinstance(value, JsonText):
        return value.text
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, numbers.Integral):
        return str(int(value))
    if isinstance(value, decimal.Decimal):
        text = str(value)
        if not value.is_finite() or not _JSON_NUMBER_RE.fullmatch(text):
            raise CarasLabDBError("invalidJson", f"{text} cannot be written as a JSON number.")
        return text
    if isinstance(value, numbers.Real):
        number = float(value)
        if not math.isfinite(number):
            raise CarasLabDBError(
                "invalidJson", "NaN and infinite numbers cannot be written as JSON.")
        return str(exact_number(number))
    if isinstance(value, datetime.datetime):
        return json.dumps(zoned(value, "A date-time in a JSON value").isoformat())
    if isinstance(value, datetime.date):
        return json.dumps(value.isoformat())
    if isinstance(value, uuid.UUID):
        return json.dumps(str(value))
    if isinstance(value, dict):
        members = []
        for key, member in value.items():
            if not isinstance(key, str):
                raise CarasLabDBError(
                    "invalidJson", f"A JSON object's keys are text, not {type(key).__name__}.")
            members.append(json.dumps(key, ensure_ascii=False) + ": " + json_encode(member))
        return "{" + ", ".join(members) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(json_encode(v) for v in value) + "]"
    tolist = getattr(value, "tolist", None)      # numpy arrays
    if callable(tolist):
        if getattr(getattr(value, "dtype", None), "kind", "") in ("M", "m"):
            # tolist() gives datetime64[ns] as bare numbers; each element
            # goes through plain(), which refuses what has no zone.
            return "[" + ", ".join(json_encode(v) for v in value) + "]"
        return json_encode(tolist())
    raise CarasLabDBError(
        "invalidJson", f"A {type(value).__name__} cannot be written as JSON.")


class JsonText:
    """JSON text for a jsonb value, sent to PostgreSQL as written.

        params = JsonText('{"Th": [9, 3], "fs": 30000.0}')

    A dict or list given for a jsonb value is encoded by this package; a
    JsonText holds the text itself, so a document read from a file reaches
    the database character for character. (jsonb itself drops insignificant
    white space, orders an object's keys and keeps the last of duplicate
    keys.) The text must parse as JSON (CarasLabDBError "invalidJson").
    """

    __slots__ = ("text",)

    def __init__(self, text: str):
        if not isinstance(text, str) or not text.strip():
            raise CarasLabDBError("invalidJson", "JSON text is missing or blank.")
        try:
            _json_loads(text)
        except ValueError as exc:
            raise CarasLabDBError("invalidJson", f"The text is not valid JSON: {exc}") from None
        self.text = text

    def is_object(self) -> bool:
        """True if the text is a JSON object ({...})."""
        return isinstance(_json_loads(self.text), dict)

    def with_member(self, name: str, value: str | Sequence[str], *, array: bool = False) -> JsonText:
        """The object with member NAME = VALUE added at the front.

        VALUE is a string, sent as a JSON string, or with array=True a
        sequence of strings sent as a JSON array. Only the text is edited:
        the member goes in after the opening brace and the rest is kept
        character for character. The text must be an object that does not
        have the member already.
        """
        if not _IDENTIFIER_RE.fullmatch(name):
            raise invalid(f"A member name must be a lower-case identifier, not '{name}'.")
        if array:
            if isinstance(value, str) or not all(isinstance(v, str) for v in value):
                raise invalid(f"Member {name} takes a list of strings with array=True.")
            value_text = json.dumps(list(value), ensure_ascii=False)
        else:
            if not isinstance(value, str):
                raise invalid(f"Member {name} takes one string; pass array=True for a list.")
            value_text = json.dumps(value, ensure_ascii=False)
        text = self.text.strip()
        decoded = _json_loads(text)
        if not isinstance(decoded, dict):
            raise CarasLabDBError(
                "invalidJson", f"Member {name} can only be added to a JSON object.")
        if name in decoded:
            raise CarasLabDBError(
                "invalidJson", f"The JSON object already has a member {name}.")
        member = json.dumps(name) + ":" + value_text
        rest = text[1:]                           # everything after the "{"
        return JsonText("{" + member + ("" if not decoded else ",") + rest)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, JsonText) and other.text == self.text

    def __hash__(self) -> int:
        return hash(("JsonText", self.text))

    def __repr__(self) -> str:
        return f"JsonText({self.text!r})"


def json_text(text: str) -> JsonText:
    """JSON text for a jsonb value, sent as written. See JsonText."""
    return JsonText(text)


# ---------------------------------------------------------------------------
# Binding
# ---------------------------------------------------------------------------

class Text:
    """A value read from the database as text, to be written back as that text.

    Used by the corrections: a column carried forward is read as the text
    PostgreSQL prints for it and bound as a parameter of unknown type, which
    PostgreSQL casts into the column's type, so it never passes through a
    Python float or datetime.
    """

    __slots__ = ("text",)

    def __init__(self, text: str):
        self.text = text


def bind(value: Any, what: str = "value") -> tuple[str, list]:
    """The SQL placeholder and bound parameter(s) for one value.

    Returns ("NULL", []) for a value that is not provided, otherwise a
    placeholder -- with a cast where PostgreSQL could not tell the type --
    and the one parameter to bind.
    """
    value = plain(value)
    if not is_provided(value):
        return "NULL", []
    if isinstance(value, Text):
        return "%s", [value.text]
    if isinstance(value, JsonText):
        return "%s::jsonb", [value.text]
    if isinstance(value, (dict, list, tuple)):
        return "%s::jsonb", [json_encode(value)]
    if isinstance(value, bool):
        return "%s", [value]
    if isinstance(value, numbers.Integral):
        return "%s", [int(value)]
    if isinstance(value, decimal.Decimal):
        if not value.is_finite():
            raise CarasLabDBError(
                "nonFiniteValue", f"Cannot write a non-finite number ({value}) as {what}.")
        return "%s", [value]
    if isinstance(value, numbers.Real):
        number = float(value)
        if not math.isfinite(number):
            raise CarasLabDBError(
                "nonFiniteValue", f"Cannot write a non-finite number ({number}) as {what}.")
        return "%s", [exact_number(number)]
    if isinstance(value, datetime.datetime):
        return "%s", [zoned(value, what)]
    if isinstance(value, datetime.date):
        return "%s", [value]
    if isinstance(value, uuid.UUID):
        return "%s", [str(value)]
    if isinstance(value, str):
        return "%s", [value]
    raise invalid(f"{what} is a {type(value).__name__}, which this client cannot write.")


def exact_number(number: float) -> int | decimal.Decimal:
    """A finite float as the number PostgreSQL is to store, digit for digit.

    The shortest decimal that reads back as the same double, sent as
    numeric: 71.9 is stored as 71.9, in a numeric column as in float8. A
    float that is a whole number is sent as that whole number (72.0 as 72,
    as the MATLAB class and the R client send it): a float has no trailing
    zeros to keep, and a column read from a spreadsheet is float as soon as
    one cell is empty. That holds at any size: 2.0**53 is 9007199254740992,
    never 9007199254740992.0, and 1e22 the whole number its shortest
    decimal 1e+22 names. A decimal.Decimal is never passed through here; it
    keeps the digits it has.
    """
    shortest = decimal.Decimal(repr(number))
    if number == math.floor(number):
        # repr writes a whole float below 1e16 with ".0", which a numeric
        # would keep as a decimal place; the value is the same.
        return int(shortest)
    return shortest


# Columns that hold an instant, by the schema's naming rule: every column
# whose name ends in "_at" is a timestamptz.
def is_time_column(name: str) -> bool:
    return name.endswith("_at")


# Columns that hold a whole number and can be named by a caller (an
# override, a record_event detail or output). PostgreSQL would round a
# fraction sent to one of them without a word.
WHOLE_NUMBER_COLUMNS = frozenset(
    {"n_channels", "trials_completed", "form_version", "size_bytes", "storage_root_id"})


def column_value(name: str, value: Any, what: str) -> Any:
    """A value a caller gave for a column by its name, held to the column's kind.

    The named arguments of the add_* methods are checked one by one; this is
    the same check where the column arrives as a key (overrides of a
    correction, record_event's detail and outputs). An instant must be a
    datetime with its zone -- text would be read in whatever zone the
    session has -- and a whole-number column takes a whole number.
    """
    if isinstance(value, Text) or not is_provided(plain(value)):
        return value
    if is_time_column(name):
        return zoned(value, f"{what}.{name}")
    if name in WHOLE_NUMBER_COLUMNS:
        return as_integer(value, f"{what}.{name}")
    return value


def zoned(value: Any, what: str) -> datetime.datetime:
    """A datetime that names its time zone, or CarasLabDBError "unzonedTime".

    A datetime without a zone does not say which instant it means: read as
    the computer's zone it is wrong whenever it was made in another
    (datetime.utcnow()), and a timestamp stored an hour or five off cannot
    be told from a right one afterwards. So it is refused rather than guessed.
    """
    value = plain(value)
    if not isinstance(value, datetime.datetime):
        raise invalid(f"{what} must be a datetime, not a {type(value).__name__}.")
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise CarasLabDBError(
            "unzonedTime",
            f"{what} has no time zone. Give the zone it was read in, e.g. "
            "datetime.now().astimezone() or "
            "datetime(2026, 7, 2, 10, 0, tzinfo=zoneinfo.ZoneInfo('America/New_York')).")
    return value


def as_time(value: Any, what: str) -> datetime.datetime | None:
    """An instant for a timestamptz argument: None when not given, else a zoned datetime."""
    return zoned(value, what) if is_provided(plain(value)) else None


def as_date(value: Any, what: str) -> datetime.date | None:
    """A calendar date for a date column: a date, a datetime's date part, or ISO text."""
    value = plain(value)
    if not is_provided(value):
        return None
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if isinstance(value, str):
        try:
            return datetime.date.fromisoformat(value.strip())
        except ValueError:
            pass
    raise invalid(f"{what} must be a date (datetime.date, or text written YYYY-MM-DD).")


def as_text(value: Any, what: str) -> str | None:
    """A text argument: None when not given, otherwise the string (a uuid as its text)."""
    value = plain(value)
    if not is_provided(value):
        return None
    if isinstance(value, uuid.UUID):
        return str(value)
    if not isinstance(value, str):
        raise invalid(f"{what} must be text, not a {type(value).__name__}.")
    return value


def as_integer(value: Any, what: str, *, minimum: int | None = None) -> int | None:
    """A whole-number argument: None when not given; a float must be whole."""
    value = plain(value)
    if not is_provided(value):
        return None
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise invalid(f"{what} must be a whole number, not a {type(value).__name__}.")
    if isinstance(value, numbers.Integral):
        number = int(value)
    else:
        if not math.isfinite(value) or float(value) != math.floor(value):
            raise invalid(f"{what} must be a whole number (got {value}).")
        number = int(value)
    if minimum is not None and number < minimum:
        raise invalid(f"{what} must be at least {minimum} (got {number}).")
    return number


def as_number(value: Any, what: str) -> Any:
    """A numeric argument: None when not given, otherwise the finite number as given."""
    value = plain(value)
    if not is_provided(value):
        return None
    if isinstance(value, bool) or not isinstance(value, (numbers.Real, decimal.Decimal)):
        raise invalid(f"{what} must be a number, not a {type(value).__name__}.")
    finite = value.is_finite() if isinstance(value, decimal.Decimal) else math.isfinite(value)
    if not finite:
        raise CarasLabDBError(
            "nonFiniteValue", f"Cannot write a non-finite number ({value}) as {what}.")
    return value


def as_bool(value: Any, what: str) -> bool | None:
    value = plain(value)
    if not is_provided(value):
        return None
    if not isinstance(value, bool):
        raise invalid(f"{what} must be True or False, not a {type(value).__name__}.")
    return value


def check_member(value: Any, allowed: Sequence[str], what: str) -> None:
    """Refuse a provided VALUE that is not one of ALLOWED."""
    if is_provided(value) and value not in allowed:
        raise invalid(f"{what} must be one of: {', '.join(allowed)} (got '{value}').")


def check_uuid(value: Any, what: str) -> str | None:
    """A caller-minted id, checked to be a uuid and lower-cased; None when not given."""
    value = plain(value)
    if not is_provided(value):
        return None
    if isinstance(value, uuid.UUID):
        return str(value)
    if not isinstance(value, str) or not _UUID_RE.fullmatch(value):
        raise invalid(
            f"{what} must be a uuid (8-4-4-4-12 hexadecimal digits), not '{value}'.")
    return value.lower()


def check_identifier(name: Any, what: str) -> str:
    """A column name that is safe to put into a statement, or an error."""
    if not isinstance(name, str) or not _IDENTIFIER_RE.fullmatch(name):
        raise invalid(f"{what} must be a database column name, not {name!r}.")
    return name


def check_kind(kind: Any) -> str:
    """One of the five kinds of row that carry tags and variables."""
    if kind not in ENTITY_PK:
        shown = "<missing>" if kind is None else kind
        raise CarasLabDBError(
            "unknownEntityKind",
            f"Entity kind '{shown}' is not one of: {', '.join(ENTITY_KINDS)}.")
    return kind


def detail_table(event_type: Any) -> str:
    """The detail table of an event type, from the fixed list of nine."""
    if event_type not in EVENT_TYPES:
        raise CarasLabDBError(
            "unknownEventType",
            f"Event type '{event_type}' has no detail table "
            f"(expected one of: {', '.join(EVENT_TYPES)}).")
    return event_type + "_event"


def as_list(value: Any) -> list:
    """A string or a sequence of strings as a list; None as the empty list."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return list(value)


# ---------------------------------------------------------------------------
# Tags and variable names
# ---------------------------------------------------------------------------

def parse_tag(tag: str, *, allow_wildcard: bool = False) -> tuple[str, str]:
    """Split a tag into (namespace, value), after normalizing it.

        parse_tag("Stage:Raw")        -> ("stage", "raw")
        parse_tag("auditory_cortex")  -> ("tag", "auditory_cortex")

    Mirrors lab.fn_canonical_tag: lower case, surrounding spaces removed, a
    tag with no colon placed in the reserved 'tag' namespace. Nothing else is
    rewritten: a namespace that does not match ^[a-z][a-z0-9_]{0,31}$ or a
    value that does not match ^[a-z0-9][a-z0-9_.-]{0,63}$ raises
    CarasLabDBError "invalidTag". allow_wildcard=True also accepts the value
    '*' ("any tag of the namespace"), which only tag filters understand.
    """
    if not isinstance(tag, str):
        raise CarasLabDBError("invalidTag", "A tag is required (got <missing>).")
    text = tag.strip(" ").lower()               # btrim() strips spaces only
    if ":" in text:
        namespace, value = text.split(":", 1)
    else:
        namespace, value = "tag", text
    if not _TAG_NAMESPACE_RE.fullmatch(namespace):
        raise CarasLabDBError(
            "invalidTag",
            f"Invalid tag '{tag}': the namespace '{namespace}' must be a lower-case letter "
            "followed by at most 31 of a-z, 0-9 and _.")
    if not (allow_wildcard and value == "*") and not _TAG_VALUE_RE.fullmatch(value):
        raise CarasLabDBError(
            "invalidTag",
            f"Invalid tag '{tag}': the value '{value}' must start with a-z or 0-9 and "
            "have at most 64 characters of a-z, 0-9, _, . and -.")
    return namespace, value


def normalize_tag(tag: str, *, allow_wildcard: bool = False) -> str:
    """Canonical spelling of a tag, validated locally.

        normalize_tag(" Stage:Raw ")      -> "stage:raw"
        normalize_tag("Auditory_Cortex")  -> "tag:auditory_cortex"
    """
    namespace, value = parse_tag(tag, allow_wildcard=allow_wildcard)
    return namespace + ":" + value


def display_tag(tag: str) -> str:
    """A tag as people write it: a bare tag shows without 'tag:'."""
    return tag[4:] if tag.startswith("tag:") else tag


def tag_tokens(tokens: Any) -> list[str]:
    """Tag-filter tokens as a validated, canonical list; blank ones dropped."""
    out = []
    for token in as_list(tokens):
        if token is None or (isinstance(token, str) and not token.strip(" ")):
            continue
        out.append(normalize_tag(token, allow_wildcard=True))
    return out


def applies_to(kinds: Any) -> list[str]:
    """A validated applies_to list: the five known words only, in a fixed order."""
    given = as_list(kinds)
    if not given or any(k not in ENTITY_KINDS for k in given):
        raise invalid(f"applies_to must be a non-empty list of: {', '.join(ENTITY_KINDS)}.")
    return [k for k in ENTITY_KINDS if k in given]


def normalize_variable_name(name: str) -> str:
    """Canonical spelling of a variable name, validated locally.

        normalize_variable_name(" Probe   Depth ")  -> "probe depth"

    Mirrors lab.fn_canonical_variable: the ASCII letters A-Z in lower case,
    every run of ASCII white space (space, tab, LF, CR, FF, VT) reduced to one
    space, the spaces at either end removed. Nothing outside ASCII is folded:
    a no-break space or an accented letter is refused, never replaced. A
    name that then is not words of the ASCII letters a-z, 0-9, _ and -
    separated by single spaces and starting with a letter, or is longer than
    63 characters, raises CarasLabDBError "invalidVariableName".
    """
    if not isinstance(name, str):
        raise CarasLabDBError(
            "invalidVariableName", "A variable name is required (got <missing>).")
    text = _WHITESPACE_RE.sub(" ", name.translate(_ASCII_UPPER)).strip(" ")
    if len(text) > 63 or not text.isascii() or not _VARIABLE_RE.fullmatch(text):
        raise CarasLabDBError(
            "invalidVariableName",
            f"Invalid variable name '{name}': use words of the ASCII letters a-z, 0-9, _ and "
            "-, separated by single spaces and starting with a letter, at most 63 characters "
            "(for example 'probe depth').")
    return text


def record_event_columns(event_type: str) -> tuple[str, ...]:
    """The detail columns record_event may write for an event type."""
    if event_type not in _RECORD_EVENT_COLUMNS:
        raise invalid(
            "event_type must be one of: " + ", ".join(_RECORD_EVENT_COLUMNS)
            + f" (got '{event_type}').")
    return _RECORD_EVENT_COLUMNS[event_type]


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

def file_checksum(file_path: str | os.PathLike, *, algo: str = "sha256",
                  progress: Callable[[int], None] | None = None) -> str:
    """Checksum of a file's contents as lower-case hex.

        file_checksum("/mnt/data/G-0421/raw.dat")             # SHA-256, 64 characters
        file_checksum("/mnt/data/G-0421/raw.dat", algo="md5")  # 32 characters

    Reads the file 8 MiB at a time, so a recording of any size fits in
    memory. progress, when given, is called as progress(bytes_read) after
    each chunk; an error it raises stops the reading and reaches the caller.
    """
    if algo not in ("sha256", "md5"):
        raise invalid(f"algo must be one of: sha256, md5 (got '{algo}').")
    if not os.path.isfile(file_path):
        raise CarasLabDBError("fileNotFound", f"No file at {file_path}.")
    digester = hashlib.new(algo)
    read = 0
    with open(file_path, "rb") as handle:
        while True:
            chunk = handle.read(8 * 2**20)
            if not chunk:
                break
            digester.update(chunk)
            read += len(chunk)
            if progress is not None:
                progress(read)
    return digester.hexdigest()


def relative_to_root(file_path: str | os.PathLike, root_path: str | os.PathLike) -> tuple[str, str]:
    """(absolute file path, path relative to ROOT_PATH with forward slashes).

    ROOT_PATH is where a storage root is mounted on this computer. On Windows
    the comparison ignores letter case and both paths are taken as they are
    on disk, not as typed. A file that is not under the root raises
    CarasLabDBError "fileNotUnderRoot".
    """
    windows = os.name == "nt"
    resolve: Callable[[Any], str] = os.path.realpath if windows else os.path.abspath
    if not os.path.isfile(file_path):
        raise CarasLabDBError("fileNotFound", f"No file at {file_path}.")
    if not os.path.isdir(root_path):
        raise CarasLabDBError(
            "rootNotFound", f"root_path {root_path} is not a folder on this computer.")
    file_abs = resolve(file_path)
    root_abs = resolve(root_path).rstrip(os.sep)
    prefix = root_abs + os.sep
    if not os.path.normcase(file_abs).startswith(os.path.normcase(prefix)):
        raise CarasLabDBError(
            "fileNotUnderRoot",
            f"{file_abs} is not under root_path {root_abs}, so it has no path relative "
            "to that storage root.")
    relative = file_abs[len(prefix):]
    if windows:
        relative = relative.replace("\\", "/")
    return file_abs, relative


def unique_in_order(values: Iterable) -> list:
    seen = set()
    out = []
    for value in values:
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out

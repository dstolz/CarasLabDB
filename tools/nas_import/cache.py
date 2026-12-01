"""A cache of file header results, so registered files are not opened on every scan.

An optimisation: a missing, unreadable or malformed cache file loads as an
empty cache, an entry that is malformed or carries an old reader tag is
ignored, and every file not in the cache is read exactly as without one.

What it does assume: an entry is trusted for the key it was stored under --
(root, path, size, mtime_ns) -- and for nothing else. A file whose bytes
changed while its size and modification time did not would be answered from
the cache; that is the same assumption under which registered files are not
read again at all. The database side therefore passes only the entries of
files whose registration is confirmed (``HeaderCache.restricted_to``).

Key: ``(root, path, size, mtime_ns)`` -- the storage root's name, the path
under it, and the size and ``st_mtime_ns`` as listed. A file whose size or
mtime differs from the cached key is simply another key (a miss).

Entry: a JSON object with a ``reader`` tag and either the reader's result or
a content problem that depends only on the bytes:

* ``{"reader": "mat5/2", "variables": [[name, class, dims or null, compressed], ...]}``
* ``{"reader": "rhd/2", "header": {... whole numbers ..., "sample_rate": "num/den"}}``
* ``{"reader": "ts/1", "packets": n}``
* ``{"reader": "rhdinfo/1", "header": {...}, "amplifier_names": [text, ...]}`` (an
  ``info.rhd``)
* ``{"reader": "oebin/1", "streams": [[folder, "num/den", channels], ...]}``
* ``{"reader": "oecontinuous/1", "sample_rate": "num/den", "records": n}``
* ``{"reader": "nwb/1", "hdf5": true}``
* ``{"reader": <tag>, "problem": [reason_code, sentence]}``

An entry is used only if every value is one a fresh read of a file of the
key's size could give (exact key set, the reader's own bounds and
arithmetic, a problem code that reader can raise); anything else -- a
hostile or damaged entry included -- is a miss and the file is read.

No floats anywhere. Transient outcomes (``unreadable_file``,
``changed_during_scan``) are never entries, nor is the "bad file" problem of a
file the reader failed on unforeseen (:meth:`HeaderReader.read`). The tags are the module
constants ``mat5.READER``, ``rhd.READER``, ``rhd.INFO_READER``,
``content.TS_READER`` and ``openephys.OEBIN_READER`` / ``CONTINUOUS_READER`` /
``NWB_READER``; each
must be raised whenever its reader's result for the same bytes could change,
and an entry whose tag is not the current one is treated as absent.

``HeaderReader`` is what the layouts read through: it consults a read-only
mapping (a :class:`HeaderCache`, ``HeaderCache.restricted_to(keys)`` or any
dict), opens the file only on a miss, and collects the fresh entries in
``fresh`` for :attr:`.model.Interpretation.headers`.
"""

from __future__ import annotations

import json
import os
import struct
import tempfile
import zlib
from collections.abc import Iterable, Iterator, Mapping

from . import content, mat5, openephys, rhd
from .content import ContentProblem
from .model import ListedFile

FORMAT = "caraslabdb-nas-header-cache/1"

Key = tuple  # (root: str, path: str, size: int, mtime_ns: int)

def _ts_from_entry(entry: dict, size: int) -> int:
    if set(entry) != {"reader", "packets"}:
        raise ValueError("unexpected keys")
    n = entry["packets"]
    if type(n) is not int or n != min(content.TS_PACKETS_CHECKED, size // content.TS_PACKET) or n < 1:
        raise ValueError("packets")
    return n


_KINDS = {
    "mat5": (lambda: mat5.READER, lambda fh, size: mat5.to_entry(mat5.read_variables(fh, size)),
             mat5.from_entry),
    "rhd": (lambda: rhd.READER, lambda fh, size: rhd.to_entry(rhd.read_header(fh, size)),
            rhd.from_entry),
    "ts": (lambda: content.TS_READER,
           lambda fh, size: {"reader": content.TS_READER,
                             "packets": content.check_mpeg_ts(fh, size)},
           _ts_from_entry),
    "rhdinfo": (lambda: rhd.INFO_READER,
                lambda fh, size: rhd.to_info_entry(rhd.read_info(fh, size)),
                rhd.from_info_entry),
    "oebin": (lambda: openephys.OEBIN_READER,
              lambda fh, size: openephys.oebin_to_entry(openephys.read_oebin(fh, size)),
              openephys.oebin_from_entry),
    "oecontinuous": (lambda: openephys.CONTINUOUS_READER,
                     lambda fh, size: openephys.continuous_to_entry(
                         openephys.read_continuous(fh, size)),
                     openephys.continuous_from_entry),
    "nwb": (lambda: openephys.NWB_READER,
            lambda fh, size: openephys.nwb_to_entry(openephys.check_nwb(fh, size)),
            openephys.nwb_from_entry),
}

# The problem codes each reader can raise from the bytes alone.
_PROBLEMS = {
    "mat5": frozenset({"mat_v73", "mat_not_mat5", "mat_truncated", "mat_corrupt",
                       "mat_big_endian"}),
    "rhd": frozenset({"rhd_bad_magic", "rhd_truncated", "rhd_bad_header", "rhd_partial_block",
                      "rhd_unknown_version"}),
    "ts": frozenset({"video_not_mpeg_ts"}),
    "rhdinfo": frozenset({"rhd_bad_magic", "rhd_truncated", "rhd_bad_header",
                          "rhd_partial_block", "rhd_unknown_version"}),
    "oebin": frozenset({"openephys_oebin_bad"}),
    "oecontinuous": frozenset({"openephys_continuous_bad", "openephys_partial_record"}),
    "nwb": frozenset({"openephys_nwb_not_hdf5"}),
}

# The "bad file" code of each reader, for a file that made it raise something other
# than a ContentProblem (see HeaderReader.read).
_BAD_FILE = {"mat5": "mat_corrupt", "rhd": "rhd_bad_header", "ts": "video_not_mpeg_ts",
             "rhdinfo": "rhd_bad_header", "oebin": "openephys_oebin_bad",
             "oecontinuous": "openephys_continuous_bad", "nwb": "openephys_nwb_not_hdf5"}

# What a reader may raise on a hostile or damaged file that it did not foresee: the
# errors bytes can provoke in parsing and arithmetic (decimal.InvalidOperation is an
# ArithmeticError, struct.error and zlib.error are their own classes). Not OSError,
# which open_listed already turns into the transient ``unreadable_file``; never
# KeyboardInterrupt or SystemExit (not Exceptions).
_UNFORESEEN = (ArithmeticError, ValueError, LookupError, TypeError, RecursionError,
               MemoryError, EOFError, struct.error, zlib.error)


def file_key(root: str, f: ListedFile) -> Key:
    """The cache key of listed file F on storage root ROOT."""
    return (root, f.path, f.size, f.mtime_ns)


def _valid_key(key) -> bool:
    return (isinstance(key, tuple) and len(key) == 4 and isinstance(key[0], str)
            and isinstance(key[1], str) and type(key[2]) is int and type(key[3]) is int)


class HeaderCache(Mapping):
    """Header entries by key; load/save to a JSON file. An optimisation only."""

    def __init__(self, entries: Mapping | None = None):
        self._d: dict = {}
        for k, v in (entries or {}).items():
            self.put(k, v)

    def __getitem__(self, key):
        return self._d[key]

    def __iter__(self) -> Iterator:
        return iter(self._d)

    def __len__(self) -> int:
        return len(self._d)

    def get(self, key, default=None):
        return self._d.get(key, default)

    def put(self, key, entry: dict) -> None:
        """Store ENTRY under KEY; ValueError for a bad key or an entry without a reader tag."""
        key = tuple(key)
        if not _valid_key(key) or not isinstance(entry, dict) or not isinstance(entry.get("reader"), str):
            raise ValueError("a malformed cache key or entry")
        self._d[key] = entry

    def restricted_to(self, keys: Iterable) -> dict:
        """A mapping holding only those of KEYS that are in the cache."""
        return {tuple(k): self._d[tuple(k)] for k in keys if tuple(k) in self._d}

    @classmethod
    def load(cls, path: str) -> HeaderCache:
        """Read the cache at PATH; empty (never an error) when missing, unreadable or malformed."""
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict) or data.get("format") != FORMAT:
                return cls()
            out = cls()
            for row in data["entries"]:
                if not isinstance(row, list) or len(row) != 5:
                    return cls()
                out.put(tuple(row[:4]), row[4])
            return out
        except Exception:      # anything at all, RecursionError and MemoryError included
            return cls()

    def save(self, path: str) -> None:
        """Write the cache to PATH atomically (temp file in the same folder, fsync, os.replace)."""
        rows = [list(k) + [self._d[k]] for k in sorted(self._d)]
        text = json.dumps({"format": FORMAT, "entries": rows}, ensure_ascii=True,
                          sort_keys=True, separators=(",", ":"))
        folder = os.path.dirname(os.path.abspath(path))
        fd, tmp = tempfile.mkstemp(prefix=".header-cache-", suffix=".tmp", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


SENTENCE_MAX = 4096         # characters of a problem's sentence (a file's text may be quoted)


def _bounded(sentence: str) -> str:
    """SENTENCE, cut to SENTENCE_MAX characters (a hostile file can make it any length)."""
    if len(sentence) <= SENTENCE_MAX:
        return sentence
    return sentence[:SENTENCE_MAX - 3] + "..."


def _check_no_float(v) -> None:
    if isinstance(v, float):
        raise TypeError("a float in a cache entry")
    if isinstance(v, dict):
        for x in v.values():
            _check_no_float(x)
    elif isinstance(v, (list, tuple)):
        for x in v:
            _check_no_float(x)


class _CountingFile:
    """A read-only file wrapper that counts the bytes read through it."""

    def __init__(self, fh, reader: "HeaderReader"):
        self._fh = fh
        self._reader = reader

    def read(self, n: int = -1) -> bytes:
        data = self._fh.read(n)
        self._reader._count("bytes_read", len(data))
        return data

    def seek(self, *a):
        return self._fh.seek(*a)

    def tell(self):
        return self._fh.tell()


class HeaderReader:
    """Reads file headers for the layouts, through an optional read-only cache.

    STATS, when given, counts the reads: a dict gets the keys
    ``files_opened`` and ``bytes_read`` (created at 0 when missing) increased;
    any other object gets attributes of those names increased. A file is
    counted when it was opened, whatever the reader then made of it.
    """

    def __init__(self, root: str, root_path: str, cache: Mapping | None = None, stats=None):
        self.root = root
        self.root_path = root_path
        self.cache = cache
        self.stats = stats
        self.fresh: dict = {}

    def _count(self, name: str, n: int) -> None:
        if self.stats is None:
            return
        if isinstance(self.stats, dict):
            self.stats[name] = self.stats.get(name, 0) + n
        else:
            setattr(self.stats, name, getattr(self.stats, name, 0) + n)

    def read(self, f: ListedFile, kind: str):
        """The decoded result of reader KIND (``mat5`` | ``rhd`` | ``rhdinfo`` | ``ts`` |
        ``oebin`` | ``oecontinuous`` | ``nwb``) for file F.

        Raises ContentProblem for a content problem, cached or fresh. A file that
        makes the reader raise anything else it may (``_UNFORESEEN``: a number too
        large to convert, a recursion, ...) is a content problem too, with the
        reader's "bad file" code and what was raised: the file is held, never the
        directory's run failed. Such a problem is not kept in ``fresh`` (so never
        in the cache file): a reader that learns to read the file reads it again.
        """
        tag_fn, read_fn, decode = _KINDS[kind]
        tag = tag_fn()
        key = file_key(self.root, f)
        if self.cache is not None:
            try:
                entry = self.cache.get(key)
            except Exception:
                entry = None
            if isinstance(entry, dict) and entry.get("reader") == tag:
                try:
                    return self._decode(entry, decode, kind, f.size)
                except ContentProblem:
                    raise
                except Exception:
                    pass                                   # a malformed entry: read the file
        try:
            with content.open_listed(self.root_path, f) as fh:
                self._count("files_opened", 1)
                entry = read_fn(_CountingFile(fh, self), f.size)
            _check_no_float(entry)
            result = decode(entry, f.size)
        except ContentProblem as exc:
            if exc.code in content.TRANSIENT:
                raise
            entry = {"reader": tag, "problem": [exc.code, _bounded(exc.sentence)]}
            self.fresh[key] = entry
            return self._decode(entry, decode, kind, f.size)
        except _UNFORESEEN as exc:
            said = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
            raise ContentProblem(_BAD_FILE[kind], _bounded(
                "the reader failed on this file (%s%s); held until a reader can read it"
                % (type(exc).__name__, ": " + said if said else ""))) from None
        self.fresh[key] = entry
        return result

    @staticmethod
    def _decode(entry: dict, decode, kind: str, size: int):
        if "problem" in entry:
            if set(entry) != {"reader", "problem"}:
                raise ValueError("unexpected keys")
            problem = entry["problem"]
            if not isinstance(problem, list) or len(problem) != 2:
                raise ValueError("a malformed problem entry")
            code, sentence = problem
            if (not isinstance(code, str) or not isinstance(sentence, str)
                    or code not in _PROBLEMS[kind] or len(sentence) > SENTENCE_MAX):
                raise ValueError("a malformed problem entry")
            raise ContentProblem(code, sentence)
        return decode(entry, size)

"""Helpers shared by the layouts."""

from __future__ import annotations

from ..ids import mtime_text
from ..model import GroupFile, HeldItem, ListedFile, Listing, ReportedItem
from ..names import shown

# The characters Windows does not allow in a name; lab's path CHECKs refuse them,
# every character outside printable ASCII (space to '~'), and a name that ends
# in a period or a space (on the stored path: ``[. ](/|$)``).
WINDOWS_RESERVED = '<>:"|?*'

# What lab.scan_file.mtime_ns (a bigint, nanoseconds since 1970) can hold:
# 1677-09-21 to 2262-04-11. A file system can say more (a damaged or zero
# Windows timestamp is the year 1601).
MTIME_MIN, MTIME_MAX = -(2 ** 63), 2 ** 63 - 1


def unstorable_mtime(mtime_ns: int | None) -> str | None:
    """Why the modification time MTIME_NS cannot be stored; None when it can."""
    if mtime_ns is None or MTIME_MIN <= mtime_ns <= MTIME_MAX:
        return None
    return ("the file's modification time, %d ns since 1970, is outside the years 1677 to 2262 "
            "that the database can hold; set the file's time on the NAS" % mtime_ns)


def unstorable_reason(path: str) -> str | None:
    """Why PATH cannot be stored as a relative_path, checking EVERY component; or None.

    A component that is not UTF-8 text, holds a backslash or a control
    character, has white space at either end (``SUBJ-ID-1255 ``), ends in a
    period (``REV-1.``, which Windows opens as ``REV-1``: one folder under
    two spellings), holds a
    character outside printable ASCII (``café``) or one Windows does not
    allow in a name (``< > : " | ? *``) makes the whole path unstorable: the
    database would refuse it or store another spelling. Nothing is rewritten;
    the file is renamed on the NAS.
    """
    for part in path.split("/"):
        try:
            part.encode("utf-8")
        except UnicodeEncodeError:
            return "'%s' is not valid UTF-8 text" % shown(part)
        if "\\" in part:
            return "%r holds a backslash" % part
        if part != part.strip():
            return "%r has white space at an end" % part
        if part.endswith("."):
            return ("%r ends in a period, which Windows drops from a name (it would be "
                    "the same file or folder as %r)" % (part, part.rstrip(". ")))
        if any(ord(c) < 32 or ord(c) == 127 for c in part):
            return "%r holds a control character" % part
        outside = sorted({c for c in part if ord(c) > 126})
        if outside:
            return "%r holds %s, outside printable ASCII" % (
                part, ", ".join("U+%04X" % ord(c) for c in outside))
        reserved = [c for c in WINDOWS_RESERVED if c in part]
        if reserved:
            return "%r holds %s, which Windows does not allow in a name" % (
                part, " ".join(reserved))
    return None


def split_listing(listing: Listing) -> tuple[list[ListedFile], list[HeldItem]]:
    """The listing's storable regular files, and its odd entries as held items.

    Odd entries: symbolic links (``symbolic_link``), special entries
    (``not_a_regular_file``), files whose path has an unstorable
    component (``path_not_storable``) and files whose modification time the
    database cannot hold (``mtime_not_storable``). A layout places each odd entry in the
    group it would belong to (which holds the group) or leaves it loose.
    """
    files: list[ListedFile] = []
    odd: list[HeldItem] = []
    for p in listing.links:
        odd.append(HeldItem(p, "symbolic_link", "a symbolic link (or reparse point); links are "
                            "not followed"))
    for p in listing.special:
        odd.append(HeldItem(p, "not_a_regular_file", "neither a regular file nor a folder"))
    for f in listing.files:
        why = unstorable_reason(f.path)
        when = unstorable_mtime(f.mtime_ns)
        if why is not None:
            odd.append(HeldItem(f.path, "path_not_storable", "the path cannot be stored: " + why,
                                f.size, f.mtime_ns))
        elif when is not None:
            odd.append(HeldItem(f.path, "mtime_not_storable", when, f.size, f.mtime_ns))
        else:
            files.append(f)
    return files, sorted(odd, key=lambda h: h.path)


def told_name(name: str) -> str:
    """NAME without the white space and periods at its ends that make a name unstorable: what
    an odd entry is judged by, so that ``a.rhd `` still is a recording's file."""
    return name.strip().rstrip(". ")


def not_acquisition(f: ListedFile, writes: str) -> HeldItem:
    """F, in a recording folder but not a file the acquisition system (WRITES: what it
    writes there) puts there: held by itself, outside the recording's group."""
    return held(f, "not_acquisition_output", "not a file the acquisition system writes into a "
                "recording folder (%s), so not part of the recording; a person registers it, "
                "for example as an output of the analysis that wrote it" % writes)


def odd_hold_sentence(h: HeldItem) -> str:
    return "%s: %s" % (shown(h.path.rsplit("/", 1)[-1]), h.sentence)


def parts_under(listing: Listing, path: str) -> list[str]:
    """PATH's segments below the listed directory."""
    prefix = listing.spec.path + "/"
    if not path.startswith(prefix):
        raise ValueError("%s is not under %s" % (path, listing.spec.path))
    return path[len(prefix):].split("/")


def file_format(name: str) -> str | None:
    """Lower-case extension without the dot; None for a name without one."""
    base = name.rsplit("/", 1)[-1]
    if "." not in base.lstrip("."):
        return None
    ext = base.rsplit(".", 1)[1].lower()
    return ext or None


def group_file(f: ListedFile, role: str, attributes: dict) -> GroupFile:
    attrs = dict(attributes)
    attrs["source_mtime"] = mtime_text(f.mtime_ns)
    return GroupFile(f.path, f.size, f.mtime_ns, role, file_format(f.path), attrs)


def held(f: ListedFile, code: str, sentence: str, group_key: str | None = None) -> HeldItem:
    return HeldItem(f.path, code, sentence, f.size, f.mtime_ns, group_key)


def empty_folders(listing: Listing) -> list[ReportedItem]:
    """Folders with nothing beneath them (no file, link, ignored or unreadable entry)."""
    occupied: set[str] = set()
    for p in ([f.path for f in listing.files] + list(listing.links) + list(listing.special)
              + [i.path for i in listing.ignored] + [u.path for u in listing.unreadable]):
        while "/" in p:
            p = p.rsplit("/", 1)[0]
            occupied.add(p)
    return [ReportedItem(d, "empty_folder", "an empty folder; nothing to register", is_dir=True)
            for d in listing.dirs if d not in occupied]

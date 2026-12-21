#!/usr/bin/env python3
"""The code version of this repository: check every place that states it, or set it.

    python tools/code_version.py              check; exit 0 when every place agrees
    python tools/code_version.py --set 27B    write another version to every place

A code version is the last two digits of the year and one capital letter:
27A is the first version of 2027, 27B the one after it, 28A the first of
2028. The file VERSION at the root of the repository states it; the places
listed in PLACES repeat it where code or a package needs it, and this check
(run by CI) fails when one of them says something else.

Package metadata cannot hold the letter: Python reads "27A" as a pre-release
of 27 (PEP 440), and R wants numbers. There the letter is written as its
place in the alphabet, after the year: 27A is 27.1, 27B is 27.2.

The code version is not the schema version of the database
(lab.schema_version), which has its own rules. It is advanced only when the
lab says so, never as part of another change.

Standard library only. Exit status: 0 agree (or set), 1 a place disagrees,
2 usage or a file that cannot be read as expected.
"""
import argparse
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# (file, a pattern with one group around the version, how it is written there:
# "code" for 27A, "dotted" for 27.1). The pattern must match exactly once.
PLACES = [
    ("VERSION", r"\A(\S*)\r?\n\Z", "code"),
    ("mcp-server/pyproject.toml", r'(?m)^version = "([^"\n]*)"', "dotted"),
    ("mcp-server/src/caraslabdb_mcp/__init__.py", r'(?m)^__version__ = "([^"\n]*)"', "code"),
]

FORM = re.compile(r"[0-9]{2}[A-Z]")


def dotted(version):
    """27A as package metadata writes it: 27.1."""
    return "%d.%d" % (int(version[:2]), ord(version[2]) - ord("A") + 1)


def written(version, how):
    return version if how == "code" else dotted(version)


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8", newline="") as f:
        return f.read()


def find(path, pattern):
    """The text of the file and the one match of the pattern in it."""
    text = read(path)
    found = list(re.finditer(pattern, text))
    if len(found) != 1:
        raise ValueError("%s: expected one statement of the version, found %d"
                         % (path, len(found)))
    return text, found[0]


def check():
    version = find(*PLACES[0][:2])[1].group(1)
    if not FORM.fullmatch(version):
        print("VERSION: %r is not a code version (two digits and a capital letter, "
              "like 27A)" % version)
        return 1
    bad = 0
    for path, pattern, how in PLACES:
        stated = find(path, pattern)[1].group(1)
        if stated != written(version, how):
            bad += 1
            print("%s: says %s, but the code version is %s%s"
                  % (path, stated, version,
                     "" if how == "code" else " (written %s there)" % dotted(version)))
    if bad:
        print("code_version: %d place(s) disagree with VERSION; "
              "set them with: python tools/code_version.py --set %s" % (bad, version))
        return 1
    print("code_version: OK (%s, in %d places)" % (version, len(PLACES)))
    return 0


def set_version(version):
    if not FORM.fullmatch(version):
        print("%r is not a code version (two digits and a capital letter, like 27A)" % version)
        return 2
    # Every place is read before any is written, so a file that does not
    # state the version as expected leaves all of them as they were.
    edits = []
    for path, pattern, how in PLACES:
        text, match = find(path, pattern)
        edits.append((path, text[:match.start(1)] + written(version, how) + text[match.end(1):]))
    for path, text in edits:
        with open(os.path.join(ROOT, path), "w", encoding="utf-8", newline="") as f:
            f.write(text)
    print("code_version: set to %s in %d places" % (version, len(PLACES)))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check or set this repository's code version.")
    ap.add_argument("--set", metavar="VERSION", help="write this version (like 27B) to every place")
    args = ap.parse_args(argv)
    try:
        return set_version(args.set) if args.set else check()
    except (OSError, ValueError) as exc:
        print("code_version: %s" % exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())

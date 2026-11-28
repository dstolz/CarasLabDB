#!/usr/bin/env python3
"""The Python and R clients have the MATLAB class's methods and arguments.

    python tests/check_clients.py

@CarasLabDB (MATLAB), python/src/caraslabdb (Python) and r/caraslabdb (R) are
three clients of one schema. Each public method of the MATLAB class is in the
other two under the same name in snake_case (addRecordingEvent ->
add_recording_event) with the same arguments (SubjectId= -> subject_id), so
that what is written for one client reads for the others and a method added
to one is not forgotten in the rest. This script reads the three sources as
text -- nothing is imported or run, so it needs no MATLAB, no R and no
database -- and compares:

  * the methods: every public MATLAB method has its Python and R method, and
    the Python and R clients have no method the MATLAB class lacks;
  * the arguments of each: the positional ones in the same order, and the
    same set of named options.

What differs on purpose is listed below with its reason (ONLY_MATLAB,
ONLY_PYTHON_AND_R, RENAMED, EXTRA). Anything else is reported with the file
to change, and the exit status is 1. Standard library only.

It cannot see behaviour: that two methods of one name do the same is what
the clients' own tests are for (python/tests, r/caraslabdb/tests).
"""

import ast
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
MATLAB_DIR = REPO / "@CarasLabDB"
PYTHON_DIR = REPO / "python" / "src" / "caraslabdb"
R_DIR = REPO / "r" / "caraslabdb" / "R"

# Methods of the MATLAB class that the other clients do not have, and why.
ONLY_MATLAB = {
    "sql_literal": "the Python and R clients bind values as parameters; nothing is "
                   "formatted into SQL text",
}

# Methods the Python and R clients have that the MATLAB class does not.
ONLY_PYTHON_AND_R: dict[str, str] = {}

# Methods of one client only: the language's own plumbing.
ONLY_PYTHON = {"close": "an alias of disconnect, as Python connections have"}
ONLY_R = {"initialize": "the R6 constructor", "print": "R's print method"}

# The helpers that are static methods of the MATLAB class. In Python they
# are functions of the package (and attributes of the class); in R they are
# functions of the package.
STATIC_HELPERS = ("normalize_tag", "parse_tag", "display_tag", "normalize_variable_name",
                  "record_event_columns", "file_checksum", "json_text")

# An argument that has another name in a client: {method: {matlab name (in
# snake_case): (python name, r name)}}.
RENAMED = {
    # A MATLAB table; a list of dicts or a DataFrame; a data frame.
    "add_husbandry_batch": {"t": ("rows", "rows")},
    # One tag at a time in Python; MATLAB and R take several.
    "normalize_tag": {"tags": ("tag", "tags")},
    "display_tag": {"tags": ("tag", "tags")},
    "normalize_variable_name": {"names": ("name", "names")},
    # A callback is `progress` in Python; R has none (see EXTRA).
    "file_checksum": {"progress_fcn": ("progress", None)},
}

# Arguments one client has and the MATLAB class has not: {method: {client:
# {argument: reason}}}.
EXTRA = {
    "run_query": {"python": {"params": "bound parameters"}, "r": {"params": "bound parameters"}},
    "run_command": {"python": {"params": "bound parameters"},
                    "r": {"params": "bound parameters"}},
    "run_read_only_query": {"python": {"params": "bound parameters"},
                            "r": {"params": "bound parameters"}},
    "add_artifact_from_file": {"python": {"progress": "passed to file_checksum"}},
}


def snake(name: str) -> str:
    """addRecordingEvent -> add_recording_event, NChannels -> n_channels."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


# ---------------------------------------------------------------------------
# MATLAB
# ---------------------------------------------------------------------------

_M_FUNCTION = re.compile(r"^\s*function\s+(?:(?:\[[^\]]*\]|\w+)\s*=\s*)?(\w+)\s*\(([^)]*)\)")
_M_SIGNATURE = re.compile(r"^\s*(?:(?:\[[^\]]*\]|\w+)\s*=\s*)?(\w+)\s*\(([^)]*)\)\s*$")
_M_METHODS = re.compile(r"^\s*methods\b\s*(?:\(([^)]*)\))?\s*$")


def _matlab_arguments(lines: list[str], start: int) -> list[str]:
    """The opts.<Name> options of the arguments block that follows line START."""
    options: list[str] = []
    index = start
    while index < len(lines) and not re.match(r"^\s*arguments\s*$", lines[index]):
        if re.match(r"^\s*[A-Za-z_]", lines[index]) and not lines[index].lstrip().startswith("%"):
            return options            # code before any arguments block: there is none
        index += 1
    index += 1
    while index < len(lines) and not re.match(r"^\s*end\s*$", lines[index]):
        match = re.match(r"^\s*opts\.(\w+)", lines[index])
        if match:
            options.append(match.group(1))
        index += 1
    return options


def _matlab_method(name: str, raw_args: str, options: list[str]) -> dict:
    names = [a.strip() for a in raw_args.split(",") if a.strip()]
    return {"positional": [snake(a) for a in names if a not in ("obj", "opts")],
            "options": sorted(snake(o) for o in options)}


def matlab_methods() -> dict[str, dict]:
    """Public methods of the MATLAB class: {snake name: {positional, options}}."""
    methods: dict[str, dict] = {}
    lines = (MATLAB_DIR / "CarasLabDB.m").read_text(encoding="utf-8").splitlines()
    public = False
    for index, line in enumerate(lines):
        block = _M_METHODS.match(line)
        if block:
            public = "private" not in (block.group(1) or "")
            continue
        if not public:
            continue
        found = _M_FUNCTION.match(line)
        if found:
            name, raw_args = found.groups()
            if name in ("CarasLabDB", "delete"):
                continue
            methods[snake(name)] = _matlab_method(name, raw_args,
                                                  _matlab_arguments(lines, index + 1))
            continue
        declared = _M_SIGNATURE.match(line)
        if declared and (MATLAB_DIR / (declared.group(1) + ".m")).exists():
            name = declared.group(1)
            own = (MATLAB_DIR / (name + ".m")).read_text(encoding="utf-8").splitlines()
            first = _M_FUNCTION.match(own[0])
            if not first or first.group(1) != name:
                raise SystemExit(f"@CarasLabDB/{name}.m does not start with function {name}")
            methods[snake(name)] = _matlab_method(name, first.group(2),
                                                  _matlab_arguments(own, 1))
    return methods


# ---------------------------------------------------------------------------
# Python
# ---------------------------------------------------------------------------

def _python_function(node: ast.FunctionDef, skip_self: bool) -> dict:
    positional = [a.arg for a in node.args.args]
    if skip_self:
        positional = positional[1:]
    return {"positional": positional, "options": sorted(a.arg for a in node.args.kwonlyargs)}


def python_methods() -> dict[str, dict]:
    """Public methods of the Python client and the package's helper functions."""
    methods: dict[str, dict] = {}
    for path in sorted(PYTHON_DIR.glob("_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            # The client's classes (Base and the mixins), not a private helper class.
            if (isinstance(node, ast.ClassDef) and not node.name.startswith("_")
                    and path.name not in ("_values.py", "_rows.py", "_errors.py")):
                for item in node.body:
                    if isinstance(item, ast.FunctionDef) and not item.name.startswith("_"):
                        methods[item.name] = _python_function(item, skip_self=True)
            if (isinstance(node, ast.FunctionDef) and path.name == "_values.py"
                    and node.name in STATIC_HELPERS):
                methods[node.name] = _python_function(node, skip_self=False)
    return methods


# ---------------------------------------------------------------------------
# R
# ---------------------------------------------------------------------------

def _r_formals(text: str, start: int) -> list[str]:
    """The argument names of the R function whose "(" is at START."""
    depth, index, quote = 0, start, None
    names, current = [], ""
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 1
            elif char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth == 0:
                names.append(current)
                break
        elif char == "," and depth == 1:
            names.append(current)
            current = ""
            index += 1
            continue
        if depth >= 1 and not (depth == 1 and char == "(" and not current):
            current += char
        index += 1
    out = []
    for item in names:
        name = item.split("=", 1)[0].strip()
        if name:
            out.append(name)
    return out


def r_methods() -> dict[str, dict]:
    """Public methods of the R client and the package's helper functions."""
    methods: dict[str, dict] = {}
    for path in sorted(R_DIR.glob("*.R")):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r'CarasLabDB\$set\(\s*"public",\s*"(\w+)",\s*function\s*\(', text):
            methods[match.group(1)] = {"all": _r_formals(text, match.end() - 1)}
        for match in re.finditer(r"^(\w+) <- function\s*\(", text, flags=re.M):
            if match.group(1) in STATIC_HELPERS:
                methods[match.group(1)] = {"all": _r_formals(text, match.end() - 1)}
    client = (R_DIR / "client.R").read_text(encoding="utf-8")
    public = client[client.index("public = list("):client.index("private = list(")]
    for match in re.finditer(r"^    (\w+) = function\s*\(", public, flags=re.M):
        methods[match.group(1)] = {"all": _r_formals(public, match.end() - 1)}
    return methods


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------

def compare() -> list[str]:
    matlab, python, r = matlab_methods(), python_methods(), r_methods()
    problems: list[str] = []

    for name in sorted(matlab):
        if name in ONLY_MATLAB:
            continue
        if name not in python:
            problems.append(f"python: no method {name} (MATLAB has {name}); add it under "
                            "python/src/caraslabdb/, or list it in ONLY_MATLAB with the reason")
        if name not in r:
            problems.append(f"r: no method {name} (MATLAB has {name}); add it under "
                            "r/caraslabdb/R/, or list it in ONLY_MATLAB with the reason")
    for name in ONLY_MATLAB:
        if name not in matlab:
            problems.append(f"ONLY_MATLAB lists {name}, which the MATLAB class does not have")
    for name in sorted(python):
        if name not in matlab and name not in ONLY_PYTHON and name not in ONLY_PYTHON_AND_R:
            problems.append(f"python: method {name} has no MATLAB counterpart; add it to "
                            "@CarasLabDB, or list it in ONLY_PYTHON_AND_R with the reason")
    for name in sorted(r):
        if name not in matlab and name not in ONLY_R and name not in ONLY_PYTHON_AND_R:
            problems.append(f"r: method {name} has no MATLAB counterpart; add it to "
                            "@CarasLabDB, or list it in ONLY_PYTHON_AND_R with the reason")
    for name in ONLY_PYTHON_AND_R:
        if name not in python or name not in r:
            problems.append(f"ONLY_PYTHON_AND_R lists {name}, which is not in both clients")

    for name in sorted(set(matlab) & set(python) & set(r)):
        renamed = RENAMED.get(name, {})
        extra = EXTRA.get(name, {})

        def expected(client: int, names: list[str]) -> list[str]:
            out = []
            for item in names:
                target = renamed[item][client] if item in renamed else item
                if target is not None:
                    out.append(target)
            return out

        m = matlab[name]
        # Python: the positional arguments in order, the options as a set.
        want_positional = expected(0, m["positional"])
        want_options = set(expected(0, m["options"])) | set(extra.get("python", {}))
        got = python[name]
        got_positional = [a for a in got["positional"] if a not in extra.get("python", {})]
        got_options = set(got["options"]) | (set(got["positional"]) & set(extra.get("python", {})))
        if got_positional != want_positional:
            problems.append(f"python: {name} takes positional ({', '.join(got_positional)}), "
                            f"the MATLAB method ({', '.join(want_positional)})")
        if got_options != want_options:
            missing, added = sorted(want_options - got_options), sorted(got_options - want_options)
            problems.append(f"python: {name} options differ from the MATLAB method's"
                            + (f"; missing: {', '.join(missing)}" if missing else "")
                            + (f"; not in MATLAB: {', '.join(added)}" if added else ""))
        # R: positional arguments first and in order, then the options in any order.
        want_positional = expected(1, m["positional"])
        want_all = set(want_positional) | set(expected(1, m["options"])) | set(extra.get("r", {}))
        got_all = r[name]["all"]
        if got_all[:len(want_positional)] != want_positional:
            problems.append(f"r: {name} starts with ({', '.join(got_all[:len(want_positional)])}), "
                            f"the MATLAB method with ({', '.join(want_positional)})")
        if set(got_all) != want_all:
            missing, added = sorted(want_all - set(got_all)), sorted(set(got_all) - want_all)
            problems.append(f"r: {name} arguments differ from the MATLAB method's"
                            + (f"; missing: {', '.join(missing)}" if missing else "")
                            + (f"; not in MATLAB: {', '.join(added)}" if added else ""))
    return problems


def main() -> int:
    problems = compare()
    for problem in problems:
        print(problem)
    if problems:
        print(f"check_clients: {len(problems)} difference(s) between the clients")
        return 1
    counted = len(set(matlab_methods()) - set(ONLY_MATLAB))
    print(f"check_clients: OK ({counted} methods, in MATLAB, Python and R)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

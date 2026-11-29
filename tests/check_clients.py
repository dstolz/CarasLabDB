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
    same set of named options;
  * the default of each argument (None, NULL, missing, NaN, NaT and an empty
    list are all one "not given");
  * the constructors (CarasLabDB(...), __init__, initialize) in the same way,
    under the name CarasLabDB.

A method counts only where the client really has it: in Python an attribute
of the class CarasLabDB (client.py), its own or one of its bases', in method
resolution order; in R a method set in a file that DESCRIPTION's Collate
field loads, and a helper such a file defines and NAMESPACE exports.

What differs on purpose is listed below with its reason (ONLY_MATLAB,
ONLY_PYTHON_AND_R, ONLY_PYTHON, ONLY_R, RENAMED, EXTRA, DEFAULTS_DIFFER).
Anything else is reported with the file to change, and the exit status is 1.
Standard library only.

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
R_PACKAGE = REPO / "r" / "caraslabdb"
R_DIR = R_PACKAGE / "R"

# The constructor, compared like a method under this name.
CONSTRUCTOR = "CarasLabDB"

# Methods of the MATLAB class that the other clients do not have, and why.
ONLY_MATLAB = {
    "sql_literal": "the Python and R clients bind values as parameters; nothing is "
                   "formatted into SQL text",
}

# Methods the Python and R clients have that the MATLAB class does not.
ONLY_PYTHON_AND_R: dict[str, str] = {}

# Methods of one client only: the language's own plumbing.
ONLY_PYTHON = {"close": "an alias of disconnect, as Python connections have"}
ONLY_R = {"print": "R's print method"}

# An argument that has another name in a client: {method: {matlab name (in
# snake_case): (python name, r name)}}.
RENAMED = {
    # libpq's names for the connection settings.
    CONSTRUCTOR: {"username": ("user", "user"), "server": ("host", "host"),
                  "database_name": ("dbname", "dbname")},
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
_TIME_ZONE = ("the zone timestamps are read in (Python) or shown in (R); the MATLAB "
              "class always sets the session to the workstation's zone")
EXTRA = {
    CONSTRUCTOR: {"python": {"time_zone": _TIME_ZONE}, "r": {"time_zone": _TIME_ZONE}},
    "run_query": {"python": {"params": "bound parameters"}, "r": {"params": "bound parameters"}},
    "run_command": {"python": {"params": "bound parameters"},
                    "r": {"params": "bound parameters"}},
    "run_read_only_query": {"python": {"params": "bound parameters"},
                            "r": {"params": "bound parameters"}},
    "add_artifact_from_file": {"python": {"progress": "passed to file_checksum"}},
}

# An argument whose default differs on purpose: {(method, matlab name in
# snake_case): reason}.
_NO_LIMIT = ("0 is MATLAB's \"no limit\" for a (1,1) double, which cannot be empty; "
             "None / NULL is no limit in Python and R, which take 0 as no limit too")
DEFAULTS_DIFFER = {
    ("get_events", "limit"): _NO_LIMIT,
    ("get_artifacts", "limit"): _NO_LIMIT,
    ("add_husbandry_batch", "occurred_at"):
        'MATLAB\'s default is datetime("now"), the time of the call; None / NULL is '
        "that time in Python and R, whose defaults are not evaluated per call",
    (CONSTRUCTOR, "server"):
        "not given in Python and R: libpq takes the host from PGHOST, else the local "
        "socket, so a script need not name the server",
    (CONSTRUCTOR, "port"): "not given in Python and R: libpq takes it from PGPORT",
    (CONSTRUCTOR, "database_name"):
        'not given in Python and R: PGDATABASE, and then "lab", MATLAB\'s default',
}


def snake(name: str) -> str:
    """addRecordingEvent -> add_recording_event, NChannels -> n_channels."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


# ---------------------------------------------------------------------------
# Defaults, in one form for the three languages
# ---------------------------------------------------------------------------

# A default is one of these, ("flag", bool), ("number", float), ("text", str),
# or ("source", text) for anything else, which equals only the same text.
NOT_GIVEN = ("not given",)
REQUIRED = ("required",)


def show(default: tuple) -> str:
    if default in (NOT_GIVEN, REQUIRED):
        return default[0]
    return repr(default[1])


# MATLAB's "not given": missing text, an empty array of any class, NaN, NaT.
# obj.UseActiveViews is active_only's default, the object's setting, which
# is what None / NULL means for active_only in Python and R.
_M_NOT_GIVEN = re.compile(
    r'string\(missing\)|missing|\[\]|\{\}|NaN|NaT|logical\.empty|strings\(1,\s*0\)'
    r'|struct\((\s*"\w+"\s*,\s*\{\}\s*,?)*\s*\)|obj\.UseActiveViews')
_NUMBER = re.compile(r"-?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?")


def _matlab_default(text: str | None) -> tuple:
    if text is None:
        return REQUIRED
    text = text.strip()
    if _M_NOT_GIVEN.fullmatch(text):
        return NOT_GIVEN
    if text in ("true", "false"):
        return ("flag", text == "true")
    if _NUMBER.fullmatch(text):
        return ("number", float(text))
    quoted = re.fullmatch(r'"((?:[^"]|"")*)"', text)
    if quoted:
        return ("text", quoted.group(1).replace('""', '"'))
    return ("source", text)


def _python_default(node: ast.expr | None) -> tuple:
    if node is None:
        return REQUIRED
    if isinstance(node, (ast.Tuple, ast.List)) and not node.elts:
        return NOT_GIVEN
    if isinstance(node, ast.Dict) and not node.keys:
        return NOT_GIVEN
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = _python_default(node.operand)
        if inner[0] == "number":
            return ("number", -inner[1])
    if isinstance(node, ast.Constant):
        value = node.value
        if value is None:
            return NOT_GIVEN
        if isinstance(value, bool):
            return ("flag", value)
        if isinstance(value, (int, float)):
            return ("number", float(value))
        if isinstance(value, str):
            return ("text", value)
    return ("source", ast.unparse(node))


def _r_default(text: str | None) -> tuple:
    if text is None:
        return REQUIRED
    text = text.strip()
    if text in ("NULL", "NA", "NA_character_", "NA_real_", "NA_integer_", "list()",
                "character()", "c()"):
        return NOT_GIVEN
    if text in ("TRUE", "FALSE"):
        return ("flag", text == "TRUE")
    if _NUMBER.fullmatch(text.removesuffix("L")):
        return ("number", float(text.removesuffix("L")))
    quoted = re.fullmatch(r'"((?:[^"\\]|\\.)*)"', text)
    if quoted:
        return ("text", quoted.group(1))
    return ("source", text)


# ---------------------------------------------------------------------------
# MATLAB
# ---------------------------------------------------------------------------

_M_FUNCTION = re.compile(r"^\s*function\s+(?:(?:\[[^\]]*\]|\w+)\s*=\s*)?(\w+)\s*\(([^)]*)\)")
_M_SIGNATURE = re.compile(r"^\s*(?:(?:\[[^\]]*\]|\w+)\s*=\s*)?(\w+)\s*\(([^)]*)\)\s*$")
_M_METHODS = re.compile(r"^\s*methods\b\s*(?:\(([^)]*)\))?\s*$")


def _matlab_code(line: str) -> str:
    """A line without its % comment (a % inside quotes is text)."""
    quote = None
    for index, char in enumerate(line):
        if quote:
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char == "%":
            return line[:index]
    return line


def _matlab_entry_default(entry: str) -> str | None:
    """The default of one arguments-block entry: the text after its "=", or None."""
    depth, quote = 0, None
    for index, char in enumerate(entry):
        if quote:
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif (char == "=" and depth == 0 and entry[index + 1:index + 2] != "="
              and entry[index - 1:index] not in ("=", "~", "<", ">")):
            return entry[index + 1:]
    return None


def _matlab_arguments(lines: list[str], start: int) -> dict[str, str | None]:
    """The arguments block that follows line START: {entry name: default text or None}.

    A named option is "opts.Name", a positional argument its own name. An
    entry continued with "..." is read as one line.
    """
    entries: dict[str, str | None] = {}
    index = start
    while index < len(lines) and not re.match(r"^\s*arguments\s*$", lines[index]):
        if re.match(r"^\s*[A-Za-z_]", lines[index]) and not lines[index].lstrip().startswith("%"):
            return entries            # code before any arguments block: there is none
        index += 1
    index += 1
    while index < len(lines) and not re.match(r"^\s*end\s*$", lines[index]):
        entry = _matlab_code(lines[index]).rstrip()
        while entry.endswith("...") and index + 1 < len(lines):
            index += 1
            entry = entry[:-3] + " " + _matlab_code(lines[index]).strip()
        match = re.match(r"^\s*((?:opts\.)?\w+)", entry)
        if match:
            entries[match.group(1)] = _matlab_entry_default(entry[match.end():])
        index += 1
    return entries


def _matlab_method(name: str, raw_args: str, entries: dict[str, str | None]) -> dict:
    names = [a.strip() for a in raw_args.split(",") if a.strip()]
    positional = [a for a in names if a not in ("obj", "opts")]
    options = [e[len("opts."):] for e in entries if e.startswith("opts.")]
    defaults = {snake(o): _matlab_default(entries["opts." + o]) for o in options}
    defaults.update({snake(a): _matlab_default(entries.get(a)) for a in positional})
    return {"positional": [snake(a) for a in positional],
            "options": sorted(snake(o) for o in options), "defaults": defaults}


def matlab_methods() -> dict[str, dict]:
    """Public methods of the MATLAB class: {snake name: {positional, options, defaults}}.

    The constructor is under CONSTRUCTOR.
    """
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
            if name == "delete":
                continue
            key = CONSTRUCTOR if name == "CarasLabDB" else snake(name)
            methods[key] = _matlab_method(name, raw_args, _matlab_arguments(lines, index + 1))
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
    args = node.args
    positional = list(args.args)
    if skip_self:
        positional = positional[1:]
    defaults: dict[str, tuple] = {}
    with_default = args.args[len(args.args) - len(args.defaults):]
    for arg in positional:
        node_default = (args.defaults[with_default.index(arg)] if arg in with_default
                        else None)
        defaults[arg.arg] = _python_default(node_default)
    for arg, node_default in zip(args.kwonlyargs, args.kw_defaults):
        defaults[arg.arg] = _python_default(node_default)
    return {"positional": [a.arg for a in positional],
            "options": sorted(a.arg for a in args.kwonlyargs), "defaults": defaults}


class _PythonModules:
    """The package's modules, parsed once, and the names each one imports."""

    def __init__(self):
        self.trees: dict[str, ast.Module] = {}

    def tree(self, module: str) -> ast.Module:
        if module not in self.trees:
            path = PYTHON_DIR / (module + ".py")
            if not path.exists():
                raise SystemExit(f"python: no module {path.relative_to(REPO)}")
            self.trees[module] = ast.parse(path.read_text(encoding="utf-8"))
        return self.trees[module]

    def resolve(self, module: str, name: str) -> tuple[str, str]:
        """(module, name) of what NAME is in MODULE: defined there or imported from the package."""
        for node in self.tree(module).body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name == name:
                return module, name
            if isinstance(node, ast.ImportFrom) and node.level == 1:
                for alias in node.names:
                    if (alias.asname or alias.name) != name:
                        continue
                    if node.module is None:       # from . import _values as V
                        return alias.name, ""
                    return self.resolve(node.module, alias.name)
        raise SystemExit(f"python: cannot tell what {name} is in {module}.py")

    def definition(self, module: str, name: str) -> ast.ClassDef | ast.FunctionDef:
        for node in self.tree(module).body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name == name:
                return node
        raise SystemExit(f"python: {module}.py defines no {name}")

    def mro(self, module: str, name: str) -> list[tuple[str, str]]:
        """The method resolution order of a class (C3), as (module, class) pairs."""
        node = self.definition(module, name)
        bases = []
        for base in node.bases:
            if not isinstance(base, ast.Name):
                raise SystemExit(f"python: a base of {name} in {module}.py is not a plain name")
            if base.id != "object":
                bases.append(self.resolve(module, base.id))
        sequences = [self.mro(*base) for base in bases] + [list(bases)]
        order = [(module, name)]
        while any(sequences):
            sequences = [s for s in sequences if s]
            for sequence in sequences:
                head = sequence[0]
                if not any(head in other[1:] for other in sequences):
                    break
            else:
                raise SystemExit(f"python: the bases of {name} have no consistent order")
            order.append(head)
            for sequence in sequences:
                if sequence[0] == head:
                    del sequence[0]
        return order


def python_methods() -> dict[str, dict]:
    """The public attributes of the class CarasLabDB that are methods, and its constructor.

    A method is a function defined in the class or a base, an alias of one
    (close = disconnect), or a static helper (name = staticmethod(V.name)).
    """
    modules = _PythonModules()
    methods: dict[str, dict] = {}
    for module, name in modules.mro("client", "CarasLabDB"):
        cls = modules.definition(module, name)
        functions = {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}
        for item in cls.body:
            if isinstance(item, ast.FunctionDef):
                if item.name == "__init__" and CONSTRUCTOR not in methods:
                    methods[CONSTRUCTOR] = _python_function(item, skip_self=True)
                if not item.name.startswith("_") and item.name not in methods:
                    methods[item.name] = _python_function(item, skip_self=True)
                continue
            if not (isinstance(item, ast.Assign) and len(item.targets) == 1
                    and isinstance(item.targets[0], ast.Name)):
                continue
            target, value = item.targets[0].id, item.value
            if target.startswith("_") or target in methods:
                continue
            if isinstance(value, ast.Name) and value.id in functions:
                methods[target] = _python_function(functions[value.id], skip_self=True)
            elif (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                  and value.func.id == "staticmethod" and len(value.args) == 1):
                helper = value.args[0]
                if isinstance(helper, ast.Attribute) and isinstance(helper.value, ast.Name):
                    where, _ = modules.resolve(module, helper.value.id)
                    where, function = modules.resolve(where, helper.attr)
                elif isinstance(helper, ast.Name):
                    where, function = modules.resolve(module, helper.id)
                else:
                    raise SystemExit(f"python: cannot tell what {target} is in {module}.py")
                methods[target] = _python_function(modules.definition(where, function),
                                                   skip_self=False)
    return methods


# ---------------------------------------------------------------------------
# R
# ---------------------------------------------------------------------------

def _r_formals(text: str, start: int) -> list[tuple[str, str | None]]:
    """The arguments of the R function whose "(" is at START: (name, default text or None)."""
    depth, index, quote = 0, start, None
    names, current = [], ""
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                current += char
                index += 1
                char = text[index]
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
        name, _, default = item.partition("=")
        if name.strip():
            out.append((name.strip(), default.strip() if _ else None))
    return out


def _r_method(text: str, start: int) -> dict:
    formals = _r_formals(text, start)
    return {"all": [name for name, _ in formals],
            "defaults": {name: _r_default(default) for name, default in formals}}


def r_collate() -> list[str]:
    """The files DESCRIPTION's Collate field loads, in its order."""
    description = (R_PACKAGE / "DESCRIPTION").read_text(encoding="utf-8")
    field = re.search(r"^Collate:(.*(?:\n[ \t]+.*)*)", description, flags=re.M)
    if not field:
        raise SystemExit("r: DESCRIPTION has no Collate field")
    # Each file is written 'name.R', "name.R" or bare.
    return [quoted or double or bare for quoted, double, bare
            in re.findall(r"'([^']+)'|\"([^\"]+)\"|(\S+)", field.group(1))]


def r_methods() -> dict[str, dict]:
    """Public methods of the R client, its exported helper functions, and its constructor."""
    collate = r_collate()
    for name in collate:
        if not (R_DIR / name).exists():
            raise SystemExit(f"r: DESCRIPTION's Collate lists {name}, which R/ does not have")
    namespace = (R_PACKAGE / "NAMESPACE").read_text(encoding="utf-8")
    exported = set(re.findall(r"^export\((\w+)\)", namespace, flags=re.M))
    methods: dict[str, dict] = {}
    for file_name in collate:
        text = (R_DIR / file_name).read_text(encoding="utf-8")
        for match in re.finditer(r'CarasLabDB\$set\(\s*"public",\s*"(\w+)",\s*function\s*\(', text):
            methods[match.group(1)] = _r_method(text, match.end() - 1)
        for match in re.finditer(r"^(\w+) <- function\s*\(", text, flags=re.M):
            if match.group(1) in exported:
                methods[match.group(1)] = _r_method(text, match.end() - 1)
        if file_name == "client.R":
            public = text[text.index("public = list("):text.index("private = list(")]
            for match in re.finditer(r"^    (\w+) = function\s*\(", public, flags=re.M):
                name = CONSTRUCTOR if match.group(1) == "initialize" else match.group(1)
                methods[name] = _r_method(public, match.end() - 1)
    if CONSTRUCTOR not in methods:
        raise SystemExit("r: the class CarasLabDB is not defined in a file of the Collate field")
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
            problems.append(f"python: no method {name} (MATLAB has {name}); add it to the class "
                            "CarasLabDB or one of its bases (python/src/caraslabdb/client.py), "
                            "or list it in ONLY_MATLAB with the reason")
        if name not in r:
            problems.append(f"r: no method {name} (MATLAB has {name}); add it in a file of "
                            "r/caraslabdb/DESCRIPTION's Collate field (a helper function "
                            "exported in NAMESPACE), or list it in ONLY_MATLAB with the reason")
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
    for listed, client, methods in (("ONLY_PYTHON", "Python", python), ("ONLY_R", "R", r)):
        for name in globals()[listed]:
            if name not in methods:
                problems.append(f"{listed} lists {name}, which the {client} client does not have")

    agreeing = set(DEFAULTS_DIFFER)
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
        # The defaults, argument by argument (one missing is reported above).
        for argument, want in sorted(m["defaults"].items()):
            for client, index, defaults in (("python", 0, got["defaults"]),
                                            ("r", 1, r[name]["defaults"])):
                target = renamed[argument][index] if argument in renamed else argument
                if target is None or target not in defaults:
                    continue
                if defaults[target] == want:
                    continue
                agreeing.discard((name, argument))
                if (name, argument) not in DEFAULTS_DIFFER:
                    problems.append(f"{client}: {name}({target}) defaults to "
                                    f"{show(defaults[target])}, the MATLAB method's "
                                    f"({argument}) to {show(want)}; make them agree, or "
                                    "list it in DEFAULTS_DIFFER with the reason")
    for name, argument in sorted(agreeing):
        problems.append(f"DEFAULTS_DIFFER lists {name}({argument}), whose defaults agree "
                        "(or which is not there)")
    return problems


def main() -> int:
    problems = compare()
    for problem in problems:
        print(problem)
    if problems:
        print(f"check_clients: {len(problems)} difference(s) between the clients")
        return 1
    counted = len(set(matlab_methods()) - set(ONLY_MATLAB) - {CONSTRUCTOR})
    print(f"check_clients: OK ({counted} methods and the constructor, in MATLAB, Python and R)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

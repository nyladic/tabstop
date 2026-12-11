"""Every sentence Tabstop prints, sends to the model or keeps as a message is plain English.

The rule is docs/STYLE.md's: no semicolons, and no colon inside a sentence or as a label separator.
This reads the source with ast, so nothing runs. It collects every string literal and every
constant part of an f-string in src/tabstop, except docstrings, SQL statements and the machine
places listed in MACHINE_CALLS (regular expressions, SQL, date formats, string methods' arguments,
each only on its own receiver and argument position), comparisons, subscripts and dict keys. In
what is left it fails on any ";" and on any colon that is not one of these.

- A clock time or a date format, such as 17:08, --:-- or %H:%M.
- A URL, such as https://example.com.
- Code inside backticks.
- A colon with no space on either side, as in codex:abc, a file name and its line, or (?:x).
  Prose puts a space or the end of the line after its colon, so a colon followed by a value
  written into an f-string, as in f"codex:{ref}", counts as code too.

The exemptions are listed in EXEMPT, each with its reason.
"""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import ast
import re
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "tabstop"

# Calls whose string arguments are a machine format, each with the receiver it needs and the
# argument positions that hold the format. "re" means only re.<name>, a regular expression's
# pattern. "." means any method call, such as a str method that matches or cuts text rather than
# shows it, or SQL handed to a connection. A bare function of the same name is never exempt, and
# no other argument of the call is, so a replacement text or an SQL parameter is still prose.
RE, METHOD = "re", "."
MACHINE_CALLS = {
    **{
        name: (RE, {0})
        for name in ("compile", "match", "fullmatch", "search", "sub", "subn", "findall")
    },
    "finditer": (RE, {0}),
    "execute": (METHOD, {0}),
    "executemany": (METHOD, {0}),
    "executescript": (METHOD, {0}),
    "connect": ("sqlite3", {0}),
    "strftime": (METHOD, {0}),
    "strptime": (METHOD, {1}),
    **{
        name: (METHOD, {0})
        for name in (
            "startswith",
            "endswith",
            "split",
            "rsplit",
            "partition",
            "rpartition",
            "replace",
            "removeprefix",
            "removesuffix",
            "strip",
            "lstrip",
            "rstrip",
            "count",
            "find",
            "rfind",
            "index",
            "rindex",
        )
    },
}

ALLOWED = re.compile(
    r"\d{1,2}:\d{2}(?::\d{2})?"  # a clock time
    r"|--:--"  # a clock time not known
    r"|%[HMS](?::%[HMS])+"  # a date format
    r"|[a-z][a-z0-9+.-]*://\S*"  # a URL
    r"|`[^`]*`"  # code in backticks
)

# An SQL statement, which a string starts with an upper-case keyword to be: the schema's tables,
# indexes and triggers.
SQL = re.compile(r"\s*(?:CREATE|INSERT|UPDATE|DELETE|SELECT|DROP|ALTER|WITH|PRAGMA)\b")

# Placeholder for a value an f-string writes in: it is never a space, as a value is not.
VALUE = "\x00"

# (file, the exact text) of each string, or of each constant part of an f-string, that the rule
# exempts, and why. Nothing else is exempt.
EXEMPT = {
    # Terminal colour codes: escape sequences, not words.
    ("cli/output.py", "1;33"): "an ANSI colour code",
    # The characters a long word may break after, which the docs list.
    ("render/text.py", "./\\_-,:;"): "the break characters of a long word",
    # The shell's own separator, in a test command shown as it was recorded.
    ("core/testparse.py", ";"): "a shell command separator",
    # A regular expression kept as a constant and compiled into a larger one.
    ("core/testparse.py", r"(?:uv run |poetry run )?python3?(?:\.\d+)?(?: -\S+)*"): "a regex",
    # Keys and markers the store writes and matches, never shown.
    ("ingest/repair.py", "r6:"): "a repair marker key",
    ("ingest/repair.py", "r7:"): "a repair marker key",
    ("ingest/repair.py", "r8:"): "a repair marker key",
    ("store/meta.py", "r10:"): "a repair marker key",
    ("store/migrations.py", "away:"): "a repair marker key",
    ("cli/commands/contract.py", ": "): "contract 2's note event text, the kind then the note",
    # Note lines in the syntax a reply writes (`tabstop decided: text`), which Tabstop parses.
    ("store/importfiles.py", ": (erased)"): "the note-line syntax",
    ("core/examples.py", ": "): "the note-line syntax of an example note",
    ("core/notes.py", "tabstop {}: {}"): "the note-line syntax, filled in to be parsed",
    ("store/replay.py", ":(literal)"): "Git's mark for a path that is not a pattern",
    # The YAML front matter of the status reply style, which Claude Code reads.
    (
        "cli/style.py",
        "---\nname: tabstop-status\ndescription: Short status lines. What changed, what is "
        "running, what you must do. Details only on request.\nkeep-coding-instructions: true\n"
        "---\n",
    ): "YAML front matter",
    # A help section heading, beside argparse's own usage: and options: headings.
    ("cli/main.py", "examples:\n"): "a help heading",
    # Python source that slim.py compiles for its small dataclass: code, never shown.
    ("core/slim.py", "def __repr__(self):"): "generated Python code",
    ("core/slim.py", "def __eq__(self, other):"): "generated Python code",
    ("core/slim.py", "def __setattr__(self, name, value):"): "generated Python code",
    ("core/slim.py", "def __delattr__(self, name):"): "generated Python code",
    ("core/slim.py", "def __hash__(self):"): "generated Python code",
    ("core/slim.py", "):"): "generated Python code",
    ("core/slim.py", "    if other.__class__ is self.__class__: return "): "generated Python code",
    ("core/slim.py", " is _MISSING: "): "generated Python code",
}


def docstrings(tree: ast.AST) -> set[int]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def machine_argument(call: ast.Call, child: ast.AST) -> bool:
    """Whether this argument of the call is a format MACHINE_CALLS names, on its own receiver."""
    func = call.func
    if not isinstance(func, ast.Attribute) or func.attr not in MACHINE_CALLS:
        return False
    receiver, positions = MACHINE_CALLS[func.attr]
    if receiver != METHOD and not (isinstance(func.value, ast.Name) and func.value.id == receiver):
        return False
    return any(child is arg for at, arg in enumerate(call.args) if at in positions)


def machine(unit: ast.AST, parents: dict) -> bool:
    """Whether a string sits where it is a machine format, climbing through + and if-else."""
    child, parent = unit, parents.get(id(unit))
    while isinstance(parent, (ast.BinOp, ast.IfExp, ast.BoolOp)):
        child, parent = parent, parents.get(id(parent))
    if isinstance(parent, ast.Call):
        return machine_argument(parent, child)
    if isinstance(parent, ast.Compare):
        return True
    if isinstance(parent, ast.Subscript):
        return child is parent.slice
    if isinstance(parent, ast.Dict):
        return any(child is key for key in parent.keys)
    if isinstance(parent, ast.FormattedValue):
        return child is parent.format_spec
    return False


def text_of(unit: ast.AST, key: str) -> str:
    """A string's text, with each value an f-string writes in, and each exempt part, as VALUE."""
    if isinstance(unit, ast.Constant):
        return VALUE if (key, unit.value) in EXEMPT else unit.value
    return "".join(
        part.value if isinstance(part, ast.Constant) and (key, part.value) not in EXEMPT else VALUE
        for part in unit.values
    )


def faults(text: str) -> list[str]:
    """The semicolons and the prose colons in one string."""
    found = ["semicolon"] if ";" in text else []
    kept = ALLOWED.sub(lambda m: "x" * len(m.group()), text)
    for at, char in enumerate(kept):
        if char != ":":
            continue
        before = kept[at - 1] if at else " "
        after = kept[at + 1] if at + 1 < len(kept) else " "
        if before.isspace() or after.isspace():
            found.append("colon")
    return found


def strings(path: Path, key: str):
    """Each string unit of one file that is not a docstring or a machine format, with its text."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skip = docstrings(tree)
    parents = {id(c): n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr) or (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in skip
            and not isinstance(parents.get(id(node)), ast.JoinedStr)
        ):
            unit = node
        else:
            continue
        if isinstance(parents.get(id(unit)), ast.FormattedValue) or machine(unit, parents):
            continue
        text = text_of(unit, key)
        if not SQL.match(text):
            yield unit, text


def path_key(path: Path) -> str:
    return path.relative_to(SRC).as_posix()


def violations(root: Path = SRC) -> list[str]:
    found = []
    for path in sorted(root.rglob("*.py")):
        key = path.relative_to(root).as_posix()
        for unit, text in strings(path, key):
            for fault in faults(text):
                shown = text.replace(VALUE, "{…}")
                found.append(f"{key}:{unit.lineno}: {fault} in {shown!r}")
    return found


class PlainProse(unittest.TestCase):
    def test_no_semicolons_or_prose_colons_in_the_source(self):
        found = violations()
        self.assertEqual(found, [], "\n" + "\n".join(found))

    def test_every_exemption_is_still_used(self):
        """An exemption whose string is gone hides nothing, so it goes too."""
        seen = set()
        for path in sorted(SRC.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    seen.add((path_key(path), node.value))
        self.assertEqual(sorted(set(EXEMPT) - seen), [])

    def test_the_rule_catches_each_kind(self):
        self.assertEqual(faults("Done points are Claude's; commits come from git."), ["semicolon"])
        self.assertEqual(faults("Turn it off: tabstop uninstall ~/x"), ["colon"])
        self.assertEqual(faults("tests failed at 17:08: test_x"), ["colon"])
        self.assertEqual(faults("NOTES:"), ["colon"])
        self.assertEqual(faults(f"{VALUE}: {VALUE}"), ["colon"])
        self.assertEqual(faults("tests failed at 17:08 in test_x"), [])
        self.assertEqual(faults("see https://example.com/a:b and `x: y`"), [])
        self.assertEqual(faults(f"codex:{VALUE} at " + "notes" + ".py:12, %H:%M or --:--"), [])


class MachineScope(unittest.TestCase):
    """Each machine exemption covers only its own receiver and argument position, through the same
    AST walk the source check uses."""

    def found(self, source: str) -> list[str]:
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "snippet.py").write_text(source, encoding="utf-8")
            return violations(Path(folder))

    def test_prose_beside_a_machine_argument_is_caught(self):
        for source in (
            'print("Status: ready".replace("ready", "done"))',
            'print(text.replace("ready", "Status: done"))',
            'print(search("Status: ready"))',
            'print(store.search("Status: ready"))',
            'print(finder.compile("Status: ready"))',
            'print(re.sub("x", repl="Status: done", string=text))',
            'print(re.sub("x", "Status: done", text))',
            'print(datetime.strptime("Status: ready", "%H"))',
        ):
            with self.subTest(source=source):
                self.assertEqual(len(self.found(source)), 1)

    def test_each_machine_place_stays_exempt(self):
        source = "\n".join(
            (
                're.search(r"(?:a): b; c", text)',
                're.compile("a; b")',
                'db.execute("UPDATE t SET a = 1; ", (1,))',
                'cursor.executescript("PRAGMA a: b;")',
                'text.split("; ")',
                'text.replace("; ", " ")',
                'datetime.strptime(text, "%d: %m;")',
                'time.strftime("%H: %M;")',
                'sqlite3.connect("file: a; b")',
            )
        )
        self.assertEqual(self.found(source), [])


if __name__ == "__main__":
    unittest.main()

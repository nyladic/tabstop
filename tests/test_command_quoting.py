"""Every command Tabstop prints for a person to copy quotes the paths and names in it, so a folder
with a space in its name still runs. One function quotes (`cli/output.command_path` for a folder,
`shlex.quote` for a name), and this scan fails any f-string that builds a `tabstop ...` command
from a value that is not one of them or a plain ID."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import ast
import re
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "tabstop"
AFTER_COMMAND = re.compile(
    r"\btabstop [a-z][a-z-]*(?: --?[a-z][a-z-]*)* $"
)  # a value right after it
QUOTERS = ("command_path", "quote", "join", "command")  # the calls that make a value safe to copy
# values that are IDs, counts or fixed words by construction, never a path or a name
PLAIN = re.compile(
    r"^(ident|ref|first|item\.id|entry\['id'\]|entry\[\"id\"\]|command|command_name|shown_id"
    r"|short|number|count|flag|short_ref\(ref\)|rows\[0\]\['ref'\]|close\[0\])$"
)


def unquoted(tree: ast.AST, source: str) -> list[str]:
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.JoinedStr):
            continue
        for at, part in enumerate(node.values):
            if not isinstance(part, ast.FormattedValue) or at == 0:
                continue
            before = node.values[at - 1]
            if not (isinstance(before, ast.Constant) and isinstance(before.value, str)):
                continue
            if not AFTER_COMMAND.search(before.value):
                continue
            value = part.value
            made = ast.get_source_segment(source, value) or ""
            safe = (
                isinstance(value, ast.Call)
                and isinstance(value.func, (ast.Name, ast.Attribute))
                and getattr(value.func, "id", getattr(value.func, "attr", "")) in QUOTERS
            )
            if not safe and not PLAIN.match(made):
                found.append(f"line {node.lineno}: {{{made}}}")
    return found


class CommandsAreQuoted(unittest.TestCase):
    def test_no_printed_command_holds_an_unquoted_value(self):
        hits = []
        for path in sorted(SRC.rglob("*.py")):
            source = path.read_text()
            hits += [
                f"{path.relative_to(SRC)}:{one}" for one in unquoted(ast.parse(source), source)
            ]
        self.assertEqual("\n".join(hits), "")

    def test_the_scan_catches_an_unquoted_path(self):
        source = 'def f(path):\n    return f"run tabstop install {path}."\n'
        self.assertEqual(len(unquoted(ast.parse(source), source)), 1)
        quoted = 'def f(path):\n    return f"run tabstop install {command_path(path)}."\n'
        self.assertEqual(unquoted(ast.parse(quoted), quoted), [])


if __name__ == "__main__":
    unittest.main()

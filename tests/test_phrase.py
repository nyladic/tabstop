"""The phrase layer and its ast ratchet.

The ratchet flags f-strings that open a bracket or end in a join right after a formatted value,
the shapes that gave "(17:39) (subagent edits not counted)" and "and 0 more". Sites that do it
today are listed in ALLOWED by file and count. The list may only shrink: a new site fails, and a
listed site that no longer does it must be removed from the list.
"""

try:  # pins the local zone to noon, and sets phrase.STRICT; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import ast
import os
import re
import shlex
import subprocess
import sys
import unittest
from collections import Counter
from pathlib import Path

from tabstop.render import phrase

SRC = Path(__file__).resolve().parent.parent / "src" / "tabstop"
ROOT = SRC.parent.parent
JOINS = (", ", " and ", " or ")
SQL = re.compile(r"\b(?:SELECT|INSERT|CREATE|UPDATE|DELETE|VALUES|OR)\b")
OWN = {"render/phrase.py", "core/slim.py"}  # the layer itself, and code that prints Python
# file: how many flagged sites it holds today. Shrink only.
ALLOWED = {
    "cli/commands/agents.py": 2,
    "cli/output.py": 1,
    "core/proof.py": 1,
    "core/viewnotes.py": 3,
    "render/agents.py": 2,
    "render/facts.py": 2,
    "render/search.py": 2,
}


def flagged(tree: ast.AST) -> int:
    found = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.JoinedStr):
            continue
        parts = node.values
        for at, part in enumerate(parts):
            after_value = at > 0 and isinstance(parts[at - 1], ast.FormattedValue)
            if not (isinstance(part, ast.Constant) and isinstance(part.value, str)):
                continue
            text = part.value
            whole = "".join(
                one.value
                for one in parts
                if isinstance(one, ast.Constant) and isinstance(one.value, str)
            )
            if SQL.search(whole):
                continue
            opens = text.startswith(" (") or (text == "(" and at + 1 < len(parts))
            if at == 0 and text.startswith(" (") and len(parts) > 1:
                opens = True
            joins = after_value and at == len(parts) - 1 and text.endswith(JOINS)
            if (opens and not text.startswith(" (?")) or joins:
                found += 1
    return found


def sites() -> Counter:
    counts: Counter = Counter()
    for path in sorted(SRC.rglob("*.py")):
        if str(path.relative_to(SRC)) in OWN:
            continue
        number = flagged(ast.parse(path.read_text()))
        if number:
            counts[str(path.relative_to(SRC))] = number
    return counts


class Phrase(unittest.TestCase):



    def test_tabstop_db_does_not_change_fallback(self):
        """STRICT is never read from the environment, so a user's TABSTOP_DB keeps the fallback."""
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]);"
            "from tabstop.render import phrase; print(phrase.STRICT, phrase.word('brand-new-kind'))"
        )
        env = {**os.environ, "TABSTOP_DB": os.environ.get("TABSTOP_DB", "/tmp/x.db")}
        done = subprocess.run(
            [sys.executable, "-c", code, str(ROOT / "src")],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        self.assertEqual(done.stdout.strip(), "False other")
        source = (SRC / "render" / "phrase.py").read_text()
        self.assertNotIn("environ", source)
        self.assertNotIn("getenv", source)

    def test_copy_command_is_shell_safe(self):
        for path in ("/tmp/a b", "/tmp/it's", "/tmp/$(rm -rf x)", "/tmp/a;b|c&d", "/tmp/é"):
            with self.subTest(path):
                shown = phrase.command("tabstop", "install", path)
                self.assertEqual(shlex.split(shown), ["tabstop", "install", path])

    def test_ratchet_only_shrinks(self):
        found = sites()
        grown = {name: number for name, number in found.items() if number > ALLOWED.get(name, 0)}
        self.assertEqual(grown, {}, "use phrase.aside, phrase.listing or phrase.more instead")
        stale = {name: number for name, number in ALLOWED.items() if found.get(name, 0) < number}
        self.assertEqual(stale, {}, "a site was fixed, so lower its count in ALLOWED")

    def test_ratchet_catches_mutants(self):
        for code in ('f"{a} (b)"', 'f"{a}, "', 'f"{a} and "', 'f"x {a} ({b})"'):
            with self.subTest(code):
                self.assertEqual(flagged(ast.parse(code)), 1)
        self.assertEqual(flagged(ast.parse('f"{a} b"')), 0)

    def test_unknown_slug_fallback_without_strict(self):
        self.assertTrue(phrase.STRICT, "the test harness sets STRICT by import")
        with self.assertRaises(phrase.UnknownSlug):
            phrase.word("brand-new-kind")
        self.assertEqual(phrase.word("wrong-type"), "tried to replace a note of another type")
        phrase.STRICT = False
        try:
            self.assertEqual(phrase.word("brand-new-kind"), "other")
        finally:
            phrase.STRICT = True


if __name__ == "__main__":
    unittest.main()

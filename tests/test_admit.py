"""Admission of new note lines: a note with nothing left once marks and
whitespace are removed is refused and reported, never edited. Stored rows are never rewritten."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import ast
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import readlib
from tabstop.core import textclean

SRC = Path(__file__).resolve().parent.parent / "src" / "tabstop"
EMPTY = ("###", "**", "* * *", "> _", "- ` `", "\u202e\u200b", " 　", "\x1b[0m", "__")
KEPT = ("###a", "**x**", "0", "a", "~", "[redacted]", "…", "1.")


class Admit(readlib.Case):
    REPLY = "Ok.\ntabstop decided: ###\ntabstop todo: write the docs\ntabstop rule: **"

    def read_into(self, db):
        self.session("s1", "/work/alpha").typed("go")
        self.sessions[0].ai(self.REPLY)
        self.read(db)

    def notes(self, db):
        return [r["text"] for r in db.execute("SELECT text FROM note_rows ORDER BY position")]

    def bad_lines(self, db):
        return [
            r["detail"] for r in db.execute("SELECT detail FROM problems WHERE kind='bad-line'")
        ]

    def test_refused_the_same_on_fresh_read_replay_and_repair(self):
        self.read_into(self.db)
        self.assertEqual(self.notes(self.db), ["write the docs"])
        self.assertEqual(len(self.bad_lines(self.db)), 2)
        # a replay into a second, fresh store refuses the same lines
        second = self.E.store_connection.connect(self.dir / "second.db")
        self.addCleanup(second.close)
        self.read(second)
        self.assertEqual(self.notes(second), self.notes(self.db))
        self.assertEqual(self.bad_lines(second), self.bad_lines(self.db))
        # repair stores notes through add_notes, which refuses them too
        third = self.E.store_connection.connect(self.dir / "third.db")
        self.addCleanup(third.close)
        parsed, _ = self.E.notes.parse_reply(self.REPLY, "r1")
        self.assertEqual(len(parsed), 3)
        self.E.store_ingest.add_notes(
            third, "s1", "r1", "p1", "2026-11-01T10:00:00+00:00", parsed, set()
        )
        self.assertEqual(self.notes(third), ["write the docs"])

    def test_no_unicodedata_in_admit(self):
        source = (SRC / "core" / "textclean.py").read_text()
        tree = ast.parse(source)
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "admit":
                names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
                names |= {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
                self.assertFalse({"unicodedata", "category", "isalnum", "isprintable"} & names)
                self.assertFalse(
                    [
                        n
                        for n in ast.walk(node)
                        if isinstance(n, ast.Call) and "is" in getattr(n.func, "attr", "")[:2]
                    ],
                    "admit calls no str predicate",
                )
                break
        else:
            self.fail("no admit function")
        self.assertNotIn("import unicodedata", source)




class Characters(unittest.TestCase):
    def test_empty_once_marks_and_spaces_go(self):
        for text in EMPTY:
            with self.subTest(text):
                self.assertFalse(textclean.admit(text))
        for text in ("", " ", "\n\t"):
            self.assertFalse(textclean.admit(text))

    def test_anything_with_a_word_is_kept(self):
        for text in KEPT:
            with self.subTest(text):
                self.assertTrue(textclean.admit(text))

    def test_admit_number_is_named(self):
        self.assertIsInstance(textclean.ADMIT, int)


if __name__ == "__main__":
    unittest.main()

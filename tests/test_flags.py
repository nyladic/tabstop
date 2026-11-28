"""Note flags. A flag is a line to the session that wrote the note. It is sent
once, after the note is stored, and never reaches a user screen. The note is never rewritten."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from tabstop.core import textclean
from test_hook_path import HookBase

GUESS = "a guess that this is a rule and not a to-do"


class Words(unittest.TestCase):
    def test_you_start_is_flagged_and_other_starts_are_not(self):
        self.assertIn(
            "the opening word You", " ".join(textclean.flags("You should add a PDF", "open"))
        )
        self.assertIn(
            "the opening words You may", " ".join(textclean.flags("You may want a PDF", "open"))
        )
        self.assertEqual(textclean.flags("Add a PDF export for invoices.", "open"), [])
        self.assertEqual(textclean.flags("Younger users see a tour.", "open"), [])

    def test_the_old_style_flags_stay(self):
        found = textclean.flags("a thing: with a colon; and more " + "word " * 20, "decided")
        text = " ".join(found)
        for part in ("a colon inside the sentence", "a semicolon", "more than 20"):
            self.assertIn(part, text)

    def test_clock_times_code_and_links_are_not_prose(self):
        for text in (
            "Tests passed at 17:08 on 2026-11-26T10:00",
            "Run `tabstop done: o1` to close it",
            "Docs live at https://example.com/a",
        ):
            with self.subTest(text):
                self.assertEqual(textclean.flags(text, "decided"), [])

    def test_relative_day_duplicate_and_copied_text(self):
        self.assertTrue(
            any(
                "relative day" in f
                for f in textclean.flags("Call the bank when back Tuesday", "decided")
            )
        )
        context = {"same": ["Add a PDF export for invoices."]}
        self.assertTrue(
            any(
                "already stands" in f
                for f in textclean.flags("Add a PDF export for invoices.", "decided", context)
            )
        )
        card = {"card": ["the invoice export works and its tests pass on every branch today"]}
        copied = "the invoice export works and its tests pass on every branch today"
        self.assertTrue(any("copied" in f for f in textclean.flags(copied, "now", card)))





class Feedback(HookBase):
    def turn(self, fake, db, reply):
        fake.ai(reply)
        self.stop(fake)
        fake.typed("next")
        return self.prompt(db, fake)

    def started(self):
        fake = self.fake("s1")
        fake.typed("go")
        fake.ai("Ok.\ntabstop decided: use sqlite, because it is local.")
        db = self.store()
        self.prompt(db, fake)
        fake.typed("next")
        return fake, db



    def test_flags_never_on_user_screens(self):
        fake, db = self.started()
        self.turn(fake, db, "Ok.\ntabstop todo: You may always add a PDF: now; later")
        for screen in self.screens():
            for word in ("breaks the note style", GUESS, "opening word", "a semicolon"):
                self.assertNotIn(word, screen)

    def screens(self):
        return [self.run_cli(*argv) for argv in (("status",), ("todo",), ("status", "--todo"), ())]

    def run_cli(self, *argv):
        import os
        import subprocess

        root = Path(__file__).resolve().parent.parent
        env = {**os.environ, "TABSTOP_DB": str(self.dir / "a.db"), "TABSTOP_READER": "off"}
        env["NO_COLOR"] = "1"
        done = subprocess.run(
            [sys.executable, str(root / "tabstop.py"), *argv],
            capture_output=True,
            text=True,
            env=env,
            cwd="/work/alpha" if Path("/work/alpha").is_dir() else str(self.dir),
        )
        return done.stdout + done.stderr

    def test_flag_sent_once_after_write(self):
        fake, db = self.started()
        first = self.turn(fake, db, "Ok.\ntabstop decided: You should add a PDF export")
        self.assertIn("the opening word You", first)
        self.assertNotIn("the opening word You", self.turn(fake, db, "Fine."))


if __name__ == "__main__":
    unittest.main()

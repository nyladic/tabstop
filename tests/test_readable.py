"""The readability pass: item markers, to-do kinds, grouped to-dos and plain note instructions."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from datetime import timedelta

from fake import FakeSession
from tabstop.core.notes import parse_line, parse_reply
from tabstop.render.grid import Grid, point
from test_cli import RECENT, CliTest
from test_output import Screen



















class Bullets(unittest.TestCase):
    """Every item starts with a bullet, and its wrapped lines hang under its text."""

    def test_a_point_starts_with_a_bullet_and_hangs(self):
        from tabstop.render.grid import Grid, point

        grid = Grid(84, 0)
        text = (
            "Write the landing page and README from real output of the final product, then launch"
        )
        lines = grid.row("to do", point(text), "o1234567", "today")
        self.assertTrue(lines[0].startswith("to do       - Write"), lines)
        self.assertTrue(lines[0].endswith("today"), lines)
        for line in lines[1:]:
            self.assertRegex(line, "^ {14}\\S", lines)
        plain = grid.row("", point(text))
        self.assertTrue(plain[0].startswith(" " * 12 + "- Write"), plain)
        self.assertTrue(all(line.startswith(" " * 14) for line in plain[1:]), plain)

    def test_a_fact_row_has_no_bullet(self):
        from tabstop.render.grid import Grid

        self.assertEqual(Grid(96, 0).row("tests", "passed"), ["tests       passed"])


TASKS = [f"Task number {n} for the shop." for n in range(12)]


class Grouped(Screen):
    """todo groups asks, tasks and ideas, and shows the newest 10 of a group."""

    def build(self):
        session = self.session()
        session.typed("plan it")
        for text in TASKS:
            session.ai(f"Ok.\ntabstop todo: {text}")
        session.ai("Ok.\ntabstop ask: Pick a fee model for cleanup.")
        session.ai("Ok.\ntabstop idea: A phone voice assistant for notes.")
        session.ai("Ok.\ntabstop idea: A lab notes page for past projects.")
        old = FakeSession(self.root, "s0", at=RECENT - timedelta(days=40))
        old.typed("long ago")
        old.ai("Ok.\ntabstop idea: An old idea nobody touched.")



















class Room(unittest.TestCase):
    def test_a_dated_row_with_no_id_keeps_no_room_for_one(self):
        text = "All four Tabstop 0.3.1 branches have Codex ship and 0.3.0 waits on your hand test"
        lines = Grid(96, 0).row("stopped at", point(text), "", "today")
        first = lines[0][12:].removeprefix("- ").removesuffix("today").rstrip()
        self.assertGreater(len(first), 64, lines)
        self.assertTrue(lines[0].endswith("today"))


class Commits(Screen):
    def test_status_lists_five_commits_then_and_more(self):
        folder = self.repo("shop", commits=8)
        session = self.session(cwd=str(folder))
        session.typed("go")
        session.ai("Ok.\ntabstop stopped: The shop is half built.")
        out = self.run_tabstop("status", "shop").stdout
        self.assertEqual(sum("commit number" in line for line in out.splitlines()), 5, out)
        self.assertIn("and 3 more in tabstop status shop --commits", out)
        self.assertRegex(out, "(?m)^commits     - commit number 7")


if __name__ == "__main__":
    unittest.main()

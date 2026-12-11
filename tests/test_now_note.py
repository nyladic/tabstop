"""The note on where the work stands is written `tabstop now:`. `tabstop stopped:` stays accepted
with the same meaning, the stored kind stays `state`, and screens say "now" for a note from today
and the day for an older one."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake import FakeSession
from tabstop.core.notes import parse_line
from tabstop.hooks import session
from test_card import CardTest
from test_cli import RECENT
from test_output import Screen

ROOT = Path(__file__).resolve().parent.parent
OLD = RECENT - timedelta(days=3)


class Parse(unittest.TestCase):
    def test_now_is_where_the_work_stands(self):
        note = parse_line("tabstop now: Billing export works", "ev", 0)
        self.assertEqual((note.type, note.text), ("state", "Billing export works"))

    def test_stopped_is_still_read_with_the_same_meaning(self):
        old = parse_line("tabstop stopped: Billing export works", "ev", 0)
        new = parse_line("tabstop now: Billing export works", "ev", 0)
        self.assertEqual((old.type, old.text), (new.type, new.text))


class Labels(Screen):
    def write(self, text, at=RECENT, tag="now"):
        folder = self.dir / "shop"
        if not folder.exists():
            self.repo()
        FakeSession(self.root, f"s{tag}{at.day}", cwd=str(folder), at=at).ai(
            f"Done.\ntabstop {tag}: {text}"
        )

    def test_status_says_today_for_a_note_from_today(self):
        self.write("export works")
        lines = self.run_tabstop("status", "shop").stdout.splitlines()
        self.assertEqual(lines[1], "stopped   today")
        self.assertIn("export works.", lines)

    def test_status_says_the_day_for_an_older_note(self):
        self.write("export works", at=OLD, tag="stopped")
        lines = self.run_tabstop("status", "shop").stdout.splitlines()
        self.assertRegex(lines[1], r"^stopped   \d{1,2} \w{3}$")
        self.assertIn("export works.", lines)

    def test_the_overview_says_today_for_a_note_from_today(self):
        self.write("export works")
        self.assertIn("1. shop  today\n   export works.", self.run_tabstop("--all").stdout)

    def test_the_overview_says_the_day_for_an_older_note(self):
        self.write("export works", at=OLD, tag="stopped")
        self.assertRegex(
            self.run_tabstop("--all").stdout, r"1\. shop  \d{1,2} \w{3}\n   export works\."
        )

    def test_json_keeps_the_state_key_and_kind(self):
        self.write("export works")
        data = json.loads(self.run_tabstop("status", "shop", "--json", "--rich").stdout)
        self.assertEqual(
            [(n["type"], n["text"]) for n in data["state"]], [("state", "export works")]
        )


class Card(CardTest):
    def test_the_card_says_now_for_today(self):
        self.turn("tabstop now: export works")
        self.read()
        self.assertRegex(
            self.card(), r"(?m)^now s[0-9a-f]+ \d{4}-\d\d-\d\d \[fallback\] export works$"
        )

    def test_the_card_says_stopped_at_for_an_older_note(self):
        self.turn("tabstop stopped: export works", days_ago=2)
        self.read()
        self.assertRegex(
            self.card(), r"(?m)^stopped at s[0-9a-f]+ \d{4}-\d\d-\d\d \[fallback\] export works$"
        )


class Wording(unittest.TestCase):
    def test_the_hook_asks_for_now_and_where_the_work_stands_now(self):
        self.assertIn("`tabstop now:` where the work stands now", session.NOTE_INSTRUCTION)
        self.assertNotIn("tabstop stopped:", session.NOTE_INSTRUCTION)

    def test_readme_and_reference_teach_now_and_keep_stopped(self):
        readme = (ROOT / "README.md").read_text()
        reference = (ROOT / "docs" / "reference.md").read_text()
        self.assertIn("tabstop now:", readme)
        self.assertNotIn("tabstop stopped:", readme)
        self.assertIn("tabstop now: ", reference)
        self.assertIn("`stopped:` is still read as `now:`", reference)


if __name__ == "__main__":
    unittest.main()

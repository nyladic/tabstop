"""`tabstop status` shows a short trail first, and the section flags show the newest few."""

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
from test_cli import RECENT
from test_status import StatusScreen


class ShortStatus(StatusScreen):
    def notes(self, count, session="s1", at=RECENT, cwd=None, prefix="step"):
        folder = cwd or self.dir / "shop"
        if not folder.exists():
            self.repo()
        file = FakeSession(self.root, session, cwd=str(folder), at=at)
        for number in range(count):
            file.ai(f"tabstop now: {prefix} {number} done")
        return folder

    def test_status_shows_recent_now_notes_from_latest_session(self):
        self.notes(6)
        out = self.lines()
        body = [line for line in out if line.strip()]
        self.assertLessEqual(len(body), 7)
        text = "\n".join(out)
        for number in (5, 4, 3, 2):
            self.assertIn(f"step {number} done", text)
        for number in (1, 0):
            self.assertNotIn(f"step {number} done", text)
        self.assertLess(text.index("step 5 done"), text.index("step 2 done"))
        self.assertIn("--progress", text)
        self.assertNotIn("commit number", text)

    def test_progress_window_and_stable_order(self):
        self.notes(3, session="old", at=RECENT - timedelta(days=3), prefix="old")
        self.notes(2, session="new", at=RECENT - timedelta(hours=1), prefix="new")
        first = "\n".join(self.lines())
        self.assertEqual(first, "\n".join(self.lines()))
        self.assertIn("new 1 done", first)
        self.assertNotIn("old 2 done", first)
        full = "\n".join(self.lines("--progress"))
        self.assertLess(full.index("new 1 done"), full.index("new 0 done"))
        self.assertLess(full.index("new 0 done"), full.index("old 2 done"))

    def test_an_old_session_still_shows_its_latest_four_with_their_day(self):
        self.notes(6, at=RECENT - timedelta(days=9))
        out = "\n".join(self.lines())
        self.assertIn("step 5 done", out)
        self.assertIn("step 2 done", out)
        self.assertNotIn("step 1 done", out)
        self.assertNotIn("today", out)

    def test_status_attention_names_source_project(self):
        from test_runs import PYTEST_BAD, call, result

        folder = self.notes(1)
        file = FakeSession(self.root, "t", cwd=str(folder), at=RECENT)
        file.tool_edit("Edit", f"{folder}/f.py")
        call(file, "pytest -q", "t1")
        result(file, "t1", PYTEST_BAD, error=True)
        out = self.lines()
        needs = [line for line in out if line.startswith("needs you")]
        self.assertEqual(len(needs), 1)
        self.assertIn("shop", needs[0])
        self.assertIn("today", needs[0])

    def test_section_flags_are_capped_until_all(self):
        self.busy(decisions=8, rules=7, commits=8)
        for flag, word, total in (
            ("--decisions", "decision number", 8),
            ("--rules", "rule number", 7),
            ("--commits", "commit number", 8),
        ):
            capped = "\n".join(self.lines(flag))
            self.assertEqual(capped.count(word), 5, flag)
            self.assertIn(f"and {total - 5} more in tabstop status shop {flag}", capped)
            full = "\n".join(self.lines(flag, "--all"))
            self.assertEqual(full.count(word), total, flag)
            self.assertNotIn("more in", full)

    def test_progress_and_problems_flags_cap_at_five(self):
        self.notes(8)
        out = "\n".join(self.lines("--progress"))
        self.assertEqual(out.count(" done"), 5)
        self.assertIn("and 3 more in tabstop status shop --progress", out)
        self.assertEqual(out.count(" done"), 5)
        self.assertEqual("\n".join(self.lines("--progress", "--all")).count(" done"), 8)
        self.assertIn("Tabstop · status · shop", "\n".join(self.lines("--problems")))

    def test_more_line_counts_the_sections(self):
        self.busy(decisions=8, rules=7, commits=8)
        text = "\n".join(self.lines())
        more = next(line for line in text.splitlines() if line.startswith("more"))
        for part in ("8 --decisions", "7 --rules", "--commits", "--all"):
            self.assertIn(part, more)

    def test_a_second_session_today_is_pointed_at(self):
        self.notes(2, session="a", at=RECENT - timedelta(hours=3), prefix="other")
        self.notes(1, session="b", prefix="mine")
        text = "\n".join(self.lines())
        self.assertIn("mine 0 done", text)
        self.assertNotIn("other 1 done", text)
        self.assertIn("another session", text)

    def test_status_json_and_card_remain_unchanged(self):
        self.notes(6)
        data = json.loads(self.run_tabstop("status", "shop", "--json", "--rich").stdout)
        self.assertEqual(len(data["state"]), 1)
        self.assertIn("step 5 done", data["state"][0]["text"])
        self.assertEqual(
            self.run_tabstop("status", "shop", "--json").stdout,
            self.run_tabstop("status", "shop", "--progress", "--json").stdout,
        )


if __name__ == "__main__":
    unittest.main()

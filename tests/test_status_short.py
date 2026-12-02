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

    def test_all_alone_lists_every_progress_note(self):
        self.notes(6)
        self.assertIn("--all for everything", "\n".join(self.lines()))
        out = "\n".join(self.lines("--all"))
        for number in range(6):
            self.assertEqual(out.count(f"step {number} done"), 1, number)

    def test_one_reply_keeps_its_note_order_whatever_the_ids(self):
        folder = self.repo()
        file = FakeSession(self.root, "s1", cwd=str(folder), at=RECENT)
        file.ai("\n".join(f"tabstop now: step {n} done" for n in range(6)), uuid="reply-one")
        for flag, wanted in ((None, (5, 4, 3, 2)), ("--progress", (5, 4, 3, 2, 1))):
            text = "\n".join(self.lines(*([flag] if flag else [])))
            seen = [n for n in range(6) if f"step {n} done" in text]
            self.assertEqual(seen, sorted(wanted), flag)
            at = [text.index(f"step {n} done") for n in wanted]
            self.assertEqual(at, sorted(at), flag)

    def test_problems_show_the_newest_five_with_the_rest_counted(self):
        folder = self.repo()
        file = FakeSession(self.root, "s1", cwd=str(folder), at=RECENT, step=timedelta(minutes=1))
        for number in range(8):
            file.ai(f"tabstop decided: ok {number}\nsome text {number}")
        out = "\n".join(self.lines("--problems"))
        found = [n for n in range(8) if f"ok {n})" in out]
        self.assertEqual(found, [3, 4, 5, 6, 7], out)
        self.assertIn("and 3 more in tabstop status shop --problems --all", out)
        full = "\n".join(self.lines("--problems", "--all"))
        self.assertEqual([n for n in range(8) if f"ok {n})" in full], list(range(8)))
        self.assertLess(full.index("ok 7)"), full.index("ok 0)"))

    def test_problems_include_the_tests_that_need_you(self):
        folder = self.notes(1)
        file = FakeSession(self.root, "t", cwd=str(folder), at=RECENT)
        file.tool_edit("Edit", f"{folder}/f.py")
        self.assertIn("needs you", "\n".join(self.lines()))
        for extra in ((), ("--all",)):
            out = "\n".join(self.lines("--problems", *extra))
            self.assertIn("tests not run since 1 file changed", out, extra)

    def test_overflow_commands_list_the_rest(self):
        self.notes(7)
        out = "\n".join(self.lines("--progress"))
        self.assertIn("and 2 more in tabstop status shop --progress --all", out)
        self.assertEqual("\n".join(self.lines("--progress", "--all")).count(" done"), 7)

    def test_test_overflow_keeps_with_unclear(self):
        self.notes(1)
        self.add_runs("shop", ["unclear"] * 8)
        out = "\n".join(self.lines("--tests", "--with-unclear"))
        more = [line for line in out.splitlines() if "more in" in line]
        self.assertEqual(len(more), 1, out)
        command = more[0].split("more in ")[1].split()
        self.assertEqual(command[:3], ["tabstop", "status", "shop"])
        self.assertIn("--with-unclear", command[3:])
        shown = "\n".join(self.lines(*command[3:]))
        self.assertEqual(shown.count("unittest"), 8, shown)

    def test_more_line_counts_the_sections(self):
        self.busy(decisions=8, rules=7, commits=8)
        text = "\n".join(self.lines())
        more = next(line for line in text.splitlines() if line.startswith("more"))
        for part in ("8 --decisions", "7 --rules", "--commits", "--all"):
            self.assertIn(part, more)

    def test_more_row_never_splits_a_count_or_the_way_to_everything(self):
        from test_output import plain

        self.busy(decisions=8, rules=7, commits=8)
        for columns in (50, 60, 70, 110):
            out = plain(self.run_tty("status", "shop", columns=columns))
            self.assertNotRegex(out, r"\d,?\n +--", columns)
            self.assertNotRegex(out, r"\band\n +--all", columns)
            self.assertNotRegex(out, r"--all\n +for everything", columns)
            self.assertIn("8 --decisions,", " ".join(out.split()))
            self.assertIn("and --all for everything", " ".join(out.split()))

    def test_messages_since_the_newest_note_are_said_under_it(self):
        folder = self.notes(2)
        file = FakeSession(self.root, "later", cwd=str(folder), at=RECENT + timedelta(minutes=30))
        file.typed("one more thing")
        file.typed("and another")
        text = "\n".join(self.lines())
        self.assertIn("2 messages from you since this note", text)
        self.assertNotIn("1 messages", text)

    def test_no_messages_line_when_nothing_was_typed_after_the_note(self):
        self.notes(2)
        self.assertNotIn("from you since", "\n".join(self.lines()))

    def test_uncommitted_files_get_a_changed_row_between_needs_you_and_more(self):
        folder = self.notes(1)
        (folder / "a.txt").write_text("x")
        (folder / "b.txt").write_text("y")
        lines = self.lines()
        rows = [line[:12].strip() for line in lines if line[:1].isalpha() and line[:12].strip()]
        self.assertEqual(rows[-2:], ["changed", "more"], lines)
        self.assertIn("changed     2 uncommitted files on main", lines)

    def test_a_clean_checkout_has_no_changed_row(self):
        self.notes(1)
        self.assertNotIn("changed", "\n".join(self.lines()))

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
        plain = json.loads(self.run_tabstop("status", "shop", "--json").stdout)
        flagged = json.loads(self.run_tabstop("status", "shop", "--progress", "--json").stdout)
        for document in (plain, flagged):
            self.assertRegex(document.pop("as_of"), r"^\d{4}-\d\d-\d\dT")  # the one clock field
        self.assertEqual(plain, flagged)


if __name__ == "__main__":
    unittest.main()

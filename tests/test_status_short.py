"""`tabstop status` shows a short trail first, and the section flags show the newest few."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import re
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
        self.assertLessEqual(len(body), 9)
        text = "\n".join(out)
        for number in (5, 4, 3, 2):
            self.assertIn(f"step {number} done", text)
        for number in (1, 0):
            self.assertNotIn(f"step {number} done", text)
        self.assertLess(text.index("step 5 done"), text.index("step 2 done"))
        self.assertIn("Earlier today", text)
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
        file.typed("go")
        file.tool_edit("Edit", f"{folder}/f.py")
        call(file, "pytest -q", "t1")
        result(file, "t1", PYTEST_BAD, error=True)
        out = self.lines()
        self.assertEqual(out[0], "shop")
        self.assertIn("state     needs you", out)
        self.assertEqual(out.count("Needs you"), 1)
        self.assertIn("1. Tests not run since 1 file changed (f.py). Run the tests.", out)

    def test_section_flags_are_capped_until_all(self):
        self.busy(decisions=8, rules=7, commits=8)
        for flag, word, total in (
            ("--decisions", "decision number", 8),
            ("--rules", "rule number", 7),
            ("--commits", "commit number", 8),
        ):
            capped = "\n".join(self.lines(flag))
            self.assertEqual(capped.count(word), 5, flag)
            self.assertRegex(
                capped, rf"{total - 5} more (notes|commits) with tabstop status shop {flag} --all\."
            )
            full = "\n".join(self.lines(flag, "--all"))
            self.assertEqual(full.count(word), total, flag)
            self.assertNotRegex(full, r"\d+ more (notes|commits)")

    def test_progress_and_problems_flags_cap_at_five(self):
        self.notes(8)
        out = "\n".join(self.lines("--progress"))
        self.assertEqual(out.count(" done"), 5)
        self.assertIn("3 more notes with tabstop status shop --progress --all.", out)
        self.assertEqual(out.count(" done"), 5)
        self.assertEqual("\n".join(self.lines("--progress", "--all")).count(" done"), 8)

    def test_all_alone_lists_every_progress_note(self):
        self.notes(6)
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

    def seed_problems(self, count):
        folder = self.repo()
        file = FakeSession(self.root, "s1", cwd=str(folder), at=RECENT, step=timedelta(minutes=1))
        for number in range(count):
            file.ai(f"tabstop decided: ok {number}\nsome text {number}")

    def test_problems_show_the_newest_five_with_the_rest_counted(self):
        self.seed_problems(8)
        out = "\n".join(self.lines("--problems"))
        self.assertEqual([n for n in range(8) if f"ok {n})" in out], [3, 4, 5, 6, 7], out)
        self.assertIn("3 more problems with tabstop status shop --problems --all.", out)
        full = "\n".join(self.lines("--problems", "--all"))
        self.assertEqual([n for n in range(8) if f"ok {n})" in full], list(range(8)))
        self.assertLess(full.index("ok 7)"), full.index("ok 0)"))
        self.assertNotIn("more problem", full)

    def test_a_problem_past_the_cap_is_counted_in_the_singular(self):
        self.seed_problems(6)
        self.assertIn(
            "1 more problem with tabstop status shop --problems --all.",
            "\n".join(self.lines("--problems")),
        )

    def test_problems_include_the_tests_that_need_you(self):
        folder = self.notes(1)
        file = FakeSession(self.root, "t", cwd=str(folder), at=RECENT)
        file.tool_edit("Edit", f"{folder}/f.py")
        self.assertIn("Needs you", "\n".join(self.lines()))
        for extra in ((), ("--all",)):
            out = "\n".join(self.lines("--problems", *extra))
            self.assertIn("Tests not run since 1 file changed", out, extra)
            self.assertEqual(out.splitlines()[-2:][0].strip() != "", True)

    def test_test_overflow_keeps_with_unclear(self):
        self.notes(1)
        self.add_runs("shop", ["unclear"] * 8)
        out = " ".join("\n".join(self.lines("--tests", "--with-unclear")).split())
        self.assertIn("3 more runs with tabstop status shop --tests --with-unclear --all.", out)
        shown = "\n".join(self.lines("--tests", "--with-unclear", "--all"))
        self.assertEqual(shown.count("unittest"), 8, shown)

    def test_hints_keep_a_command_whole_at_any_width(self):
        from test_output import plain

        self.busy(decisions=8, rules=7, commits=8)
        for columns in (20, 30, 40):
            out = plain(self.run_tty("status", "shop", "--decisions", columns=columns))
            line = next(x for x in out.splitlines() if "tabstop status shop" in x)
            self.assertIn("tabstop status shop --decisions --all", line, columns)

    def test_earlier_notes_from_yesterday_are_not_called_today(self):
        folder = self.repo()
        old = RECENT - timedelta(hours=20)
        if old.astimezone().date() == RECENT.astimezone().date():
            self.skipTest("the local day has no midnight in the last 20 hours")
        file = FakeSession(self.root, "s1", cwd=str(folder), at=old)
        file.ai("tabstop now: yesterday step")
        file.at = RECENT
        file.ai("tabstop now: today step")
        out = "\n".join(self.lines())
        self.assertIn("yesterday step", out)
        self.assertNotIn("Earlier today", out)
        self.assertIn("Earlier in that session", out)

    def test_long_commit_subjects_wrap_under_their_text_and_nothing_is_over_80(self):
        import subprocess

        folder = self.busy(commits=2)
        git = ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t"]
        for number in range(12):
            subject = f"perf(daemon): read held stores through their own pool number {number} " * 2
            subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", subject], check=True)
        self.env["COLUMNS"] = "80"
        out = self.run_tabstop("status", "shop", "--all").stdout
        over = [x for x in out.splitlines() if len(x) > 80]
        self.assertEqual(over, [])
        lines = out.splitlines()
        at = lines.index("Commits")
        first = lines[at + 1]
        self.assertRegex(first, r"^\d+\.\s+perf\(daemon\)")
        self.assertTrue(
            lines[at + 2].startswith(" " * (len(first) - len(first.lstrip("0123456789. "))))
        )
        self.assertRegex(" ".join(out.split()), r"(?:today|\d+ \w+) \u00b7 [0-9a-f]{7,}")

    def test_the_last_line_points_to_all_for_everything_else(self):
        self.busy(decisions=8, rules=7, commits=8)
        hint = self.lines()[-1]
        self.assertEqual(hint, "Every decision, rule, commit and test run with --all.")

    def test_the_hint_never_splits_the_way_to_everything(self):
        from test_output import plain

        self.busy(decisions=8, rules=7, commits=8)
        for columns in (30, 40, 50, 60, 110):
            out = plain(self.run_tty("status", "shop", columns=columns))
            self.assertNotRegex(out, r"with\n +--all", columns)
            self.assertIn("with --all.", " ".join(out.split()))

    def test_messages_since_the_newest_note_are_said_under_it(self):
        folder = self.notes(2)
        file = FakeSession(self.root, "later", cwd=str(folder), at=RECENT + timedelta(minutes=30))
        file.typed("one more thing")
        file.typed("and another")
        text = "\n".join(self.lines())
        self.assertIn("2 messages from you came after the newest of these notes.", text)
        self.assertNotIn("1 messages", text)

    def test_no_messages_line_when_nothing_was_typed_after_the_note(self):
        self.notes(2)
        self.assertNotIn("from you since", "\n".join(self.lines()))

    def test_uncommitted_files_get_a_changes_line_in_the_header(self):
        folder = self.notes(1)
        (folder / "a.txt").write_text("x")
        (folder / "b.txt").write_text("y")
        lines = self.lines()
        self.assertEqual(
            lines[:4],
            ["shop", "stopped   today", "branch    main", "changes   2 files not committed"],
        )

    def test_a_clean_checkout_has_no_changes_line(self):
        self.notes(1)
        self.assertNotIn("changes ", "\n".join(self.lines()))

    def test_a_second_session_today_is_pointed_at(self):
        self.notes(2, session="a", at=RECENT - timedelta(hours=3), prefix="other")
        self.notes(1, session="b", prefix="mine")
        text = "\n".join(self.lines())
        self.assertIn("mine 0 done", text)
        self.assertNotIn("other 1 done", text)
        self.assertNotIn("other 0 done", text)
        # the pointer to them stays, as a grey line that names the command
        self.assertIn(
            "2 notes from another session today. To read them, run tabstop status shop --progress.",
            " ".join(text.split()),
        )
        self.assertIn("other 1 done", "\n".join(self.lines("--progress")))

    def test_one_note_from_another_session_is_said_in_the_singular(self):
        self.notes(1, session="a", at=RECENT - timedelta(hours=3), prefix="other")
        self.notes(1, session="b", prefix="mine")
        self.assertIn(
            "1 note from another session today. To read it, run tabstop status shop --progress.",
            " ".join(" ".join(self.lines()).split()),
        )

    def test_no_pointer_when_one_session_wrote_the_notes(self):
        self.notes(3)
        self.assertNotIn("another session", "\n".join(self.lines()))

    def test_status_json_and_card_remain_unchanged(self):
        self.notes(6)
        data = json.loads(self.run_tabstop("status", "shop", "--json", "--rich").stdout)
        self.assertEqual(len(data["state"]), 1)
        self.assertIn("step 5 done", data["state"][0]["text"])
        # the document is stamped with the second it was made, so a second boundary between the
        # two runs is not a difference
        stamp = re.compile(r'"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"')
        self.assertEqual(
            stamp.sub("0", self.run_tabstop("status", "shop", "--json").stdout),
            stamp.sub("0", self.run_tabstop("status", "shop", "--progress", "--json").stdout),
        )


if __name__ == "__main__":
    unittest.main()

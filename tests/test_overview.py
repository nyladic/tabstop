"""The first screen: rows with nothing to say leave the table, the user's words are never echoed,
headline counts lead somewhere,
housekeeping is not a problem, state notes say how old they are, and test runs have plain labels."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake import FakeSession
from tabstop.core import testparse
from tabstop.render import card, delta, notes
from tabstop.render import git as render_git
from tabstop.render import overview as render_overview
from tabstop.store import connection, ingest, meta
from test_cli import RECENT
from test_output import Screen, plain
from v2kit import short_date


def assert_contiguous(case, lines, want):
    """Whole lines, in a row, with nothing before the first or after the last."""
    case.assertTrue(all(line == line.rstrip() for line in want), want)
    found = any(lines[at : at + len(want)] == want for at in range(len(lines)))
    case.assertTrue(found, f"{want} not in {lines}")


class Overview(Screen):
    def add_problem(self, kind, detail="a detail", session="s1"):
        self.run_tabstop()
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        db.execute("BEGIN IMMEDIATE")
        ingest.record_problem(db, session, kind, detail, datetime.now(timezone.utc).isoformat())
        db.execute("COMMIT")

    def test_a_row_with_nothing_to_say_leaves_the_table(self):
        self.session().ai("tabstop state: building the reader")
        self.session("s2", cwd="/work/beta").typed("hello there")
        out = self.run_tabstop().stdout
        self.assertNotIn("beta", out)
        self.assertIn("\n1 more project with tabstop --all.\n", out)
        self.assertIn("beta", self.run_tabstop("--all").stdout)

    def test_the_users_last_words_are_never_row_text(self):
        self.session().ai("tabstop open: write docs")
        self.session("s2", cwd="/work/beta").typed("my secret words")
        for arguments in ((), ("--all",), ("--json",), ("--all", "--json")):
            self.assertNotIn("my secret words", self.run_tabstop(*arguments).stdout)
        self.assertNotIn("you said", self.run_tabstop("--all").stdout)

    def test_status_of_a_project_with_no_notes_does_not_echo_the_last_message(self):
        self.session().typed("only words")
        out = self.run_tabstop("status", "alpha", "--all").stdout
        self.assertNotIn("only words", out)
        self.assertEqual(
            out, "Nothing recorded for alpha yet. To see your projects, run tabstop.\n"
        )

    def test_pending_items_point_at_pending(self):
        self.session().ai("tabstop state: here\ntabstop open: write docs")
        lines = self.run_tabstop().stdout.splitlines()
        self.assertNotIn("Next, run", "\n".join(lines))
        self.assertNotIn("All pending", "\n".join(lines))

    def test_no_pending_items_no_pending_pointer(self):
        self.session().ai("tabstop state: here")
        out = self.run_tabstop().stdout
        self.assertTrue(out.startswith("Tabstop\n"), out)
        self.assertNotIn("tabstop todo", out)

    def test_housekeeping_kinds_are_one_set(self):
        self.assertEqual(set(notes.HOUSEKEEPING), {"rewritten", "changed-text", "session-mismatch"})

    def test_housekeeping_is_not_counted_coloured_or_listed(self):
        self.session().ai("tabstop state: here")
        for kind in ("rewritten", "changed-text", "session-mismatch"):
            self.add_problem(kind)
        out = self.run_tabstop().stdout
        self.assertIn("\nprojects  1\n", out)
        self.assertNotIn("problem", out.lower())
        status = self.run_tabstop("status", "alpha", "--all").stdout
        self.assertNotIn("PROBLEM", status)
        self.assertNotIn("Needs you", status)
        self.assertEqual(self.run_tabstop("--json").stdout.count('"problem_count": 0'), 1)
        everything = self.run_tabstop("status", "alpha", "--all").stdout
        self.assertIn("rewritten", everything)

    def test_housekeeping_alone_does_not_keep_a_row_on_the_table(self):
        self.session().ai("tabstop state: here")
        self.session("s2", cwd="/work/beta").typed("hello")
        self.add_problem("rewritten", session="s2")
        self.assertNotIn("beta", self.run_tabstop().stdout)

    def test_housekeeping_is_not_on_the_session_start_card(self):
        self.session().ai("tabstop state: here")
        self.add_problem("rewritten", "init-x.jsonl was rewritten before byte 7")
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        self.assertNotIn("PROBLEM rewritten", card.card(db, "alpha"))
        top = meta.max_seq(db)
        self.assertEqual(delta.source_problem_lines(db, ("s1",), 0, top), [])

    def test_a_note_format_problem_stays_off_the_card(self):
        self.session().ai("tabstop state: here\ntabstop decided broken format")
        db = connection.connect(self.db_path)
        self.run_tabstop()
        self.addCleanup(db.close)
        self.assertNotIn("bad-line", card.card(db, "alpha"))  # the next prompt tells the writer

    def status_lines(self, *arguments):
        return self.run_tabstop("status", "shop", "--all", *arguments).stdout.splitlines()

    def test_the_since_line_counts_from_the_stopped_note_it_sits_under(self):
        # Later item 44. A message after the stopped note was hidden when a decision came later,
        # so the line under the stopped note said nothing new since this note.
        s = self.session()
        s.ai("tabstop state: the reader is done")
        s.typed("now add the writer")
        s.ai("tabstop decided: the writer uses one file, because it is simple")
        out = self.run_tabstop("status", "alpha", "--all").stdout
        self.assertIn("1 message from you came after this note.", out)
        self.assertNotIn("Nothing new since this note", out)

    def test_with_no_stopped_note_the_line_names_the_newest_note(self):
        # Later item 44. With no stopped note on screen, a turn from before the newest note was
        # counted as if it came after, and work with no note was not said at all.
        s = self.session()
        s.typed("add a flag")
        s.tool_edit()
        s.ai("Added.")
        s.typed("decide")
        s.ai("tabstop decided: flags stay off by default, because it is safer")
        out = " ".join(self.run_tabstop("status", "alpha", "--all").stdout.split())
        self.assertIn("Nothing noted yet.", out)
        self.assertIn("1 turn used file tools with no note.", out)
        self.assertNotIn("this note", out)
        self.assertNotIn("1 message from you came after the newest note", out)

    def test_messages_after_the_newest_note_name_it_when_no_stopped_note_shows(self):
        s = self.session()
        s.ai("tabstop decided: flags stay off by default, because it is safer")
        s.typed("and now the next thing")
        out = " ".join(self.run_tabstop("status", "alpha", "--all").stdout.split())
        self.assertIn("1 message from you came after the newest note.", out)
        self.assertNotIn("this note", out)

    def test_with_only_a_decision_and_nothing_after_it_says_so_by_name(self):
        # Found in the 0.3.0 hand test. It said nothing new since this note under nothing noted yet.
        self.session().ai("tabstop decided: use one store, because it is simple")
        out = " ".join(self.run_tabstop("status", "alpha", "--all").stdout.split())
        self.assertIn("Nothing noted yet.", out)
        self.assertNotIn("since this note", out)

    def test_a_forgotten_stopped_note_does_not_set_the_cutoff(self):
        # The review of item 44 found that a forgotten newer stopped note still set the cutoff.
        import json

        s = self.session()
        s.ai("tabstop state: first part done")
        s.typed("now the second part")
        s.ai("tabstop state: second part done")
        rich = json.loads(self.run_tabstop("status", "alpha", "--json", "--rich").stdout)
        newer = next(n["id"] for n in rich["state"] if n["text"] == "second part done")
        self.assertEqual(self.run_tabstop("forget", newer, "--yes", tty=True).returncode, 0)
        out = " ".join(self.run_tabstop("status", "alpha", "--all").stdout.split())
        self.assertIn("first part done", out)
        self.assertIn("1 message from you came after this note.", out)

    def test_several_stopped_notes_name_the_newest_of_them(self):
        # The review of item 44 found that this note was unclear under several stopped notes.
        self.session("s1").ai("tabstop state: reader done")
        self.session("s2").ai("tabstop state: writer done")
        out = " ".join(self.run_tabstop("status", "alpha", "--all").stdout.split())
        self.assertIn("writer done.", out)  # the newest stopped note speaks for the project
        self.assertNotIn("since this note", out)

    def test_uncommitted_files_are_not_said_to_come_after_the_note(self):
        # The review of item 44 found the card and JSON said 1 uncommitted file since this note
        # for a file changed before the note.
        import json

        folder = self.repo(commits=1)
        (Path(folder) / "early.txt").write_text("changed before the note\n")
        self.session(cwd=str(folder)).ai("tabstop state: the reader is done")
        activity = json.loads(self.run_tabstop("status", "shop", "--json", "--rich").stdout)[
            "activity"
        ]
        self.assertIn("uncommitted file", activity)
        self.assertNotIn("uncommitted file since", activity)
        self.assertNotIn("uncommitted files since", activity)

    def test_one_commit_is_singular_and_the_full_view_says_it(self):
        folder = self.repo(commits=1)
        self.session(cwd=str(folder)).ai("tabstop state: ok")
        self.assertIn("1 commit came after this note.", self.status_lines())
        short = self.run_tabstop("status", "shop").stdout
        self.assertNotIn("came after", short)  # the short view says only what you typed

    def test_commits_and_messages_after_the_note_are_said_together(self):
        folder = self.repo(commits=3)
        s = self.session(cwd=str(folder))
        s.ai("tabstop state: ok")
        s.typed("and one more thing")
        self.assertIn("1 message from you and 3 commits came after this note.", self.status_lines())

    def test_a_folder_with_no_commit_at_all_says_nothing_came_after(self):
        folder = self.repo(commits=0)
        self.session(cwd=str(folder)).ai("tabstop state: ok")
        lines = self.status_lines()
        self.assertNotIn("came after", "\n".join(lines))
        self.assertNotIn("Commits unknown", "\n".join(lines))

    def test_every_status_line_fits_the_terminal_and_nothing_is_cut(self):
        folder = self.repo(commits=3)
        self.session(cwd=str(folder)).ai("tabstop state: " + "word " * 40)
        out = plain(self.run_tty("status", "shop", "--all", columns=60))
        self.assertEqual(out.count("word"), 40)
        self.assertEqual(out.count("commit number"), 3)
        self.assertTrue(all(len(line) <= 60 for line in out.splitlines()))
        self.assertNotIn("…", out)

    def test_status_names_the_branch_in_the_header(self):
        folder = self.repo()
        self.session(cwd=str(folder)).ai("tabstop state: ok")
        self.assertIn("branch    main", self.status_lines())


class Blocks(Screen):
    """One full block per project that has something to show, newest first."""

    def many(self, count=8, pending=False):
        for number in range(count):
            fake = FakeSession(
                self.root,
                f"s{number}",
                cwd=f"/work/proj{number}",
                at=RECENT - timedelta(hours=number),
            )
            fake.ai(
                f"tabstop state: state of project {number}"
                + (
                    "\ntabstop open: item one\ntabstop open: item two"
                    if pending and number == 6
                    else ""
                )
            )

    def points(self, *arguments):
        return self.run_tabstop(*arguments).stdout.splitlines()

    def test_blocks_are_separated_by_one_blank_line_and_nothing_is_padded(self):
        self.many(3)
        want = [
            "Tabstop",
            "date      " + self.points()[1][10:],
            "projects  3",
            "",
            "Where each project stopped",
            *[
                line
                for n in range(3)
                for line in (f"{n + 1}. proj{n}  today", f"   state of project {n}.")
            ],
            "",
            "See one project with tabstop status <name>.",
        ]
        self.assertEqual(self.points(), want)

    def test_every_project_is_a_full_point_not_a_compact_line(self):
        self.many(8)
        lines = self.points()
        for number in range(8):
            self.assertIn(f"{number + 1}. proj{number}  today", lines)
            self.assertIn(f"   state of project {number}.", lines)

    def test_all_gives_every_project_a_full_point(self):
        self.many(8)
        lines = self.points("--all")
        for number in range(8):
            self.assertIn(f"{number + 1}. proj{number}  today", lines)
            self.assertIn(f"   state of project {number}.", lines)

    def test_dates_say_today_yesterday_or_the_day(self):
        for name, days in (("week", 7), ("eight", 8), ("yest", 1)):
            FakeSession(self.root, name, cwd=f"/work/{name}", at=RECENT - timedelta(days=days)).ai(
                "tabstop state: x"
            )
        lines = self.points()
        for name, days in (("week", 7), ("eight", 8)):
            then = (RECENT - timedelta(days=days) + timedelta(minutes=1)).astimezone().date()
            self.assertTrue(any(x.endswith(f". {name}  {short_date(then)}") for x in lines), name)
        self.assertIn("1. yest  yesterday", lines)
        self.assertNotIn("quiet for", "\n".join(lines))

    def test_no_more_line_when_every_item_is_shown(self):
        self.many(3)
        self.assertNotIn("more:", self.run_tabstop().stdout)

    def test_json_keeps_its_keys(self):
        self.many(2)
        import json

        data = json.loads(self.run_tabstop("--json").stdout)
        self.assertEqual(
            set(data["projects"][0]),
            {
                "project",
                "last_active",
                "state",
                "problem_count",
                "from_init",
                "last_commit",
                "proof",
            },
        )


class TestLabels(Screen):
    def test_plain_labels(self):
        label = testparse.label
        self.assertEqual(
            [label(r) for r in testparse.RESULTS],
            [
                "passed",
                "failed",
                "passed (from output)",
                "failed (from output)",
                "no result in output",
            ],
        )

    def test_an_unclear_run_says_why_when_its_output_went_to_a_file(self):
        label = testparse.label
        self.assertEqual(
            label("unclear", "python3 -m unittest -q > /tmp/out.log 2>&1"), "output went to a file"
        )
        self.assertEqual(label("unclear", "pytest >> run.log"), "output went to a file")
        self.assertEqual(label("unclear", "pytest &> run.log"), "output went to a file")
        self.assertEqual(
            label("unclear", "python3 -m unittest discover -s tests 2>&1"), "no result in output"
        )
        self.assertEqual(label("unclear", "pytest > /dev/null 2>&1"), "no result in output")
        self.assertEqual(label("unclear", "pytest 2> err.log"), "no result in output")
        self.assertEqual(label("unclear", "echo '> x'; pytest"), "no result in output")
        self.assertEqual(label("passed", "pytest > out.log"), "passed")

    def test_a_filtered_unittest_summary_without_its_blank_line_is_read(self):
        """Real shape: a chain whose output Claude filtered with grep, so the blank line after Ran
        is gone."""
        call = testparse.recognise(
            "cd /work/x && python3 -m unittest discover -s tests 2>&1 | grep -E "
            "'Ran|OK|FAILED|^FAIL'"
        )
        failed = (
            "FAIL: test_a (mod.Class.test_a)\nRan 12 tests in 1.5s\nFAILED "
            "(failures=2)\nShell cwd was reset to /work/x"
        )
        passed = "Ran 12 tests in 1.5s\nOK (skipped=2)\nShell cwd was reset to /work/x"
        self.assertEqual(testparse.judge(call, False, failed), "output says failed")
        self.assertEqual(testparse.judge(call, False, passed), "output says passed")
        self.assertEqual(
            testparse.judge(call, False, "Ran 12 tests in 1.5s\nsomething else\nOK"), "unclear"
        )

    def test_status_shows_the_plain_labels(self):
        folder = self.repo()
        self.session(cwd=str(folder)).ai("tabstop state: here")
        self.add_runs("shop", ["output says passed", "unclear"])
        out = self.run_tabstop("status", "shop", "--all").stdout
        self.assertIn("\n1 runs with a result of 2.\n", out)
        self.assertNotIn("unclear", out)
        self.assertNotIn("output says", out)
        self.assertNotIn("Needs you", out)
        shown = self.run_tabstop("status", "shop", "--tests", "--with-unclear").stdout
        self.assertRegex(shown, r"(?m)^2\. python3 -m unittest  unclear · today$")
        self.assertNotIn("output says", shown)

    def test_display_command_drops_redirections(self):
        shown = testparse.display_command
        self.assertEqual(shown("python3 -m unittest 2>&1"), "python3 -m unittest")
        self.assertEqual(shown("pytest -q > /tmp/claude-1000/out.txt 2>&1"), "pytest -q")
        self.assertEqual(shown("make test >> log.txt"), "make test")
        self.assertEqual(shown("pytest 2>&1 | tail -5"), "pytest")
        self.assertEqual(shown("go test ./... | head -20"), "go test ./...")
        self.assertEqual(shown("pytest 2>/dev/null"), "pytest")

    def test_display_command_leaves_the_rest_alone(self):
        shown = testparse.display_command
        self.assertEqual(shown("python3 -m unittest -k a_b"), "python3 -m unittest -k a_b")
        self.assertEqual(shown("make test | grep ok"), "make test | grep ok")
        self.assertEqual(shown("echo 'a > b'"), "echo 'a > b'")
        self.assertEqual(shown("cd x && pytest > out"), "cd x && pytest")
        self.assertEqual(shown("> out"), "> out")

    def test_status_shows_the_command_without_the_redirection(self):
        folder = self.repo()
        self.session(cwd=str(folder)).ai("tabstop state: here")
        self.add_runs("shop", ["passed"])
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        db.execute(
            "UPDATE test_runs SET command = 'python3 -m unittest > /tmp/claude-1000/x.txt 2>&1'"
        )
        db.commit()
        out = self.run_tabstop("status", "shop", "--all").stdout
        self.assertNotIn("/tmp/claude-1000", out)
        self.assertEqual(
            db.execute("SELECT command FROM test_runs").fetchone()[0],
            "python3 -m unittest > /tmp/claude-1000/x.txt 2>&1",
        )


class Capping(unittest.TestCase):
    def test_a_project_that_needs_you_survives_the_cap_however_old_it_is(self):
        quiet = [
            {"project": f"q{n}", "needs": 0, "temporary": False, "empty": False, "scripts": False}
            for n in range(15)
        ]
        failing = {
            "project": "old",
            "needs": 1,
            "temporary": False,
            "empty": False,
            "scripts": False,
        }
        hidden, listed, capped = render_overview._split_entries(
            [*quiet, failing], render_overview.MAX_OVERVIEW, False
        )
        self.assertEqual(listed[0]["project"], "old")
        self.assertEqual(len(listed), 15)
        self.assertEqual((len(hidden), len(capped)), (0, 1))
        self.assertEqual(capped[-1]["project"], "q14")


class UnbornBranch(unittest.TestCase):
    def test_a_repository_with_no_commit_yet_still_names_its_branch(self):
        import subprocess
        import tempfile

        folder = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", "-b", "feature/landing-page", folder], check=True)
        self.assertEqual(render_git.branch_of(folder), "feature/landing-page")


if __name__ == "__main__":
    unittest.main()

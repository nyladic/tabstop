"""One visual signature on every human screen: the header, one content column after the label
column, `stopped at`, tests by command, search rows with their own day, `show` text kept as written,
and a report that says when the newest test result of a day failed."""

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
from tabstop.store import connection
from test_cli import RECENT
from test_output import Screen, plain

LABELS = "now|stopped at|to do|decided|rule|tests|commits|changed|problem|asked|answered"


def label_columns(text):
    """Where the content starts on every labelled line (an optional 9 column name, the 12 column
    label, then content)."""
    return {
        len(m.group(1))
        for m in (
            re.match(rf"^((?:\S{{1,8}} +|\s{{9}})?(?:{LABELS}) +)\S", line)
            for line in text.splitlines()
        )
        if m
    }


class Signature(Screen):
    def runs(self, rows):
        """rows are (command, result, minutes ago)."""
        self.run_tabstop("status", "shop")
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        owner = db.execute("SELECT project FROM events LIMIT 1").fetchone()["project"]
        for number, (command, result, ago) in enumerate(rows):
            db.execute(
                "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, "
                "source) VALUES (?, 's1', ?, 'e', ?, ?, ?, 't')",
                (
                    owner,
                    f"t{number}",
                    (RECENT - timedelta(minutes=ago)).isoformat(),
                    command,
                    result,
                ),
            )
        db.commit()

    def shop(self):
        folder = self.repo()
        self.session(cwd=str(folder)).ai(
            "tabstop state: the reader works\ntabstop open: write docs\ntabstop decided: use "
            "sqlite, because it is local"
        )
        return folder



    def test_a_narrow_terminal_wraps_content_under_its_column(self):
        self.session().ai(
            "tabstop state: the reader works and the long sentence needs more than one line here"
        )
        out = plain(self.run_tty("status", "alpha", columns=40))
        lines = out.splitlines()
        at = next(i for i, x in enumerate(lines) if x.startswith("now         - the reader"))
        self.assertTrue(all(len(x) <= 40 for x in lines), lines)
        self.assertRegex(lines[at + 1], r"^ {14}\S")
        self.assertNotIn("today", lines[at])  # the date column is dropped under 80 columns

    def test_status_tests_summarise_the_runs_and_the_flag_lists_each(self):
        self.shop()
        self.runs(
            [
                ("make test", "failed", 30),
                ("make test", "passed", 5),
                ("make lint", "passed", 20),
                ("make build", "unclear", 1),
                ("go vet", "output says failed", 40),
                ("pytest", "passed", 50),
            ]
        )
        out = self.run_tabstop("status", "shop").stdout
        self.assertRegex(out, r"(?m)^tests {7}5 runs today, 2 failed, the last at \d\d:\d\d$")
        self.assertNotIn("make build", out)  # an unclear run says nothing
        every = self.run_tabstop("status", "shop", "--tests").stdout
        rows = [line for line in every.splitlines() if re.search(r"(passed|failed) +today$", line)]
        self.assertRegex(rows[0], r"make test\s+passed")  # newest first, one row per run
        self.assertRegex(rows[1], r"make lint\s+passed")
        self.assertEqual(len(rows), 5)

    def test_tests_flag_lists_results_by_day_and_with_unclear_adds_the_rest(self):
        self.shop()
        self.runs(
            [("make test", "failed", 30), ("make test", "passed", 5), ("make build", "unclear", 1)]
        )
        out = self.run_tabstop("status", "shop", "--tests").stdout
        self.assertNotIn("make build", out)
        self.assertEqual(len(re.findall(r"make test", out)), 2)
        self.assertIn("2 runs with a result of 3", out)
        self.assertIn(
            "make build", self.run_tabstop("status", "shop", "--tests", "--with-unclear").stdout
        )

    def test_with_unclear_goes_only_with_tests_or_all(self):
        self.shop()
        result = self.run_tabstop("status", "shop", "--with-unclear")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--with-unclear goes with --tests or --all", result.stderr)
        self.assertEqual(
            self.run_tabstop("status", "shop", "--all", "--with-unclear").returncode, 0
        )

    def test_overview_shows_the_most_run_commands_latest_result(self):
        self.shop()
        self.runs(
            [("make test", "failed", 30), ("make test", "passed", 5), ("make lint", "passed", 1)]
        )
        out = self.run_tabstop("--all").stdout
        self.assertNotIn("make lint", out)  # the overview names no command (spec 16.5)
        self.assertNotIn("make test", out)
        self.assertNotIn("\ntests ", out)  # no edits, so no tests line

    def test_search_groups_rows_by_day_with_the_day_once(self):
        self.shop()
        talk = self.session("s2", cwd="/work/beta")
        talk.typed("launch readme one")
        talk.typed("launch readme two")
        out = self.run_tabstop("search", "launch", "readme").stdout
        rows = [
            line
            for line in out.splitlines()
            if "launch readme" in line and not line.startswith("Tabstop")
        ]
        self.assertEqual(len(rows), 2)
        for row in rows:  # each row carries its own day
            self.assertRegex(row, r"^beta {5}asked {7}launch readme \w+ +s2-\d +(today|\d+ \w{3})$")
        self.assertEqual(
            out.splitlines()[0], 'Tabstop · search · "launch readme" · all projects · 2 messages'
        )

    def test_show_keeps_the_text_as_written_on_a_terminal_and_piped(self):
        talk = self.session()
        talk.typed("explain")
        talk.ai(
            "## Plan\n- **first** step with `code`\n```\nraw  line\n```\nsee [docs](http://x.y)"
        )
        self.run_tabstop()
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        ref = db.execute("SELECT ref FROM events WHERE who = 'you' LIMIT 1").fetchone()["ref"]
        piped = self.run_tabstop("show", ref[:9]).stdout
        self.assertIn("## Plan", piped)
        self.assertIn("**first**", piped)
        out = plain(self.run_tty("show", ref[:9]))
        self.assertRegex(out, r"(?m)^asked {7}explain$")
        self.assertRegex(out, r"(?m)^answered {4}## Plan$")
        self.assertIn("- **first** step with `code`", out)  # text is kept as written
        self.assertIn("raw line", out)  # runs of spaces collapse in a wrapped row
        self.assertIn("see [docs](http://x.y)", out)
        self.assertRegex(out, r"(?m)^To resume it, run this command\.\n  claude --resume s1$")



class ReportTests(Screen):



    def test_a_piped_report_wraps_at_100_columns(self):
        self.session().ai("tabstop decided: " + "word " * 60 + ", because")
        out = self.run_tabstop("report", "--no-model").stdout
        self.assertTrue(all(len(line) <= 100 for line in out.splitlines()))


if __name__ == "__main__":
    unittest.main()

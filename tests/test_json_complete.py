"""status --json --rich, status --all and tabstop --json keep the promises reference.md makes."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import subprocess
import sys
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake import FakeSession
from test_cli import RECENT
from test_output import Screen


class RichStatus(Screen):
    def commit(self, folder, subject):
        git = ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", subject], check=True)

    def test_rich_status_lists_every_run_and_every_commit_with_its_day(self):
        folder = self.repo(commits=8)
        self.session(cwd=str(folder)).ai("tabstop state: here")
        self.add_runs("shop", ["failed"] * 4 + ["passed"] * 3)
        self.commit(folder, "after the note")
        data = json.loads(self.run_tabstop("status", "shop", "--json", "--rich").stdout)
        self.assertEqual(len(data["tests"]), 7)
        self.assertEqual(set(data["tests"][0]), {"at", "result", "command"})
        self.assertEqual(len(data["commits"]), 9)
        self.assertTrue(
            all(set(c) == {"sha", "subject", "at"} and c["at"] for c in data["commits"])
        )

    def test_rich_status_gives_commits_for_a_project_with_no_notes(self):
        folder = self.repo(commits=3)
        self.session(cwd=str(folder)).typed("hello")
        data = json.loads(self.run_tabstop("status", "shop", "--json", "--rich").stdout)
        self.assertEqual(len(data["commits"]), 3)

    def test_all_lists_every_test_command_as_tests_does(self):
        folder = self.repo()
        self.session(cwd=str(folder)).ai("tabstop state: here")
        self.add_runs("shop", ["failed", "passed", "passed"])
        rows = lambda out: [x for x in out.splitlines() if "python3 -m unittest" in x]  # noqa: E731
        every = rows(self.run_tabstop("status", "shop", "--tests").stdout)
        self.assertEqual(len(every), 3)
        self.assertEqual(rows(self.run_tabstop("status", "shop", "--all").stdout), every)


class OverviewJson(Screen):
    def names(self, *arguments):
        data = json.loads(self.run_tabstop(*arguments, "--json").stdout)
        return [p["project"] for p in data["projects"]], data

    def test_json_hides_what_the_text_hides(self):
        self.session().ai("tabstop state: building")
        self.session("s2", cwd="/work/beta").typed("hello there")
        self.assertEqual(self.names()[0], ["alpha"])
        self.assertEqual(self.names("--all")[0], ["beta", "alpha"])

    def test_json_puts_a_project_that_needs_you_first_as_the_text_does(self):
        for number in range(3):
            fake = FakeSession(
                self.root,
                f"s{number}",
                cwd=f"/work/p{number}",
                at=RECENT - timedelta(hours=number),
            )
            fake.ai("tabstop state: here")
            if number == 2:
                fake.typed("add it")
                fake.tool_edit()
                fake.ai("Added.")
        text = self.run_tabstop().stdout
        listed, _ = self.names()
        self.assertEqual(listed[0], "p2")
        self.assertRegex(text, r"(?m)^1\. p0  ")  # the text lists projects most recent first

    def test_all_lifts_the_cap_in_json_too(self):
        for number in range(17):
            FakeSession(
                self.root, f"s{number}", cwd=f"/work/q{number}", at=RECENT - timedelta(hours=number)
            ).ai("tabstop state: here")
        capped, data = self.names()
        self.assertEqual((len(capped), data["older_not_shown"]), (15, 2))
        everything, data = self.names("--all")
        self.assertEqual((len(everything), data["older_not_shown"]), (17, 0))


if __name__ == "__main__":
    unittest.main()

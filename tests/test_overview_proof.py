"""The overview's Tests row says what status says about a project."""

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

from test_output import Screen
from test_proof import BAD, Proof, stale

ESCAPE = "\x1b["
UNRUN = "tests not run since 1 file changed (f.py)"
COLOUR = re.compile(r"\x1b\[[0-9;]*m")


class OverviewProof(Proof, Screen):
    def row_text(self, text: str) -> str:
        """The overview's proof sentence: its Needs you item, the lines joined, lower case."""
        lines = text.splitlines()
        found = [i for i, x in enumerate(lines) if re.match(r"^   Tests ", x)]
        self.assertTrue(found, "no proof sentence in:\n" + text)
        rows = [lines[found[0]].strip()]
        for line in lines[found[0] + 1 :]:
            if not line.startswith("   ") or not line.strip():
                break
            rows.append(line.strip())
        item = re.sub(r" Run (the tests|them again)\.$", "", " ".join(rows)).rstrip(".")
        return item[0].lower() + item[1:]

    def edited_then(self, outcome):
        s = self.make()
        s.typed("start")
        s.ai("tabstop state: building the reader")
        self.edit(s)
        if outcome == "unrun":
            return s, None
        return s, self.run_tests(s, ok=outcome != "failed")

    def test_ok_project_says_nothing_about_proof(self):
        self.edited_then("ok")
        out = self.run_tabstop().stdout
        self.assertNotIn("Needs you", out)
        self.assertNotIn("Tests ", out)

    def test_stale_project_shows_the_stale_line(self):
        s, (shown, _) = self.edited_then("ok")
        self.edit(s, "g.py")
        self.assertEqual(self.row_text(self.run_tabstop().stdout), stale("g.py", shown))

    def test_failed_project_shows_the_failed_line(self):
        _, (shown, _) = self.edited_then("failed")
        self.assertEqual(self.row_text(self.run_tabstop().stdout), BAD.format(shown))

    def test_unrun_project_shows_the_unrun_line(self):
        self.edited_then("unrun")
        self.assertEqual(self.row_text(self.run_tabstop().stdout), UNRUN)

    def test_overview_row_equals_the_status_row(self):
        s, _ = self.edited_then("ok")
        self.edit(s, "g.py")
        self.assertEqual(self.row_text(self.run_tabstop().stdout), self.proof_rows()[0])

    def test_a_project_without_edits_keeps_its_last_run_row(self):
        s = self.make()
        s.typed("start")
        s.ai("tabstop state: building the reader")
        self.run_tests(s)
        self.assertEqual(self.proof_rows(), [])
        out = self.run_tabstop().stdout
        self.assertNotIn("Needs you", out)
        self.assertIn("1. alpha  today\n   building the reader.", out)

    def test_proof_row_fits_80_and_100_and_pipes(self):
        s, _ = self.edited_then("ok")
        for name in ("a_rather_long_module_name.py", "another_long_name.py", "third_file.py"):
            self.edit(s, name)
        for columns in (80, 100):
            out = self.run_tty(columns=columns)
            for line in out.splitlines():
                self.assertLessEqual(len(COLOUR.sub("", line)), columns, line)
            self.assertIn("Tests not run since", " ".join(COLOUR.sub("", out).split()))
        piped = self.run_tabstop().stdout
        self.assertNotIn("\x1b", piped)
        self.assertTrue(all(len(line) <= 100 for line in piped.splitlines()))
        self.assertIn("Tests not run since", " ".join(piped.split()))

    def test_the_proof_sentence_reads_whole_once_the_colour_is_stripped(self):
        s, _ = self.edited_then("ok")
        self.edit(s, "g.py")
        for arguments in ((), ("status", "alpha")):
            out = self.run_tty(*arguments)
            plain = " ".join(COLOUR.sub("", out).split())
            self.assertIn("Tests not run since 1 file changed (g.py). Run the tests.", plain)

    def test_overview_json_carries_the_proof(self):
        s, _ = self.edited_then("ok")
        self.edit(s, "g.py")
        data = json.loads(self.run_tabstop("--json").stdout)
        check = self.object()[0]
        del check["version"], check["project"]
        self.assertEqual(data["projects"][0]["proof"], check)
        self.assertEqual(data["projects"][0]["proof"]["state"], "stale")


if __name__ == "__main__":
    unittest.main()

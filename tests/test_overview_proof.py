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
from test_proof import BAD, FINE, Proof, stale

ESCAPE = "\x1b["
UNRUN = "tests not run since 1 file changed (f.py)"
COLOUR = re.compile(r"\x1b\[[0-9;]*m")


class OverviewProof(Proof, Screen):
    def row_text(self, text: str) -> str:
        """The overview's proof sentence: its "!" or tests row, its wrapped lines joined."""
        lines = text.splitlines()
        found = [i for i, x in enumerate(lines) if re.match(r"^ {9}(!|tests) {2,}\S", x)]
        self.assertTrue(found, "no proof row in:\n" + text)
        at = found[0]
        rows = [re.sub(r"^ {9}(!|tests) +", "", lines[at])]
        for line in lines[at + 1 :]:
            if not line.startswith(" " * 21) or not line.strip():
                break
            rows.append(line.strip())
        return " ".join(rows)

    def edited_then(self, outcome):
        s = self.make()
        s.typed("start")
        s.ai("tabstop state: building the reader")
        self.edit(s)
        if outcome == "unrun":
            return s, None
        return s, self.run_tests(s, ok=outcome != "failed")

    def test_ok_project_shows_the_proof_line(self):
        _, (shown, _) = self.edited_then("ok")
        self.assertEqual(self.row_text(self.run_tabstop().stdout), FINE.format(shown))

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
        self.assertEqual(self.row_text(self.run_tabstop().stdout), self.proof_rows()[0].rstrip())

    def test_a_project_without_edits_keeps_its_last_run_row(self):
        s = self.make()
        s.typed("start")
        s.ai("tabstop state: building the reader")
        self.run_tests(s)
        self.assertEqual(self.proof_rows(), [])
        out = self.run_tabstop().stdout
        self.assertNotRegex(out, r"(?m)^ {9}(!|tests) ")
        self.assertIn("now         - ", out)

    def test_proof_row_fits_80_and_100_and_pipes(self):
        s, _ = self.edited_then("ok")
        for name in ("a_rather_long_module_name.py", "another_long_name.py", "third_file.py"):
            self.edit(s, name)
        for columns in (80, 100):
            out = self.run_tty(columns=columns)
            for line in out.splitlines():
                self.assertLessEqual(len(COLOUR.sub("", line)), columns, line)
            self.assertIn("tests not run since", " ".join(COLOUR.sub("", out).split()))
        piped = self.run_tabstop().stdout
        self.assertNotIn("\x1b", piped)
        self.assertTrue(all(len(line) <= 100 for line in piped.splitlines()))
        self.assertIn("tests not run since", " ".join(piped.split()))

    def test_proof_rows_carry_no_colour(self):
        s, _ = self.edited_then("ok")
        self.edit(s, "g.py")
        for arguments in ((), ("status", "alpha")):
            out = self.run_tty(*arguments)
            self.assertIn("tests not run since 1 file changed (g.py)", " ".join(out.split()))
            self.assertIsNone(re.search(r"\x1b\[(?:[0-9;]*;)?(?:3[0-7]|9[0-7]|38)[0-9;]*m", out))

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

"""The real hook command prints both new lines from a transcript and a checkout (card S2)."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sys
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake import FakeSession
from smalllib import GIT_START, RUN_START, Small
from test_runs import PYTEST_BAD, call, result


class EndToEnd(Small):
    def test_hook_prints_both_lines_end_to_end(self):
        folder = self.messy()
        work = FakeSession(
            self.root, "e2e", cwd=str(folder), folder="alpha", at=self.now - timedelta(minutes=20)
        )
        work.typed("go")
        call(work, "pytest -q", "p1")
        result(work, "p1", PYTEST_BAD, error=True)
        code, card = self.hook_process(folder, session="e2e", transcript_path=str(work.path))
        self.assertEqual(code, 0)
        self.assertIn("Tabstop", card)
        self.assertRegex(self.only_line(card, RUN_START), r"run failed .*, from `pytest -q`\.$")
        self.assertEqual(
            self.lines(card, GIT_START),
            ["! Git shows 1 uncommitted file, 1 commit on no remote branch and a detached HEAD."],
        )


if __name__ == "__main__":
    unittest.main()

"""The last fixes before release: the standup help shows today, and status counts as done only the
tasks a done note finished, by the rule standup and report use."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake import FakeSession
from tabstop.cli import help
from tabstop.core.notes import note_ref
from test_cli import RECENT
from test_output import Screen




class StatusDone(Screen):
    def setUp(self):
        super().setUp()
        self.folder = self.repo()
        self.count = 0

    def close(self, tag, text, closer="done"):
        self.count += 1
        fake = FakeSession(self.root, f"c{self.count}", cwd=str(self.folder), at=RECENT)
        ref = note_ref("open", fake.ai(f"Noted.\ntabstop {tag}: {text}"), 0, tag)
        fake.ai(f"tabstop {closer}: {ref}")

    def everything(self):
        self.close("todo", "Ship the page")
        self.close("todo", "Port to Windows", "dropped")
        self.close("idea", "Move to Windows")
        self.close("ask", "Pick the currency")





class SnapshotIgnore(unittest.TestCase):
    def test_a_link_into_an_ignored_folder_is_not_visible(self):
        import os
        import tempfile

        from tabstop.core import snapshots

        base = Path(os.path.realpath(tempfile.mkdtemp(prefix="tabstop-ignore-")))
        self.addCleanup(__import__("shutil").rmtree, base, True)
        hidden = base / "secret" / "repo"
        hidden.mkdir(parents=True)
        link = base / "open-link"
        link.symlink_to(hidden)
        ignored = [str(base / "secret")]
        self.assertFalse(snapshots.visible(str(hidden), ignored))
        self.assertFalse(snapshots.visible(str(link), ignored))
        self.assertTrue(snapshots.visible(str(base), ignored))


class FailedCd(unittest.TestCase):
    def test_a_failed_cd_before_the_runner_is_not_a_test_failure(self):
        from tabstop.core import testparse

        call = {"runner": "pytest", "alone": True, "marker": ""}
        for said in (
            "Exit code 1\n/bin/bash: line 1: cd: /work/missing: No such file or directory",
            "Exit code 1\ncd: no such file or directory: /work/missing",
            "Exit code 2\nsh: 1: cd: can't cd to /work/missing",
        ):
            with self.subTest(said=said):
                self.assertEqual(testparse.judge(call, True, said), "unclear")
        self.assertEqual(testparse.judge(call, True, "Exit code 1\n1 failed"), "failed")


if __name__ == "__main__":
    unittest.main()

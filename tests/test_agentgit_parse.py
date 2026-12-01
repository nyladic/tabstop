"""The git log reader keeps every legal file name whole. Tags: see readlib."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tabstop.core import agentgit

NAMES = ["\x01lead.py", "\nnewline.py", "a b.py", "café.py", "\x01 1 2", "plain.py"]


class Parse(unittest.TestCase):
    def test_the_reader_splits_by_structure_not_by_a_name_prefix(self):
        log = "\0\0aaa111z 100\0\n\x01lead\0\nnl\0plain\0\0\0bbb222z 90\0\0\0ccc333z 80\0\nx\0"
        self.assertEqual(
            agentgit._commits(log),
            [
                ("aaa111z", 100.0, ["\x01lead", "\nnl", "plain"]),
                ("bbb222z", 90.0, []),
                ("ccc333z", 80.0, ["x"]),
            ],
        )

    def test_a_head_without_a_number_reads_as_zero(self):
        self.assertEqual(agentgit._commits("\0\0aaa111z bad\0"), [("aaa111z", 0.0, [])])


@unittest.skipIf(sys.platform == "win32", "Windows forbids control characters in file names")
class RealRepo(unittest.TestCase):
    def test_odd_file_names_come_back_exactly(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}

            def git(*args):
                subprocess.run(
                    [
                        "git",
                        "-C",
                        tmp,
                        "-c",
                        "user.name=t",
                        "-c",
                        "user.email=t@example.com",
                        *args,
                    ],
                    check=True,
                    capture_output=True,
                    env=env,
                )

            git("init", "-q")
            for name in NAMES:
                (repo / name).write_text("x")
            git("add", "-A")
            git("commit", "-q", "-m", "one")
            (repo / "plain.py").write_text("y")
            git("commit", "-q", "-a", "-m", "two")
            since = datetime.now(timezone.utc) - timedelta(days=1)
            tree = agentgit.Tree(tmp, since)
            self.assertIsNone(tree.reason)
            self.assertEqual(len(tree.log), 2)
            self.assertEqual(sorted(tree.log[0][2]), ["plain.py"])
            self.assertEqual(sorted(tree.log[1][2]), sorted(NAMES))


if __name__ == "__main__":
    unittest.main()

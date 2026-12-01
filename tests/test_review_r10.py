"""Round ten of the 0.3.1 review. Git answers kept per folder, a git timeout without process
groups, the run journal's update, lone surrogates in shown text and subagent files opened as
regular files only."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from linkkit import make_link
from tabstop.core import gitrun
from tabstop.ingest import runscan
from tabstop.render import git as render_git
from tabstop.render.text import printable
from tabstop.store import runmeta


class Kept(unittest.TestCase):
    def setUp(self):
        gitrun.forget()
        self.addCleanup(gitrun.forget)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = str(Path(self.tmp.name).resolve())

    def asked(self, returncode, out, home=None):
        done = subprocess.CompletedProcess([], returncode, stdout=out.encode(), stderr=b"")
        patches = [mock.patch.object(subprocess, "run", return_value=done)]
        if home:
            patches.append(mock.patch.object(gitrun, "home_folder", return_value=home))
        return patches

    def test_a_folder_in_no_repository_is_asked_once(self):
        with mock.patch.object(subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 128, stdout=b"", stderr=b"")
            for _ in range(3):
                with self.assertRaises(gitrun.NotRepository):
                    gitrun.toplevel(self.folder)
        self.assertEqual(run.call_count, 1)

    def test_a_refused_folder_is_asked_once(self):
        home = Path(self.folder)
        with (
            mock.patch.object(gitrun, "home_folder", return_value=home),
            mock.patch.object(subprocess, "run") as run,
        ):
            run.return_value = subprocess.CompletedProcess(
                [], 0, stdout=self.folder.encode() + b"\n", stderr=b""
            )
            for _ in range(3):
                with self.assertRaises(gitrun.Refused):
                    gitrun.toplevel(self.folder)
        self.assertEqual(run.call_count, 1)

    def test_a_timeout_is_not_kept(self):
        with mock.patch.object(subprocess, "run") as run:
            run.side_effect = subprocess.TimeoutExpired("git", 1)
            for _ in range(2):
                with self.assertRaises(subprocess.TimeoutExpired):
                    gitrun.toplevel(self.folder)
        self.assertEqual(run.call_count, 2)


class Process:
    pid = 4242

    def __init__(self):
        self.killed = False
        self.calls = 0
        self.returncode = -9

    def communicate(self, timeout=None):
        self.calls += 1
        if self.calls == 1:
            raise subprocess.TimeoutExpired("git", timeout)
        return "", None

    def kill(self):
        self.killed = True


class NoProcessGroups(unittest.TestCase):
    def test_a_git_log_timeout_without_killpg_kills_the_process(self):
        process = Process()
        folder = tempfile.mkdtemp()
        self.addCleanup(os.rmdir, folder)
        real = getattr(os, "killpg", None)
        if real is not None:
            del os.killpg
        try:
            with mock.patch.object(subprocess, "Popen", return_value=process):
                self.assertIsNone(render_git._bounded_log(folder, 1))
        finally:
            if real is not None:
                os.killpg = real
        self.assertTrue(process.killed)

    def test_a_missing_signal_name_is_survived_too(self):
        process = Process()
        with (
            mock.patch.object(subprocess, "Popen", return_value=process),
            mock.patch.object(os, "killpg", side_effect=AttributeError, create=True),
        ):
            self.assertIsNone(render_git._bounded_log(tempfile.gettempdir(), 1))
        self.assertTrue(process.killed)


class JournalReadsOnce(unittest.TestCase):
    def test_update_takes_an_iterator_of_pairs(self):
        journal = runscan.Journal({"a": 1})
        mark = journal.position()
        journal.update((key, value) for key, value in (("a", 9), ("b", 2)))
        self.assertEqual(dict(journal), {"a": 9, "b": 2})
        journal.rewind(mark)
        self.assertEqual(dict(journal), {"a": 1})

    def test_ior_takes_an_iterator_of_pairs(self):
        journal = runscan.Journal({"a": 1})
        mark = journal.position()
        journal |= iter([("a", 9), ("c", 3)])
        self.assertEqual(dict(journal), {"a": 9, "c": 3})
        journal.rewind(mark)
        self.assertEqual(dict(journal), {"a": 1})

    def test_update_takes_keywords_and_a_mapping(self):
        journal = runscan.Journal()
        journal.update({"a": 1}, b=2)
        self.assertEqual(dict(journal), {"a": 1, "b": 2})


class Surrogates(unittest.TestCase):
    def test_a_lone_surrogate_shows_as_a_replacement_character(self):
        shown = printable("feature/cafe\udce9 fix")
        self.assertEqual(shown, "feature/cafe\ufffd fix")
        shown.encode("utf-8")  # does not raise

    def test_ordinary_text_is_unchanged(self):
        self.assertEqual(printable("résumé ✓ 日本"), "résumé ✓ 日本")


@unittest.skipIf(sys.platform == "win32", "creating a symlink on Windows needs a privilege")
class SubagentFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name).resolve()
        self.target = self.dir / "target.jsonl"
        self.target.write_text('{"cwd": "/work/alpha"}\n')
        self.link = self.dir / "agent-x.jsonl"
        make_link(self.link, self.target)

    def test_first_cwd_does_not_follow_a_link(self):
        self.assertEqual(runmeta.first_cwd(self.target), "/work/alpha")
        self.assertEqual(runmeta.first_cwd(self.link), "")

    def test_read_meta_does_not_follow_a_link_swapped_in_after_the_check(self):
        target = self.dir / "target.meta.json"
        target.write_text('{"toolUseId": "t"}')
        make_link(self.dir / "agent-x.meta.json", target)
        # the check sees a regular file, as if the link was put there after it
        with mock.patch.object(runmeta.os, "lstat", side_effect=os.stat):
            self.assertEqual(runmeta.read_meta(self.link).found, {})
        self.assertEqual(
            runmeta.read_meta(self.target.with_name("target.jsonl")).found, {"toolUseId": "t"}
        )


if __name__ == "__main__":
    unittest.main()

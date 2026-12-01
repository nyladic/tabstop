"""Round nine of the 0.3.1 review. Old git, the overview's time budget, credential flags, git
output decoding, the lock environment and the run journal."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import shutil
import stat
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tabstop.core import gitrun, testparse
from tabstop.ingest import runscan
from tabstop.render import git as render_git
from test_git_class import Repos

REAL_GIT = shutil.which("git") or "git"


@unittest.skipIf(
    sys.platform == "win32", "the fake git is a shell script, which Windows cannot run as git"
)
class FakeGit(Repos):
    """A folder of fake `git` programs put first on PATH."""

    def setUp(self):
        super().setUp()
        gitrun.forget()
        self.addCleanup(gitrun.forget)

    def fake(self, body):
        folder = self.dir / "fakebin"
        folder.mkdir(exist_ok=True)
        script = folder / "git"
        script.write_text("#!/bin/sh\n" + body)
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        patch = mock.patch.dict(os.environ, {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"})
        patch.start()
        self.addCleanup(patch.stop)


class OldGit(FakeGit):
    OLD = (
        'for word in "$@"; do\n'
        '  if [ "$word" = "--show-scope" ]; then\n'
        '    echo "error: unknown option show-scope" >&2\n'
        "    exit 129\n"
        "  fi\n"
        "done\n"
    )

    def test_a_git_without_show_scope_still_reads_a_clean_repository(self):
        repo = self.repo("clean", "main")
        self.fake(self.OLD + f'exec "{REAL_GIT}" "$@"\n')
        self.assertEqual(gitrun.run(str(repo), "status", "--porcelain").stdout, "")

    def test_a_git_without_show_scope_still_refuses_a_local_filter(self):
        repo = self.repo("filtered", "main")
        self.git(repo, "config", "filter.canary.clean", "cat")
        gitrun.forget()
        self.fake(self.OLD + f'exec "{REAL_GIT}" "$@"\n')
        with self.assertRaises(gitrun.UnsafeConfig):
            gitrun.run(str(repo), "status", "--porcelain")

    def test_a_git_that_cannot_read_the_config_at_all_is_refused(self):
        repo = self.repo("broken", "main")
        gitrun.forget()
        self.fake(
            self.OLD
            + 'for word in "$@"; do\n'
            + '  if [ "$word" = "config" ]; then exit 128; fi\n'
            + "done\n"
            + f'exec "{REAL_GIT}" "$@"\n'
        )
        with self.assertRaises(gitrun.UnsafeConfig):
            gitrun.run(str(repo), "status", "--porcelain")


class OverviewBudget(FakeGit):
    def test_a_slow_git_cannot_push_the_lookup_past_its_deadline(self):
        folders = []
        for number in range(4):
            folder = self.dir / f"plain{number}"
            folder.mkdir()
            folders.append(folder)
        self.fake("exec sleep 5\n")
        started = time.monotonic()
        deadline = started + 0.4
        for folder in folders:
            self.assertIsNone(render_git.last_commit(str(folder), deadline))
        self.assertLess(time.monotonic() - started, 0.8)

    def test_no_time_left_runs_no_git(self):
        folder = self.dir / "plain"
        folder.mkdir()
        with mock.patch.object(gitrun, "_plain", side_effect=AssertionError("git ran")):
            self.assertIsNone(render_git.last_commit(str(folder), time.monotonic() - 1))

    def test_the_repository_check_gets_only_the_room_left(self):
        repo = self.repo("room", "main")
        seen = []
        real = gitrun._plain

        def spy(root, *args, timeout):
            seen.append(timeout)
            return real(root, *args, timeout=timeout)

        with mock.patch.object(gitrun, "_plain", spy):
            render_git.last_commit(str(repo), time.monotonic() + 0.5)
        self.assertTrue(seen)
        self.assertLessEqual(max(seen), 0.5)


class Credentials(unittest.TestCase):
    def test_a_dash_word_after_a_credential_flag_is_its_value(self):
        self.assertEqual(testparse.strip_secrets("pytest --password -secret tests"), "pytest tests")

    def test_a_long_credential_flag_after_another_still_hides_its_value(self):
        self.assertEqual(
            testparse.strip_secrets("pytest --auth --password x tests"), "pytest tests"
        )

    def test_a_plain_word_after_a_credential_flag_is_hidden_and_the_next_is_kept(self):
        self.assertEqual(
            testparse.strip_secrets("pytest --password x tests/a.py"), "pytest tests/a.py"
        )


class Decoding(FakeGit):
    def test_git_output_is_utf_8_whatever_the_locale(self):
        done = subprocess.CompletedProcess([], 0, stdout="café.py".encode(), stderr=b"")
        with mock.patch.object(subprocess, "run", return_value=done):
            out = gitrun.run(str(self.dir), "log", check=False)
        self.assertEqual(out.stdout, "café.py")

    def test_a_byte_that_is_not_utf_8_survives_as_an_escape(self):
        done = subprocess.CompletedProcess([], 0, stdout=b"a\xffb", stderr=b"")
        text = gitrun.decoded(done).stdout
        self.assertEqual(text.encode("utf-8", "surrogateescape"), b"a\xffb")

    def test_a_non_ascii_path_reads_the_same_in_a_non_utf_8_locale(self):
        repo = self.repo("loc", "main", files=("café.py",))
        code = (
            "import sys\nfrom tabstop.core import gitrun\n"
            "sys.stdout.buffer.write(gitrun.run(sys.argv[1], 'ls-files', '-z')"
            ".stdout.encode('utf-8', 'surrogateescape'))\n"
        )
        env = {
            **os.environ,
            "LC_ALL": "C",
            "PYTHONUTF8": "0",
            "PYTHONCOERCECLOCALE": "0",
            "PYTHONPATH": str(Path(gitrun.__file__).resolve().parents[2]),
        }
        done = subprocess.run(
            [sys.executable, "-c", code, str(repo)],
            capture_output=True,
            env=env,
            check=True,
            cwd=str(self.dir),
        )
        self.assertEqual(done.stdout, "café.py\0".encode())


class Locks(unittest.TestCase):
    def test_git_never_takes_optional_locks(self):
        self.assertEqual(gitrun.clean_environment()["GIT_OPTIONAL_LOCKS"], "0")
        with mock.patch.dict(os.environ, {"GIT_OPTIONAL_LOCKS": "1"}):
            self.assertEqual(gitrun.clean_environment()["GIT_OPTIONAL_LOCKS"], "0")


class GitLine(FakeGit):
    SINCE = "2026-01-01T00:00:00Z"

    def test_a_folder_in_no_repository_shows_no_git_line(self):
        plain = self.dir / "plain"
        plain.mkdir()
        self.assertEqual(render_git.repo_since(str(plain), self.SINCE), (0, 0, ""))

    def test_a_refused_folder_shows_one_git_unknown(self):
        repo = self.repo("home", "main")
        with mock.patch.object(gitrun, "home_folder", return_value=repo):
            self.assertEqual(render_git.repo_since(str(repo), self.SINCE), (0, 0, "git unknown"))

    def test_an_unsafe_folder_shows_one_git_unknown(self):
        repo = self.repo("filtered", "main")
        self.git(repo, "config", "filter.canary.clean", "cat")
        self.assertEqual(render_git.repo_since(str(repo), self.SINCE), (0, 0, "git unknown"))


class JournalMutators(unittest.TestCase):
    def check(self, change):
        journal = runscan.Journal({"a": 1, "b": 2})
        before = dict(journal)
        mark = journal.position()
        change(journal)
        self.assertNotEqual(dict(journal), before, "the change did nothing")
        journal.rewind(mark)
        self.assertEqual(dict(journal), before)

    def test_every_mutating_method_can_be_taken_back(self):
        def delete(journal):
            del journal["a"]

        def merge(journal):
            journal |= {"a": 9, "c": 3}

        changes = {
            "setdefault new": lambda j: j.setdefault("c", 3),
            "update dict": lambda j: j.update({"a": 9, "c": 3}),
            "update keywords": lambda j: j.update(c=3),
            "pop": lambda j: j.pop("a"),
            "popitem": lambda j: j.popitem(),
            "del": delete,
            "ior": merge,
            "clear": lambda j: j.clear(),
            "set": lambda j: j.__setitem__("a", 5),
        }
        for name, change in changes.items():
            with self.subTest(name):
                self.check(change)

    def test_reads_and_no_op_calls_leave_nothing_to_undo(self):
        journal = runscan.Journal({"a": 1})
        journal.setdefault("a", 5)
        journal.pop("zz", None)
        journal.get("a")
        self.assertEqual(journal.position(), 0)


if __name__ == "__main__":
    unittest.main()

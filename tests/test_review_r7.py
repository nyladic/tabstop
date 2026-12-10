"""Round seven of the 0.3.1 review. Git reach and filters, imports and erase, the reader's cost,
hook failures logged from inside handlers, and small fixes."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tabstop.core import gitrun
from tabstop.render import git as render_git
from test_git_class import SRC, Repos


class GitReach(Repos):
    def test_a_subfolder_of_a_repository_works(self):
        repo = self.repo("outer", "alpha")
        inner = repo / "pkg" / "deep"
        inner.mkdir(parents=True)
        self.assertTrue(gitrun.owns_repository(str(inner)))
        self.assertEqual(render_git.branch_of(str(inner)), "alpha")
        self.assertEqual((render_git.last_commit(str(inner)) or {}).get("subject"), "first")

    def test_a_submodule_works(self):
        sub = self.repo("subsrc", "gamma")
        main = self.repo("main", "alpha")
        self.git(main, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "s")
        folder = main / "s"
        self.assertTrue((folder / ".git").is_file())
        self.assertEqual(render_git.branch_of(str(folder)), "gamma")
        self.assertEqual(render_git.latest_commits(str(folder), None)[1], 1)

    def test_a_repository_with_a_separate_git_directory_works(self):
        work = self.dir / "work"
        work.mkdir()
        self.git(work, "init", "-q", "-b", "delta", "--separate-git-dir", str(self.dir / "gd"))
        (work / "a.py").write_text("x\n")
        self.git(work, "add", "a.py")
        self.git(work, "commit", "-q", "-m", "first")
        self.assertTrue((work / ".git").is_file())
        self.assertEqual(render_git.branch_of(str(work)), "delta")
        self.assertEqual(render_git.uncommitted(str(work)), 0)

    def test_a_linked_worktree_works(self):
        main = self.repo("main", "alpha")
        linked = self.dir / "linked"
        self.git(main, "worktree", "add", "-q", "-b", "beta", str(linked))
        self.assertEqual(render_git.branch_of(str(linked)), "beta")

    def test_a_folder_under_a_home_that_is_a_repository_is_refused(self):
        home = self.dir / "home"
        home.mkdir()
        self.git(home, "init", "-q", "-b", "dots")
        project = home / "projects" / "app"
        project.mkdir(parents=True)
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            self.assertFalse(gitrun.owns_repository(str(project)))
            self.assertFalse(gitrun.owns_repository(str(home)))
            self.assertIsNone(render_git.branch_of(str(project)))
            with self.assertRaises(gitrun.Refused):
                gitrun.run(str(project), "status")

    def test_a_repository_inside_a_home_that_is_a_repository_still_works(self):
        home = self.dir / "home"
        home.mkdir()
        self.git(home, "init", "-q", "-b", "dots")
        project = home / "app"
        project.mkdir()
        self.git(project, "init", "-q", "-b", "mine")
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            self.assertEqual(render_git.branch_of(str(project)), "mine")

    def test_discovery_never_rises_above_home(self):
        outer = self.dir / "outer"
        outer.mkdir()
        self.git(outer, "init", "-q", "-b", "up")
        home = outer / "home"
        home.mkdir()
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            self.assertFalse(gitrun.owns_repository(str(home)))
            self.assertIn(
                str(home.parent),
                gitrun.clean_environment()["GIT_CEILING_DIRECTORIES"].split(os.pathsep),
            )


class FilterCanaries(Repos):
    def canary(self, name="canary"):
        repo = self.repo("filtered", "main")
        marker = self.dir / "ran"
        script = self.dir / "filter.sh"
        script.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n")
        script.chmod(0o755)
        (repo / ".gitattributes").write_text(f"*.py filter={name}\n")
        (repo / "a.py").write_text("y\n")  # the same size, so git must run a filter to compare
        return repo, marker, script

    def assert_unknown(self, repo, marker):
        self.assertIsNone(render_git.uncommitted(str(repo)))
        render_git.changed_text(str(repo))
        with self.assertRaises(gitrun.UnsafeConfig):
            gitrun.run(str(repo), "diff")
        self.assertFalse(marker.exists(), "a program the repository named ran")

    def test_a_filter_in_the_local_config_never_runs(self):
        repo, marker, script = self.canary()
        self.git(repo, "config", "filter.canary.clean", str(script))
        self.assert_unknown(repo, marker)

    def test_a_filter_named_with_an_equals_sign_never_runs(self):
        repo, marker, script = self.canary("x=y")
        self.git(repo, "config", "filter.x=y.clean", str(script))
        self.assert_unknown(repo, marker)

    def test_a_filter_in_an_included_file_never_runs(self):
        repo, marker, script = self.canary()
        extra = self.dir / "extra.cfg"
        extra.write_text(f'[filter "canary"]\n\tclean = {script}\n')
        self.git(repo, "config", "include.path", str(extra))
        self.assert_unknown(repo, marker)

    def test_a_filter_in_the_worktree_config_never_runs(self):
        repo, marker, script = self.canary()
        self.git(repo, "config", "extensions.worktreeConfig", "true")
        self.git(repo, "config", "--worktree", "filter.canary.smudge", str(script))
        self.git(repo, "config", "--worktree", "filter.canary.clean", str(script))
        self.assert_unknown(repo, marker)

    def test_a_failing_config_read_shows_unknown(self):
        repo, marker, _script = self.canary()
        real = subprocess.run

        def broken(command, *args, **kwargs):
            if "--get-regexp" in command:
                return subprocess.CompletedProcess(command, 129, "", "boom")
            return real(command, *args, **kwargs)

        with mock.patch("tabstop.core.gitrun.subprocess.run", broken):
            self.assertIsNone(render_git.uncommitted(str(repo)))
        self.assertFalse(marker.exists())

    def test_a_global_filter_is_allowed(self):
        repo = self.repo("lfs", "main")
        config = self.dir / "global.cfg"
        config.write_text('[filter "lfs"]\n\tclean = cat\n\tsmudge = cat\n')
        (repo / "a.py").write_text("y\n")
        home = self.dir / "h"
        home.mkdir()
        (home / ".gitconfig").write_text(config.read_text())
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            self.assertEqual(render_git.uncommitted(str(repo)), 1)

    def test_no_filter_means_the_count_is_known(self):
        repo = self.repo("plain", "main")
        (repo / "a.py").write_text("y\n")
        self.assertEqual(render_git.uncommitted(str(repo)), 1)


def result_line(number: int, extra=()) -> str:
    """One user line holding a tool result, as a long session writes thousands of them."""
    block = {"type": "tool_result", "tool_use_id": f"id-{number}", "content": "ok"}
    entry = {
        "type": "user",
        "uuid": f"u-{number}",
        "timestamp": "2026-11-29T10:00:00.000Z",
        "cwd": "/work/alpha",
        "message": {"role": "user", "content": [block, *extra]},
    }
    return json.dumps(entry) + "\n"


class ReaderCost(unittest.TestCase):
    def write(self, name: str, lines: list[str]) -> Path:
        folder = Path(tempfile.mkdtemp(prefix="r7-"))
        self.addCleanup(shutil.rmtree, folder, True)
        path = folder / name
        path.write_text("".join(lines))
        return path

    def test_a_rejected_line_leaves_no_trace(self):
        from tabstop.ingest import transcript

        good = [result_line(1), result_line(2)]
        # the text block is not text, so the line is rejected after its first block was read
        bad = result_line(3, extra=[{"type": "text", "text": 5}])
        path = self.write("a.jsonl", [*good, bad, result_line(4)])
        alone = self.write("b.jsonl", [*good, result_line(4)])
        scan = transcript.scan_claude(path)
        base = transcript.scan_claude(alone)
        self.assertEqual(scan.error, "")
        self.assertEqual(scan.settled, path.stat().st_size, "the bad line was passed over")
        self.assertEqual(len(scan.events), len(base.events), "and added nothing")
        self.assertEqual(scan.runs.outcomes, base.runs.outcomes)
        self.assertNotIn("id-3", scan.runs.outcomes)
        self.assertEqual(scan.runs.commits, base.runs.commits)
        self.assertEqual(scan.runs.commit_calls, base.runs.commit_calls)

    def test_a_rejected_line_restores_a_value_it_overwrote(self):
        from tabstop.ingest import transcript

        first = result_line(1)
        again = json.loads(result_line(1))
        again["message"]["content"][0]["is_error"] = True
        again["message"]["content"].append({"type": "text", "text": 5})
        path = self.write("c.jsonl", [first, json.dumps(again) + "\n"])
        scan = transcript.scan_claude(path)
        self.assertEqual(scan.error, "")
        self.assertEqual(scan.settled, path.stat().st_size)
        self.assertEqual(scan.runs.outcomes, {"id-1": False})

    def test_a_mark_does_not_copy_what_the_scan_holds(self):
        from tabstop.ingest import transcript

        scan = transcript.Scan()
        for number in range(50_000):
            scan.runs.outcomes[f"id-{number}"] = False
            scan.runs.commits[f"id-{number}"] = "abc1234"
            scan.runs.commit_calls[f"id-{number}"] = ("u", "t")
        for one in (scan.runs.commits, scan.runs.outcomes, scan.runs.commit_calls):
            getattr(one, "settle", lambda: None)()
        self.assertLess(len(repr(scan.mark())), 1000)

    def test_a_long_transcript_reads_every_result(self):
        # Timing ratios depend on machine load, so the cost bound is held by the mark test above;
        # this one only checks that a large file still reads whole.
        from tabstop.ingest import transcript

        path = self.write("t20000.jsonl", [result_line(n) for n in range(20_000)])
        scan = transcript.scan_claude(path)
        self.assertFalse(scan.error)
        self.assertEqual(len(scan.runs.outcomes), 20_000)


class HandlerFailures(unittest.TestCase):
    """A handler that catches its own fault and returns quietly still leaves the log line."""

    SECRET = "note text zq" + "7xk29m"

    def failing(self, module, handler, name):
        import io

        from tabstop.hooks import guard  # noqa: F401

        with tempfile.TemporaryDirectory() as tmp:
            env = {"TABSTOP_DB": os.path.join(tmp, "t.db")}
            error = sqlite3.OperationalError(self.SECRET)
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(module.connection, "connect", side_effect=error),
                mock.patch("sys.stdout", io.StringIO()),
            ):
                getattr(module, handler)(json.dumps({"session_id": "s", "cwd": tmp}))
            log = Path(tmp) / "hook-errors.log"
            text = log.read_text()
        self.assertRegex(text, rf" {name} OperationalError at \w+\.py:\d+")
        self.assertNotIn(self.SECRET, text)

    def test_a_failed_connect_in_the_stop_hook_is_logged_without_its_message(self):
        from tabstop.hooks import catchup

        self.failing(catchup, "stop", "stop")

    def test_a_failed_connect_in_the_prompt_hook_is_logged(self):
        from tabstop.hooks import prompt

        self.failing(prompt, "prompt", "prompt")

    def test_a_failed_connect_in_the_session_hook_is_logged(self):
        from tabstop.hooks import session

        self.failing(session, "hook", "hook")


class Nits(unittest.TestCase):
    def test_ignore_does_not_mask_the_commit_error_with_a_rollback_error(self):
        from tabstop.store import connection, scope

        class Failing:
            """A connection whose COMMIT fails and ends the transaction, as a disk fault can."""

            def __init__(self, real):
                self.real = real
                self.in_transaction = False

            def execute(self, sql, *args):
                if sql == "BEGIN IMMEDIATE":
                    self.in_transaction = True
                if sql == "COMMIT":
                    self.in_transaction = False
                    raise sqlite3.OperationalError("disk I/O error")
                if sql == "ROLLBACK":
                    raise sqlite3.OperationalError("cannot rollback - no transaction is active")
                return self.real.execute(sql, *args)

        with tempfile.TemporaryDirectory() as tmp:
            db = connection.connect(Path(tmp) / "s.db")
            try:
                with self.assertRaises(sqlite3.OperationalError) as caught:
                    scope.ignore(Failing(db), tmp)
            finally:
                db.close()
        self.assertIn("disk I/O error", str(caught.exception))

    def test_the_transcript_walk_lives_in_core_and_store_does_not_import_hooks(self):
        code = (
            "import sys, tempfile\n"
            "from pathlib import Path\n"
            "from tabstop.store import reader\n"
            "root = Path(tempfile.mkdtemp())\n"
            "for name in ('a-b', 'a', 'c'):\n"
            "    (root / name).mkdir()\n"
            "    (root / name / 'x.jsonl').write_text('{}')\n"
            "found = reader.transcript_paths(root)\n"
            "assert found == sorted(root.glob('*/*.jsonl')), found\n"
            "assert 'tabstop.hooks.catchup' not in sys.modules\n"
        )
        done = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": str(SRC)},
            cwd=tempfile.gettempdir(),  # the repository root holds a tabstop.py that would shadow
        )
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_has_our_hook_skips_odd_unrelated_shapes(self):
        from tabstop.core import projects

        ours = {"hooks": [{"type": "command", "command": "x " + projects.HOOK_MARK}]}
        for odd in (5, None, "text", [7], [{"hooks": None}], [{"hooks": [3, {"command": 4}]}]):
            with self.subTest(odd=odd), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "settings.json"
                path.write_text(json.dumps({"hooks": {"Foo": odd, "SessionStart": [ours]}}))
                self.assertTrue(projects.has_our_hook(path))

    def test_the_docs_list_every_code_text_folder(self):
        from tabstop.core import proof

        root = Path(__file__).resolve().parent.parent
        for doc in ("docs/design.md", "docs/reference.md"):
            text = (root / doc).read_text()
            for folder in proof.TEXT_CODE_FOLDERS:
                self.assertIn(f"`{folder}`", text, f"{doc} misses {folder}")


if __name__ == "__main__":
    unittest.main()

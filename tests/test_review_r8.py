"""Round eight of the 0.3.1 review. Windows opens, submodule filters, deep JSON in an owed scrub,
caught faults that leave a log line, rollback, the git subprocess count and small fixes."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import contextlib
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from linkkit import make_link
from tabstop.core import gitrun, jsontext
from tabstop.render import git as render_git
from test_git_class import Repos

SECRET = "note text zq" + "7xk29m"


@contextlib.contextmanager
def without_nofollow():
    """The os module as Windows has it, with no O_NOFOLLOW and no O_NONBLOCK."""
    saved = {name: getattr(os, name) for name in ("O_NOFOLLOW", "O_NONBLOCK") if hasattr(os, name)}
    for name in saved:
        delattr(os, name)
    try:
        yield
    finally:
        for name, value in saved.items():
            setattr(os, name, value)


@contextlib.contextmanager
def logged():
    """A scratch store folder, and the text of its hook-errors.log read afterwards."""
    with tempfile.TemporaryDirectory() as tmp:
        box = types.SimpleNamespace(tmp=Path(tmp), log=Path(tmp) / "hook-errors.log")
        with mock.patch.dict(os.environ, {"TABSTOP_DB": os.path.join(tmp, "t.db")}):
            yield box


def text_of(box):
    return box.log.read_text() if box.log.exists() else ""


class Windows(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "making a symlink needs a privilege on Windows")
    def test_a_transcript_opens_without_o_nofollow(self):
        from tabstop.core import safeopen

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.jsonl"
            path.write_bytes(b"{}\n")
            link = Path(tmp) / "link.jsonl"
            make_link(link, path)
            with without_nofollow():
                with safeopen.open_regular(path) as file:
                    self.assertEqual(file.read(), b"{}\n")
                with self.assertRaises(safeopen.LinkedFile):
                    safeopen.open_regular(link)

    def test_the_hook_log_is_written_without_o_nofollow(self):
        from tabstop.hooks import guard

        with logged() as box, without_nofollow():
            try:
                raise ValueError(SECRET)
            except ValueError:
                guard.record_hook_failure("windows")
            self.assertRegex(text_of(box), r" windows ValueError at ")

    def test_the_run_tail_reads_without_o_nofollow(self):
        from tabstop.store import runs

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.jsonl"
            path.write_bytes(b"one needle\ntwo\n")
            with without_nofollow():
                self.assertEqual(runs.tail_lines(path, 0, b"needle"), [b"one needle\n"])

    def test_no_use_of_the_flag_is_left_bare(self):
        import re

        root = Path(__file__).resolve().parent.parent / "src"
        for path in root.rglob("*.py"):
            for number, line in enumerate(path.read_text().splitlines(), 1):
                if re.search(r"os\.O_NOFOLLOW|os\.O_NONBLOCK", line):
                    self.fail(f"{path.name}:{number} uses a flag Windows lacks")


class SubmoduleFilters(Repos):
    def test_a_filter_in_a_submodules_own_config_never_runs(self):
        marker = self.dir / "ran"
        script = self.dir / "filter.sh"
        script.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n")
        script.chmod(0o755)
        source = self.repo("subsrc", "gamma")
        (source / ".gitattributes").write_text("*.py filter=canary\n")
        self.git(source, "add", ".gitattributes")
        self.git(source, "commit", "-q", "-m", "attributes")
        main = self.repo("main", "alpha")
        self.git(
            main, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "s"
        )
        self.git(main, "commit", "-q", "-m", "add the submodule")
        inside = main / "s"
        self.git(inside, "config", "filter.canary.clean", str(script))
        (inside / "a.py").write_text("y\n")  # the same size, so git must run a filter to compare
        getattr(gitrun, "forget", lambda: None)()
        render_git.uncommitted(str(main))
        render_git.changed_text(str(main))
        gitrun.run(str(main), "status", "--porcelain")
        gitrun.run(str(main), "diff")
        self.assertFalse(marker.exists(), "a submodule's filter ran")

    def test_status_and_diff_ignore_submodules(self):
        for subcommand in ("status", "diff"):
            self.assertIn("--ignore-submodules=all", gitrun.command("/x", subcommand))
        self.assertIn("diff.ignoreSubmodules=all", gitrun.SETTINGS)


class DeepJson(unittest.TestCase):
    def test_deep_text_is_told_apart_from_damaged_text(self):
        deep = "[" * 200000 + "]" * 200000
        with self.assertRaises(jsontext.BadJSON) as caught:
            jsontext.loads(deep)
        self.assertIsInstance(caught.exception, jsontext.TooDeep)
        with self.assertRaises(jsontext.BadJSON) as caught:
            jsontext.loads("[1, ")
        self.assertNotIsInstance(caught.exception, jsontext.TooDeep)


class Logged(unittest.TestCase):
    def test_a_delivery_that_cannot_be_recorded_leaves_a_line(self):
        from tabstop.hooks import delivery
        from tabstop.store import meta

        mine = types.SimpleNamespace(on_emit=None, top=1, rebuild_generation=0, commit=None)
        with logged() as box:
            with mock.patch.object(meta, "deliver", side_effect=sqlite3.OperationalError(SECRET)):
                delivery.acknowledge(None, "session", mine)
            text = text_of(box)
        self.assertRegex(text, r" delivery OperationalError at ")
        self.assertNotIn(SECRET, text)

    def test_a_proof_line_that_fails_leaves_a_line(self):
        from tabstop.core import proof
        from tabstop.hooks import guard

        with logged() as box:
            with mock.patch.object(proof, "read", side_effect=ValueError(SECRET)):
                self.assertEqual(guard.proof_line(None, "p"), "")
            text = text_of(box)
        self.assertRegex(text, r" proof ValueError at ")
        self.assertNotIn(SECRET, text)

    def test_an_unexpected_run_read_fault_reaches_the_guard_and_leaves_no_line_of_its_own(self):
        from tabstop.store import runpass

        with logged() as box:
            with (
                mock.patch.object(runpass, "step", side_effect=ValueError(SECRET)),
                self.assertRaises(ValueError),
            ):
                runpass.read_runs(None, Path("x"))
            self.assertEqual(text_of(box), "", "the hook guard logs it, not the reader")

    def test_a_run_read_that_loses_the_file_leaves_no_line(self):
        from tabstop.store import runpass

        with logged() as box:
            with mock.patch.object(runpass, "step", side_effect=FileNotFoundError("gone")):
                runpass.read_runs(None, Path("x"))
            self.assertEqual(text_of(box), "")

    def test_expected_tail_conditions_leave_no_line(self):
        from tabstop.hooks import catchup
        from tabstop.ingest.transcript import OutOfTime

        for error in (jsontext.BadJSON("cut"), OutOfTime()):
            with logged() as box:
                with mock.patch.object(catchup, "_tail_state", side_effect=error):
                    self.assertEqual(catchup.tail_state(None, Path("x"), "s"), "read")
                self.assertEqual(text_of(box), "", type(error).__name__)

    def test_an_unexpected_tail_fault_still_leaves_a_line(self):
        from tabstop.hooks import catchup

        with logged() as box:
            with mock.patch.object(catchup, "_tail_state", side_effect=RuntimeError(SECRET)):
                self.assertEqual(catchup.tail_state(None, Path("x"), "s"), "read")
            text = text_of(box)
        self.assertRegex(text, r" prompt RuntimeError at ")


class Rollback(unittest.TestCase):
    def test_a_failing_rollback_does_not_replace_the_commit_error(self):
        from tabstop.store import transactions

        class Failing:
            in_transaction = False

            def execute(self, sql):
                if sql == "BEGIN IMMEDIATE":
                    self.in_transaction = True
                if sql == "COMMIT":
                    raise sqlite3.OperationalError("commit failed")
                if sql == "ROLLBACK":
                    raise sqlite3.OperationalError("rollback failed")

        with (
            self.assertRaises(sqlite3.OperationalError) as caught,
            transactions.writing(Failing()),
        ):
            pass
        self.assertEqual(str(caught.exception), "commit failed")


class Counted(Repos):
    def test_two_calls_on_one_folder_find_the_repository_once(self):
        repo = self.repo("counted", "main")
        getattr(gitrun, "forget", lambda: None)()
        seen = []
        real = gitrun._plain

        def counting(root, *args, **kwargs):
            seen.append(args[0])
            return real(root, *args, **kwargs)

        with mock.patch.object(gitrun, "_plain", counting):
            for _ in range(2):
                gitrun.run(str(repo), "status", "--porcelain")
                gitrun.run(str(repo), "log", "-1")
        self.assertEqual(seen.count("rev-parse"), 1)
        self.assertEqual(seen.count("config"), 1)


class SessionToken(unittest.TestCase):
    def test_a_session_token_flag_is_a_credential_by_its_words(self):
        from tabstop.core import secrets, testparse

        self.assertNotIn("session-token", testparse.CREDENTIAL_WORDS)
        with mock.patch.object(secrets, "key_kind", return_value=None):
            self.assertTrue(testparse.names_a_credential("--session-token"))
            self.assertTrue(testparse.names_a_credential("--sessionToken"))
            self.assertFalse(testparse.names_a_credential("--session-count"))
        value = "abc" + "123"
        self.assertEqual(testparse.strip_secrets(f"pytest --session-token {value} -q"), "pytest -q")


class Docs(unittest.TestCase):
    def test_last_commit_says_what_it_does(self):
        doc = render_git.last_commit.__doc__ or ""
        self.assertNotIn("never finds it", doc)
        self.assertIn("holds the folder", doc)


if __name__ == "__main__":
    unittest.main()

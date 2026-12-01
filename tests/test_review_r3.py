"""Fixes for the git, secret, erase, settings, hook, proof and transcript findings of the 0.3.1
review. Each class holds the cases of one finding."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "src"))

from linkkit import make_link
from tabstop.cli import main as cli_main
from tabstop.core import gitrun, proof, testparse
from tabstop.render import git as render_git
from test_git_class import Repos
from v2kit import World

SCHEMES = ("bearer", "Bearer", "BASIC", "Token", "digest", "ApiKey", "apikey")
FLAGS = (
    "--auth-header",
    "--authorization",
    "--token",
    "--access-token",
    "--password",
    "--api-key",
    "--secret",
    "--cookie",
)
TOKEN = "zq" + "7x" + "k29m"  # a made-up value, in parts for the hygiene scan


class LinkedWorktrees(Repos):
    def worktree(self):
        main = self.repo("main", "alpha")
        linked = self.dir / "linked"
        self.git(main, "worktree", "add", "-q", "-b", "beta", str(linked))
        return main, linked

    def test_a_linked_worktree_shows_branch_commits_and_dirty_files(self):
        _main, linked = self.worktree()
        (linked / "new.txt").write_text("y\n")
        self.assertEqual(render_git.branch_of(str(linked)), "beta")
        self.assertEqual(render_git.uncommitted(str(linked)), 1)
        self.assertEqual(render_git.latest_commits(str(linked), None)[1], 1)
        self.assertEqual(render_git.changed_text(str(linked)), "1 uncommitted file on beta")
        self.assertEqual((render_git.last_commit(str(linked)) or {}).get("subject"), "first")

    def test_one_function_decides_ownership_for_every_caller(self):
        main, linked = self.worktree()
        plain = self.dir / "plain"
        plain.mkdir()
        self.assertTrue(gitrun.owns_repository(str(main)))
        self.assertTrue(gitrun.owns_repository(str(linked)))
        self.assertFalse(gitrun.owns_repository(str(plain)))


class SchemeWords(unittest.TestCase):
    def test_a_credential_flag_hides_a_scheme_word_and_its_token(self):
        for flag in FLAGS:
            for scheme in SCHEMES:
                with self.subTest(flag=flag, scheme=scheme):
                    out = testparse.strip_secrets(f"curl {flag} {scheme} {TOKEN} http://x")
                    self.assertNotIn(TOKEN, out)
                    self.assertIn("http://x", out)

    def test_the_equals_form_hides_the_token_after_a_scheme_word(self):
        for scheme in SCHEMES:
            with self.subTest(scheme=scheme):
                out = testparse.strip_secrets(f"curl --auth-header={scheme} {TOKEN} http://x")
                self.assertNotIn(TOKEN, out)
                self.assertIn("http://x", out)

    def test_a_scheme_word_after_a_plain_flag_is_kept(self):
        self.assertEqual(testparse.strip_secrets("run --mode basic ok"), "run --mode basic ok")


class AuthorizationHeaders(unittest.TestCase):
    NAMES = ("Authorization", "authorization", "AUTHORIZATION", "Proxy-Authorization")

    def test_an_unquoted_header_hides_the_scheme_word_and_the_credential(self):
        for name in self.NAMES:
            for scheme in SCHEMES:
                with self.subTest(name=name, scheme=scheme):
                    out = testparse.strip_secrets(f"curl -H {name}: {scheme} {TOKEN} http://x")
                    self.assertNotIn(TOKEN, out)
                    self.assertNotIn(scheme, out.split())
                    self.assertIn("http://x", out)

    def test_the_issue_example(self):
        out = testparse.strip_secrets("curl -H Authorization: Basic dXNlcjpwYXNz http://x")
        self.assertNotIn("dXNlcjpwYXNz", out)
        self.assertIn("http://x", out)

    def test_a_quoted_header_hides_the_credential(self):
        for name in self.NAMES:
            for scheme in SCHEMES:
                for quote in ("'", '"'):
                    with self.subTest(name=name, scheme=scheme, quote=quote):
                        line = f"curl -H {quote}{name}: {scheme} {TOKEN}{quote} http://x"
                        out = testparse.strip_secrets(line)
                        self.assertNotIn(TOKEN, out)
                        self.assertIn("http://x", out)

    def test_a_bare_word_header_hides_the_credential(self):
        for scheme in SCHEMES:
            with self.subTest(scheme=scheme):
                out = testparse.strip_secrets(f"curl Authorization: {scheme} {TOKEN} http://x")
                self.assertNotIn(TOKEN, out)
                self.assertIn("http://x", out)

    def test_the_colon_may_touch_the_value(self):
        out = testparse.strip_secrets(f"curl -H Authorization:Basic {TOKEN} http://x")
        self.assertNotIn(TOKEN, out)

    def test_other_credential_header_names(self):
        for name in ("X-Api-Key", "Api-Key", "x-api-key", "Cookie"):
            with self.subTest(name=name):
                bare = testparse.strip_secrets(f"curl -H {name}: {TOKEN} http://x")
                self.assertNotIn(TOKEN, bare)
                self.assertIn("http://x", bare)
                quoted = testparse.strip_secrets(f"curl -H '{name}: {TOKEN}' http://x")
                self.assertNotIn(TOKEN, quoted)

    def test_cookie_pairs_are_hidden(self):
        out = testparse.strip_secrets("curl -H Cookie: a=b http://x")
        self.assertNotIn("a=b", out)
        self.assertIn("http://x", out)
        out = testparse.strip_secrets("curl -H 'Cookie: a=b' http://x")
        self.assertNotIn("a=b", out)

    def test_lookalikes_stay(self):
        line = "curl -H Accept: basic http://x"
        self.assertEqual(testparse.strip_secrets(line), line)
        self.assertEqual(
            testparse.strip_secrets("pytest tests/test_basic.py"), "pytest tests/test_basic.py"
        )


class OddUninstall(World):
    def repo_with_app(self):
        repo = self.git_repo("repo")
        app = repo / "app"
        app.mkdir()
        return repo, app

    def test_uninstall_removes_our_hooks_next_to_an_odd_group(self):
        _repo, app = self.repo_with_app()
        self.run_tabstop("install", str(app), tty=True)
        path = app / ".claude" / "settings.local.json"
        data = json.loads(path.read_text())
        data["hooks"]["Stop"].append({"hooks": None})
        path.write_text(json.dumps(data))
        done = self.run_tabstop("uninstall", str(app), tty=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        left = json.loads(path.read_text())
        self.assertNotIn("tabstop", json.dumps(left))
        self.assertEqual(left["hooks"]["Stop"], [{"hooks": None}])

    def test_install_still_refuses_the_odd_shape(self):
        _repo, app = self.repo_with_app()
        path = app / ".claude" / "settings.local.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"hooks": {"Stop": [{"hooks": None}]}}))
        done = self.run_tabstop("install", str(app), tty=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("unexpected shape", done.stderr)


class HookFailures(unittest.TestCase):
    def test_a_failed_read_is_recorded_beside_the_store_without_its_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"TABSTOP_DB": os.path.join(tmp, "t.db"), "TABSTOP_DEBUG": "1"}
            secret = "note text " + TOKEN
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(cli_main.reader, "run", side_effect=TypeError(secret)),
                mock.patch("sys.stderr") as err,
            ):
                self.assertTrue(cli_main.run_hook_command(["read"]))
            log = Path(tmp) / "hook-errors.log"
            text = log.read_text()
            self.assertIn("read TypeError", text)
            self.assertNotIn(TOKEN, text)
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)
            shown = "".join(call.args[0] for call in err.write.call_args_list)
            self.assertIn("TypeError", shown)
            self.assertNotIn(TOKEN, shown)

    def test_without_the_debug_variable_nothing_is_printed(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"TABSTOP_DB": os.path.join(tmp, "t.db")}
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(cli_main.reader, "run", side_effect=ValueError("x")),
                mock.patch("sys.stderr") as err,
            ):
                os.environ.pop("TABSTOP_DEBUG", None)
                cli_main.run_hook_command(["read"])
            err.write.assert_not_called()
            self.assertTrue((Path(tmp) / "hook-errors.log").exists())


class LeadingOptions(unittest.TestCase):
    def test_a_leading_option_other_than_c_is_refused(self):
        for args in (("-C", "sub", "log"), ("--git-dir", "x", "log"), ("--no-pager", "log")):
            with self.subTest(args=args), self.assertRaises(ValueError) as caught:
                gitrun.command("/x", *args)
            self.assertIn("not allowed", str(caught.exception))

    def test_a_leading_c_pair_still_works(self):
        line = gitrun.command("/x", "-c", "a.b=c", "log", "-1")
        self.assertIn("--no-ext-diff", line)
        self.assertEqual(line[line.index("log") - 1], "a.b=c")


class RequirementsFolders(unittest.TestCase):
    PATHS = (
        "requirements/base.txt",
        "requirements/prod.TXT",
        "Constraints/pins.txt",
        "app/requirements/dev.txt",
    )

    def test_a_text_file_in_a_requirements_folder_is_code(self):
        for path in self.PATHS:
            with self.subTest(path=path):
                self.assertFalse(proof.is_doc(path))

    def test_the_sql_rule_agrees_with_the_python_rule(self):
        import sqlite3

        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE e (path TEXT)")
        paths = (*self.PATHS, "docs/a.md", "docs/École/notes.txt", "İ/x.TXT", "README.MD")
        db.executemany("INSERT INTO e VALUES (?)", [(one,) for one in paths])
        for path, flag in db.execute(f"SELECT path, {proof.IS_DOC} FROM e"):
            with self.subTest(path=path):
                self.assertEqual(bool(flag), proof.is_doc(path))


class LinkedTranscripts(unittest.TestCase):
    def test_a_linked_file_is_refused_with_a_clear_reason(self):
        from tabstop.core import safeopen

        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "real.jsonl"
            real.write_text("{}\n")
            link = Path(tmp) / "link.jsonl"
            make_link(link, real)
            with self.assertRaises(safeopen.LinkedFile) as caught:
                safeopen.open_regular(link)
            self.assertEqual(str(caught.exception), "linked transcript skipped")
            self.assertNotIn(tmp, str(caught.exception))

    def test_the_reader_records_the_skip_where_read_errors_show(self):
        from datetime import datetime, timezone

        from tabstop.store import connection, reader

        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "real.jsonl"
            real.write_text("{}\n")
            link = Path(tmp) / "link.jsonl"
            make_link(link, real)
            db = connection.connect(Path(tmp) / "s.db")
            try:
                reader.read_batch(db, link, datetime.now(timezone.utc))
                row = db.execute(
                    "SELECT error FROM sources WHERE path = ?", (str(link),)
                ).fetchone()
            finally:
                db.close()
            self.assertIn("linked transcript skipped", (row or [""])[0])

    def test_the_docs_say_linked_transcripts_are_not_read(self):
        root = HERE.parent
        text = (root / "README.md").read_text() + (root / "CHANGELOG.md").read_text()
        self.assertIn("linked transcripts are not read", text.lower())


if __name__ == "__main__":
    unittest.main()

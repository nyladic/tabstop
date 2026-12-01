"""A settings write never follows a symlink planted at its temporary name, leaves no temp file and
never leaves a project through a link, and the --json usage error names every command that takes
it."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import io
import json
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(HERE))

from linkkit import make_link
from readlib import new
from tabstop.cli import main as cli_main
from tabstop.cli import settings
from tabstop.cli.help import JSON_COMMANDS
from tabstop.store import connection
from test_cli import CliTest


class Refused(Exception):
    pass


class FakeParser:
    def error(self, message, _hint=""):
        raise Refused(message)


class SettingsWriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / ".claude"
        self.folder.mkdir()
        self.path = self.folder / "settings.local.json"

    @new
    def test_planted_symlink_at_the_old_temp_name_is_not_followed(self):
        sentinel = Path(self.tmp.name) / "bashrc"
        sentinel.write_bytes(b"export KEEP=1\n")
        make_link(self.folder / "settings.local.json.tabstop-tmp", sentinel)
        settings.write_settings(self.path, {"hooks": {}})
        self.assertEqual(sentinel.read_bytes(), b"export KEEP=1\n")
        self.assertIn('"hooks"', self.path.read_text())

    @new
    def test_mode_is_private_and_an_existing_mode_is_kept(self):
        settings.write_settings(self.path, {"a": 1})
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.path.chmod(0o640)
        settings.write_settings(self.path, {"a": 2})
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)

    @new
    def test_no_temp_file_is_left_after_success(self):
        settings.write_settings(self.path, {"a": 1})
        self.assertEqual(os.listdir(self.folder), ["settings.local.json"])

    @new
    def test_no_temp_file_is_left_after_a_failure(self):
        self.path.write_text("{}")
        with mock.patch("os.replace", side_effect=OSError("boom")), self.assertRaises(OSError):
            settings.write_settings(self.path, {"a": 1})
        self.assertEqual(os.listdir(self.folder), ["settings.local.json"])
        self.assertEqual(self.path.read_text(), "{}")

    @new
    def test_json_usage_error_lists_every_json_command(self):
        subs = {"install": FakeParser()}
        with self.assertRaises(Refused) as caught:
            cli_main.check_options(subs, "install", None, True, [])
        for name in JSON_COMMANDS:
            self.assertIn(name, str(caught.exception))


class LinkedSettings(CliTest):
    """A project's .claude folder or settings file that links outside the project is refused and
    nothing changes; a link that stays inside is written through as before."""

    def setUp(self):
        super().setUp()
        self.env = {**self.env, "HOME": str(self.dir), "CLAUDE_CONFIG_DIR": str(self.dir / "cc")}
        self.proj = self.dir / "proj"
        self.away = self.dir / "away"
        self.proj.mkdir()
        self.away.mkdir()
        self.outside = self.away / "config.json"
        self.outside.write_text('{"token": "x"}')

    def scope(self):
        db = connection.connect(self.db_path)
        try:
            return [row[0] for row in db.execute("SELECT path FROM read_scope")]
        finally:
            db.close()

    def refused(self, command, link):
        before = self.scope()
        result = self.run_tabstop(command, str(self.proj), tty=True)
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertRegex(
            " ".join(result.stderr.split()),
            rf"^\S*{re.escape(link)} is a link that leads outside \S*/proj, so it was "
            rf"left alone\. Remove the link, then run tabstop {command} \S*/proj\.$",
        )
        self.assertEqual(self.outside.read_text(), '{"token": "x"}')
        self.assertEqual(sorted(p.name for p in self.away.iterdir()), ["config.json"])
        self.assertFalse((self.dir / "backups").exists())
        self.assertEqual(self.scope(), before)

    def test_install_refuses_a_settings_file_that_links_outside(self):
        (self.proj / ".claude").mkdir()
        make_link(self.proj / ".claude" / "settings.local.json", self.outside)
        self.refused("install", "/proj/.claude/settings.local.json")

    def test_install_refuses_a_claude_folder_that_links_outside(self):
        make_link(self.proj / ".claude", self.away)
        self.refused("install", "/proj/.claude")

    def test_uninstall_refuses_both_links_too(self):
        make_link(self.proj / ".claude", self.away)
        self.refused("uninstall", "/proj/.claude")
        (self.proj / ".claude").unlink()
        (self.proj / ".claude").mkdir()
        make_link(self.proj / ".claude" / "settings.local.json", self.outside)
        self.refused("uninstall", "/proj/.claude/settings.local.json")

    def test_a_link_that_stays_inside_the_project_is_written_through(self):
        (self.proj / "shared").mkdir()
        real = self.proj / "shared" / "settings.json"
        real.write_text("{}")
        (self.proj / ".claude").mkdir()
        make_link(self.proj / ".claude" / "settings.local.json", real)
        result = self.run_tabstop("install", str(self.proj), tty=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SessionStart", json.loads(real.read_text())["hooks"])


class RacedSettings(LinkedSettings):
    """The settings target is resolved once, checked to be inside the project and written there
    exactly: a link that appears in the project's `.claude` path after the check is refused when
    the file is written, never followed. (A program that swaps links at that moment runs as the
    user, which SECURITY.md says Tabstop does not defend against; a checkout's links are static.)"""

    def install_racing(self, swap):
        from tabstop.cli.commands import install

        checked = install.refuse_outside_link

        def then_swap(*arguments):
            found = checked(*arguments)
            swap()
            return found

        said = io.StringIO()
        with (
            mock.patch.dict(os.environ, self.env),
            mock.patch.object(install, "refuse_outside_link", then_swap),
            redirect_stderr(said),
            redirect_stdout(io.StringIO()),
        ):
            try:
                install.install(str(self.proj))
                code = 0
            except SystemExit as stop:
                code = stop.code
        return code, " ".join(said.getvalue().split())

    def untouched(self, code, said, link):
        self.assertEqual(self.outside.read_text(), '{"token": "x"}')
        self.assertEqual(sorted(p.name for p in self.away.iterdir()), ["config.json"])
        self.assertFalse((self.dir / "backups").exists())
        self.assertEqual(code, 2)
        self.assertRegex(
            said,
            rf"^\S*{re.escape(link)} became a link after Tabstop checked it, so it was "
            r"left alone\. Remove the link, then run tabstop install \S*/proj\.$",
        )

    def test_a_claude_folder_swapped_for_a_link_after_the_check_is_refused(self):
        (self.proj / ".claude").mkdir()

        def swap():
            (self.proj / ".claude").rmdir()
            make_link(self.proj / ".claude", self.away)

        self.untouched(*self.install_racing(swap), "/proj/.claude")

    def test_a_settings_file_swapped_for_a_link_after_the_check_is_refused(self):
        (self.proj / ".claude").mkdir()
        mine = self.proj / ".claude" / "settings.local.json"
        mine.write_text("{}")

        def swap():
            mine.unlink()
            make_link(mine, self.outside)

        self.untouched(*self.install_racing(swap), "/proj/.claude/settings.local.json")


class OddHookShapes(unittest.TestCase):
    """A settings file whose hooks are not groups of dicts is left alone, by every reader."""

    SHAPES = (
        {"hooks": {"Stop": [{"hooks": ["x"]}]}},
        {"hooks": {"Stop": ["x"]}},
        {"hooks": {"Stop": [{"hooks": "x"}]}},
        {"hooks": {"Stop": "x"}},
        {"hooks": {"Stop": [{"hooks": [1]}]}},
    )

    def test_without_ours_never_raises(self):
        for shape in self.SHAPES:
            with self.subTest(shape=shape):
                settings.without_ours(shape["hooks"])

    def test_read_settings_refuses_each_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.local.json"
            for shape in self.SHAPES:
                with self.subTest(shape=shape):
                    path.write_text(json.dumps(shape))
                    err = io.StringIO()
                    with redirect_stderr(err), self.assertRaises(SystemExit):
                        settings.read_settings(path)
                    self.assertIn("unexpected shape", err.getvalue())

    def test_read_settings_accepts_the_shape_claude_code_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.local.json"
            good = {"hooks": {"Stop": [{"matcher": "", "hooks": [{"type": "command"}]}, {}]}}
            path.write_text(json.dumps(good))
            self.assertEqual(settings.read_settings(path), good)


if __name__ == "__main__":
    unittest.main()

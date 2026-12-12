"""`tabstop update` with a fake uv and a fake pipx on PATH. Nothing here reaches a network, and
no real package manager runs."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import ast
import io
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from tabstop.cli.commands import update
from tabstop.core import changelog

FAKE = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_LOG"
if [ "$1 $2" = "tool dir" ] || [ "$1" = "environment" ]; then
  echo "$FAKE_TOOLS"
  exit 0
fi
echo "fake $(basename "$0") says upgraded"
[ -n "$FAKE_SAY" ] && echo "$FAKE_SAY"
exit "${FAKE_EXIT:-0}"
"""
SAMPLE = (
    "# Changelog\n\n## [Unreleased]\n\n- Not yet.\n\n## [0.6.0] - 2026-12-09\n\n- Six.\n\n"
    "## [0.5.1] - 2026-12-05\n\n- Five one.\n\n## [0.5.0] - 2026-12-02\n\n- Five.\n\n"
    "## [0.4.0] - 2026-12-01\n\n- Four.\n"
)


class Fakes(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.dir = Path(self.scratch.name)
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        self.log = self.dir / "log"
        self.tools = self.dir / "elsewhere"
        env = {
            "PATH": str(self.bin) + os.pathsep + "/usr/bin" + os.pathsep + "/bin",
            "FAKE_LOG": str(self.log),
            "FAKE_TOOLS": str(self.tools),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        # The step after the upgrade starts the source tree's own program, as the new copy.
        starter = mock.patch.object(
            update,
            "reader_argv",
            lambda old: [
                sys.executable,
                str(ROOT / "tabstop.py"),
                "update",
                update.CHANGES_FLAG,
                old,
            ],
        )
        starter.start()
        self.addCleanup(starter.stop)

    def install(self, *names):
        for name in names:
            path = self.bin / name
            path.write_text(FAKE)
            path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def run_update(self, prefix=None):
        """Run update with a Python prefix, return (exit code or None, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        code = None
        prefix = prefix or str(self.dir / "somewhere" / "venv")
        with (
            mock.patch.object(sys, "prefix", prefix),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            try:
                update.update()
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue(), err.getvalue()

    def made_in(self, parts):
        folder = self.dir.joinpath(*parts)
        folder.mkdir(parents=True)
        os.environ["FAKE_TOOLS"] = str(
            folder.parent
        )  # what the manager says, unless a test moves it
        return str(folder)


class Detect(Fakes):
    def test_a_uv_tool_folder_means_uv_and_says_why(self):
        found = update.detect(self.made_in(("home", ".local", "share", "uv", "tools", "tabstop")))
        self.assertEqual(found.tool, "uv")
        self.assertIn("uv keeps its tabstop tool", found.why)

    def test_a_pipx_venv_folder_means_pipx(self):
        found = update.detect(self.made_in(("home", ".local", "pipx", "venvs", "tabstop")))
        self.assertEqual(found.tool, "pipx")

    def test_a_moved_tools_folder_is_found_by_asking_the_manager(self):
        self.install("uv", "pipx")
        prefix = self.made_in(("elsewhere", "tabstop"))  # FAKE_TOOLS points at elsewhere
        # both fakes answer with the same folder, so it is not told apart and nothing is guessed
        self.assertIsNone(update.detect(prefix))
        (self.bin / "pipx").unlink()
        found = update.detect(prefix)
        self.assertEqual(found.tool, "uv")
        self.assertIn("uv says", found.why)

    def test_a_default_looking_path_is_checked_against_the_managers_current_folder(self):
        self.install("uv")
        prefix = self.made_in(("home", ".local", "share", "uv", "tools", "tabstop"))
        os.environ["FAKE_TOOLS"] = str(self.dir / "moved")  # UV_TOOL_DIR now points elsewhere
        self.assertIsNone(update.detect(prefix))
        os.environ["FAKE_TOOLS"] = str(Path(prefix).parent)
        self.assertEqual(update.detect(prefix).tool, "uv")

    def test_a_manager_that_will_not_say_where_its_tools_are_is_not_trusted(self):
        self.install("uv")
        prefix = self.made_in(("home", ".local", "share", "uv", "tools", "tabstop"))
        with mock.patch.object(update, "ask", lambda _argv: None):
            self.assertIsNone(update.detect(prefix))

    def test_a_copy_outside_both_tools_is_not_guessed(self):
        self.install("uv", "pipx")
        self.assertIsNone(update.detect(self.made_in(("src", "checkout", ".venv"))))

    def test_no_manager_installed_and_an_unknown_path_is_not_guessed(self):
        self.assertIsNone(update.detect(self.made_in(("checkout", ".venv"))))


class Run(Fakes):
    def test_uv_runs_the_exact_upgrade_and_says_which_and_why(self):
        self.install("uv")
        prefix = self.made_in(("x", "uv", "tools", "tabstop"))
        code, out, err = self.run_update(prefix)
        self.assertIsNone(code, err)
        self.assertEqual(self.calls(), ["tool dir", "tool upgrade tabstop"])
        self.assertIn("Updating Tabstop with uv, because this copy runs from", out)
        self.assertIn("fake uv says upgraded", out)
        self.assertIn("nothing newer", out)  # the fake changed no code, so the version is the same

    def test_pipx_runs_the_exact_upgrade(self):
        self.install("pipx")
        code, out, err = self.run_update(self.made_in(("x", "pipx", "venvs", "tabstop")))
        self.assertIsNone(code, err)
        self.assertEqual(self.calls(), ["environment --value PIPX_LOCAL_VENVS", "upgrade tabstop"])
        self.assertIn("Updating Tabstop with pipx", out)

    def test_the_manager_is_started_with_an_argument_list_and_no_shell(self):
        self.install("uv")
        real = subprocess.run
        seen = []

        def spy(argv, *args, **kwargs):
            seen.append((argv, kwargs.get("shell", False)))
            return real(argv, *args, **kwargs)

        with mock.patch.object(update.subprocess, "run", spy):
            self.run_update(self.made_in(("x", "uv", "tools", "tabstop")))
        self.assertIn((["uv", "tool", "upgrade", "tabstop"], False), seen)
        self.assertTrue(all(isinstance(argv, list) and not shell for argv, shell in seen))

    def test_a_failing_upgrade_exits_1_shows_what_it_said_and_reads_no_changelog(self):
        self.install("uv")
        with mock.patch.dict(os.environ, {"FAKE_EXIT": "3"}):
            code, out, err = self.run_update(self.made_in(("x", "uv", "tools", "tabstop")))
        self.assertEqual(code, 1)
        self.assertIn("uv could not upgrade Tabstop and exited with 3", err)
        self.assertIn("fake uv says upgraded", err)
        self.assertIn("uv tool upgrade tabstop", err)
        self.assertNotIn("nothing newer", out)
        self.assertNotIn("updated from", out)

    def test_a_home_path_in_the_managers_output_is_masked_on_success_and_failure(self):
        home = "/home/" + "someoneelse"  # another account's home, which printable alone keeps
        for number, (exit_code, stream) in enumerate((("0", 1), ("3", 2))):
            self.install("uv")
            said = f"installed {home}/.local/share/uv/tools/tabstop"
            env = {"FAKE_EXIT": exit_code, "FAKE_SAY": said}
            with mock.patch.dict(os.environ, env):
                got = self.run_update(self.made_in((f"x{number}", "uv", "tools", "tabstop")))
            self.assertNotIn(home, got[1] + got[2], exit_code)
            self.assertIn("installed ~/.local/share/uv/tools/tabstop", got[stream], exit_code)

    def test_a_failed_upgrade_does_not_claim_the_install_is_unchanged(self):
        self.install("uv")
        with mock.patch.dict(os.environ, {"FAKE_EXIT": "3"}):
            _code, _out, err = self.run_update(self.made_in(("x", "uv", "tools", "tabstop")))
        self.assertNotIn("left as it was", err)
        self.assertNotIn("Nothing was changed", err)
        self.assertIn("tabstop --version", err)

    def test_a_timed_out_upgrade_says_the_outcome_is_not_known(self):
        self.install("uv")

        real = subprocess.run

        def slow(argv, **kwargs):
            if "upgrade" not in argv:
                return real(argv, **kwargs)  # the question about the tools folder is answered
            raise subprocess.TimeoutExpired(argv, 1)

        with mock.patch.object(update.subprocess, "run", slow):
            code, _out, err = self.run_update(self.made_in(("x", "uv", "tools", "tabstop")))
        self.assertEqual(code, 1)
        self.assertIn("did not finish", err)
        self.assertNotIn("Nothing was changed", err)
        self.assertIn("tabstop --version", err)

    def test_an_unknown_install_prints_both_commands_and_runs_nothing(self):
        self.install("uv", "pipx")
        code, out, err = self.run_update()
        self.assertEqual(code, 2)
        self.assertIn("cannot tell whether uv or pipx installed this copy", err)
        self.assertIn("uv tool upgrade tabstop", err)
        self.assertIn("pipx upgrade tabstop", err)
        self.assertIn("Nothing was changed", err)
        self.assertEqual(self.calls(), ["tool dir", "environment --value PIPX_LOCAL_VENVS"])
        self.assertEqual(out, "")

    def test_a_manager_that_is_not_on_the_path_is_said_and_changes_nothing(self):
        code, _out, err = self.run_update(self.made_in(("x", "pipx", "venvs", "tabstop")))
        self.assertEqual(code, 1)
        self.assertIn("could not run pipx", err)
        self.assertEqual(self.calls(), [])


class Changes(unittest.TestCase):
    def say(self, old, new):
        out = io.StringIO()
        with redirect_stdout(out):
            update.changes(old, new, SAMPLE)
        return out.getvalue()

    def test_sections_after_the_old_version_up_to_the_new_print_newest_first(self):
        out = self.say("0.4.0", "0.6.0")
        self.assertIn("Tabstop was updated from 0.4.0 to 0.6.0.", out)
        self.assertLess(out.index("0.6.0 (2026-12-09)"), out.index("0.5.1 (2026-12-05)"))
        self.assertLess(out.index("0.5.1"), out.index("0.5.0 (2026-12-02)"))
        for kept in ("- Six.", "- Five one.", "- Five."):
            self.assertIn(kept, out)
        for left in ("- Four.", "Not yet", "Unreleased"):
            self.assertNotIn(left, out)

    def test_the_new_version_bounds_the_sections(self):
        out = self.say("0.4.0", "0.5.0")
        self.assertIn("- Five.", out)
        self.assertNotIn("- Six.", out)

    def test_the_same_version_says_there_was_nothing_newer(self):
        self.assertIn("nothing newer", self.say("0.6.0", "0.6.0"))

    def test_no_changelog_says_where_to_read_it(self):
        out = io.StringIO()
        with redirect_stdout(out):
            update.changes("0.4.0", "0.5.0", "")
        self.assertIn("holds no changelog", out.getvalue())

    def test_a_section_prints_as_wrapped_plain_prose(self):
        body = "### Fixed\n\n- " + "word " * 30 + "The reason is that a reason."
        out = changelog.plain(body, 40)
        self.assertTrue(out.startswith("Fixed\n\n- word"))
        self.assertTrue(all(len(line) <= 40 for line in out.splitlines()))
        self.assertIn("The reason is that a reason", out.replace("\n  ", " "))

    def test_the_shipped_changelog_covers_this_version(self):
        import tabstop

        found = changelog.between(changelog.bundled(), "0.0.1", tabstop.__version__)
        self.assertEqual(found[0][0], tabstop.__version__)


class Wiring(unittest.TestCase):
    def run_tabstop(self, *argv):
        env = dict(os.environ, TABSTOP_DB=str(Path(tempfile.gettempdir()) / "tabstop-update.db"))
        return subprocess.run(
            [sys.executable, str(ROOT / "tabstop.py"), *argv],
            capture_output=True,
            text=True,
            env=env,
            stdin=subprocess.DEVNULL,
        )

    def test_the_new_copy_prints_what_changed_since_a_version(self):
        done = self.run_tabstop("update", "--changes-since", "0.2.9")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Tabstop was updated from 0.2.9 to", done.stdout)
        self.assertIn("\nAdded\n", done.stdout)
        self.assertNotIn("###", done.stdout)
        self.assertNotIn(" Why: ", done.stdout)

    def test_a_program_cannot_run_update_without_a_terminal(self):
        done = self.run_tabstop("update")
        self.assertEqual(done.returncode, 2)
        self.assertIn("only when its input is a terminal", done.stderr)

    def test_help_lists_update_and_names_the_commands(self):
        done = self.run_tabstop("help", "update")
        self.assertIn("uv tool upgrade tabstop", done.stdout)
        self.assertIn("pipx", done.stdout)
        self.assertNotIn("--changes-since", done.stdout)


class NoNetwork(unittest.TestCase):
    """Tabstop's own code imports no network library. Its package manager does the downloading."""

    LIBRARIES = frozenset({
        "socket", "ssl", "http", "urllib", "ftplib", "smtplib", "poplib", "imaplib",
        "telnetlib", "xmlrpc", "requests", "httpx", "aiohttp", "urllib3", "websockets",
    })  # fmt: skip

    def test_no_module_of_the_package_imports_a_network_library(self):
        for path in sorted((ROOT / "src" / "tabstop").rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                for name in names:
                    with self.subTest(file=path.name, name=name):
                        board = ROOT / "src" / "tabstop" / "cli" / "commands" / "board.py"
                        if path == board and name == "http.server":
                            continue
                        self.assertNotIn(name.split(".")[0], self.LIBRARIES)


if __name__ == "__main__":
    unittest.main()

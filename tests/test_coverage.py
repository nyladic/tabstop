"""How a folder is covered by Tabstop hooks, and by how many sources: none, plugin, settings or
both. One function per tool answers it, and install, status and folders use it."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
sys.path.insert(0, str(HERE))

from tabstop.cli import coverage, plugins
from test_cli import CliTest, tool_path


def entry(**more):
    return {"id": "tabstop@tabstop", "version": "0.5.0", "scope": "user", "enabled": True, **more}


class Function(unittest.TestCase):
    def setUp(self):
        plugins.forget()
        self.addCleanup(plugins.forget)

    def asked(self, listing):
        patch = mock.patch.object(plugins, "ask", return_value=plugins.Asked(listing))
        self.ask = patch.start()
        self.addCleanup(patch.stop)

    def test_a_user_scope_plugin_covers_every_folder(self):
        self.asked([entry()])
        self.assertEqual(coverage.claude_plugin("/srv/shop").state, coverage.ON)

    def test_a_project_plugin_covers_only_its_own_project(self):
        self.asked([entry(scope="project", projectPath="/srv/other", projectEnabled=False)])
        self.assertEqual(coverage.claude_plugin("/srv/shop").state, coverage.OFF)
        plugins.forget()
        self.asked([entry(scope="project", projectPath="/srv/shop", projectEnabled=True)])
        self.assertEqual(coverage.claude_plugin("/srv/shop/app").state, coverage.ON)

    def test_only_our_own_marketplace_counts(self):
        self.asked([entry(id="tabstop@elsewhere"), entry(id="tabstop-tools@tabstop")])
        self.assertEqual(coverage.claude_plugin("/srv/shop").state, coverage.OFF)

    def test_the_answer_is_asked_once_per_run(self):
        self.asked([entry()])
        for _ in range(3):
            coverage.claude_plugin("/srv/shop")
        self.assertEqual(self.ask.call_count, 1)

    def test_codex_counts_only_our_marketplace_and_enabled(self):
        for name, market, enabled, want in (
            ("tabstop", "tabstop", True, True),
            ("tabstop", "other", True, False),
            ("tabstop", "tabstop", False, False),
        ):
            with self.subTest(market=market, enabled=enabled):
                plugins.forget()
                self.asked(
                    {"installed": [{"name": name, "marketplaceName": market, "enabled": enabled}]}
                )
                self.assertEqual(coverage.codex_plugin("/home").state == coverage.ON, want)

    def test_a_tool_that_is_missing_slow_failing_or_unreadable_covers_nothing(self):
        import subprocess

        slow = subprocess.TimeoutExpired("claude", 5)
        for label, run in (
            ("slow", mock.Mock(side_effect=slow)),
            ("cannot start", mock.Mock(side_effect=OSError("no"))),
            ("fails", mock.Mock(return_value=mock.Mock(returncode=1, stdout="[]"))),
            ("not json", mock.Mock(return_value=mock.Mock(returncode=0, stdout="hello"))),
            ("wrong shape", mock.Mock(return_value=mock.Mock(returncode=0, stdout='{"a": 1}'))),
            (
                "no scope",
                mock.Mock(
                    return_value=mock.Mock(
                        returncode=0, stdout='[{"id": "tabstop@tabstop", "enabled": true}]'
                    )
                ),
            ),
        ):
            with self.subTest(label), mock.patch("subprocess.run", run):
                plugins.forget()
                with mock.patch("shutil.which", return_value="/bin/claude"):
                    answer = coverage.claude_plugin("/srv/shop")
                self.assertEqual(answer.state, coverage.UNKNOWN)
                self.assertTrue(answer.reason)

    def test_a_failed_ask_is_unknown_never_off(self):
        patch = mock.patch.object(plugins, "ask", return_value=plugins.Asked(None, "claude failed"))
        patch.start()
        self.addCleanup(patch.stop)
        answer = coverage.claude_plugin("/srv/shop")
        self.assertEqual((answer.state, answer.reason), (coverage.UNKNOWN, "claude failed"))
        self.assertEqual(coverage.codex_plugin("/home").state, coverage.UNKNOWN)

    def test_the_four_states(self):
        self.assertEqual(coverage.state(False, False), coverage.NONE)
        self.assertEqual(coverage.state(True, False), coverage.PLUGIN)
        self.assertEqual(coverage.state(False, True), coverage.SETTINGS)
        self.assertEqual(coverage.state(True, True), coverage.BOTH)


class Runs(CliTest):
    def setUp(self):
        super().setUp()
        self.bin = self.dir / "bin"
        tool_path(self.bin, False)
        self.env["PATH"] = f"{self.bin}{os.pathsep}{self.env['PATH']}"
        self.folder = self.dir / "proj"
        self.folder.mkdir()

    def claude(self, listing):
        stub = self.bin / "claude"
        stub.write_text(f"#!/bin/sh\nprintf '%s\\n' '{json.dumps(listing)}'\n")
        stub.chmod(0o755)

    def local(self):
        path = self.folder / ".claude" / "settings.local.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def said(self, *arguments):
        done = self.run_tabstop(*arguments, cwd=self.folder)
        return " ".join((done.stdout + done.stderr).split())

    def claude_fails(self):
        stub = self.bin / "claude"
        stub.write_text("#!/bin/sh\nexit 1\n")
        stub.chmod(0o755)

    def test_an_unknown_plugin_state_writes_no_hooks_and_says_how_to_add_them(self):
        self.claude_fails()
        done = self.run_tabstop("install", str(self.folder), tty=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("hooks", self.local())
        said = " ".join(done.stdout.split())
        self.assertIn("could not ask Claude Code whether the Tabstop plugin is on", said)
        self.assertIn("tabstop install --hooks", said)
        self.assertIn(self.folder.name, said)
        self.assertNotIn("starts with a line from Tabstop", said)  # no hooks ran, so no promise

    def test_the_hooks_flag_writes_them_without_asking(self):
        self.claude([entry()])  # the plugin is on, and the person asks for hooks anyway
        self.run_tabstop("install", "--hooks", str(self.folder), tty=True)
        self.assertEqual(set(self.local()["hooks"]), {"SessionStart", "UserPromptSubmit", "Stop"})

    def test_status_says_it_could_not_check_when_the_tool_does_not_answer(self):
        self.claude([])
        self.run_tabstop("install", str(self.folder), tty=True)
        self.claude_fails()
        said = self.said("status")
        self.assertIn("could not check whether the Tabstop plugin is on", said)
        self.assertNotIn("no hooks cover", said)

    def test_the_hooks_flag_is_in_the_help(self):
        self.assertIn("--hooks", self.run_tabstop("install", "--help").stdout)

    def test_a_plugin_for_another_project_leaves_the_hooks_to_install(self):
        self.claude([entry(scope="project", projectPath="/srv/other", projectEnabled=False)])
        self.run_tabstop("install", str(self.folder), tty=True)
        self.assertEqual(set(self.local()["hooks"]), {"SessionStart", "UserPromptSubmit", "Stop"})

    def test_status_says_install_again_when_the_plugin_went_and_no_hooks_remain(self):
        self.claude([entry()])
        self.run_tabstop("install", str(self.folder), tty=True)
        self.assertNotIn("hooks", self.local())
        self.claude([])  # claude plugin uninstall
        said = self.said("status")
        self.assertIn("no hooks cover", said)
        self.assertIn("run tabstop install", said)

    def test_status_is_quiet_when_exactly_one_source_covers_the_project(self):
        self.claude([])
        self.run_tabstop("install", str(self.folder), tty=True)  # settings hooks only
        self.assertNotIn("hooks cover", self.said("status"))
        self.assertNotIn("beside the plugin", self.said("status"))

    def test_status_warns_when_both_sources_cover_the_project(self):
        self.claude([])
        self.run_tabstop("install", str(self.folder), tty=True)
        self.claude([entry()])
        self.assertIn("beside the plugin", self.said("status"))

    def test_status_with_both_sources_gives_the_warning_and_the_one_cleanup_command(self):
        self.claude([])
        self.run_tabstop("install", str(self.folder), tty=True)
        self.claude([entry()])
        said = self.said("status")
        self.assertIn("runs Tabstop hooks beside the plugin or another Tabstop", said)
        self.assertIn("so a call can answer twice.", said)
        self.assertIn(f"To remove them, run tabstop uninstall --hooks-only {self.folder}.", said)

    def test_status_with_user_settings_hooks_gives_the_global_cleanup_command(self):
        config = self.dir / "claudecfg"
        config.mkdir()
        self.env["CLAUDE_CONFIG_DIR"] = str(config)
        old = {"type": "command", "command": "python3 /old/tabstop.py hook # tabstop-hook"}
        (config / "settings.json").write_text(
            json.dumps({"hooks": {"SessionStart": [{"hooks": [old]}]}})
        )
        self.claude([entry()])
        said = self.said("status")
        self.assertIn("To remove them, run tabstop uninstall --hooks-only --global.", said)
        self.assertNotIn("--hooks-only --global FOLDER", said)


class CodexRuns(CliTest):
    def setUp(self):
        super().setUp()
        self.bin = self.dir / "bin"
        tool_path(self.bin, False)
        self.env["PATH"] = f"{self.bin}{os.pathsep}{self.env['PATH']}"
        self.home_dir = self.dir / "codexhome"
        self.home_dir.mkdir()
        self.env["CODEX_HOME"] = str(self.home_dir)
        self.folder = self.dir / "proj"
        self.folder.mkdir()

    def codex(self, installed):
        stub = self.bin / "codex"
        body = json.dumps({"installed": installed})
        stub.write_text(f"#!/bin/sh\nprintf '%s\\n' '{body}'\n")
        stub.chmod(0o755)

    def said(self):
        done = self.run_tabstop("status", cwd=self.folder)
        return " ".join((done.stdout + done.stderr).split())

    def test_status_warns_when_hooks_json_and_the_codex_plugin_both_run(self):
        self.codex([])
        self.run_tabstop("install", str(self.folder), tty=True)
        self.run_tabstop("install", "--codex", tty=True)  # hooks.json written
        self.assertTrue((self.home_dir / "hooks.json").exists())
        self.codex([{"name": "tabstop", "marketplaceName": "tabstop", "enabled": True}])
        self.assertIn("To remove them, run tabstop install --codex.", self.said())

    def test_status_says_install_codex_when_nothing_covers_codex(self):
        self.codex([])
        self.run_tabstop("install", str(self.folder), tty=True)
        self.run_tabstop("install", "--codex", tty=True)
        (self.home_dir / "hooks.json").unlink()
        self.assertIn("run tabstop install --codex", self.said())


if __name__ == "__main__":
    unittest.main()

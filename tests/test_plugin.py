"""The Claude Code plugin: its files, the missing command, and never delivering a hook twice.
Spec: docs/plugin-spec.md. Each test name is the one that spec names for its check."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(HERE))

from test_cli import CliTest, tool_path

PLUGIN_ID = "tabstop@tabstop"
EVENTS = {"SessionStart": ("hook", 15), "UserPromptSubmit": ("prompt", 5), "Stop": ("stop", 5)}


def load(name):
    return json.loads((ROOT / name).read_text())


def package_version():
    return re.search(r'(?m)^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text()).group(1)


class Files(unittest.TestCase):
    def test_manifest_names_tabstop_and_pins_the_package_version(self):
        manifest = load("plugin/.claude-plugin/plugin.json")
        self.assertEqual(manifest["name"], "tabstop")
        self.assertEqual(manifest["version"], package_version())

    def test_marketplace_has_one_entry_that_is_this_repository(self):
        market = load(".claude-plugin/marketplace.json")
        self.assertEqual(market["name"], "tabstop")
        self.assertTrue(market["description"])  # the real validator warns without one
        self.assertEqual(
            [(p["name"], p["source"]) for p in market["plugins"]], [("tabstop", "./plugin")]
        )

    def test_hooks_json_has_exactly_the_events_install_writes(self):
        hooks = load("plugin/hooks/hooks.json")["hooks"]
        self.assertEqual(set(hooks), set(EVENTS))
        for event, (argument, seconds) in EVENTS.items():
            with self.subTest(event=event):
                (group,) = hooks[event]
                (one,) = group["hooks"]
                self.assertEqual(one["type"], "command")
                self.assertEqual(one["timeout"], seconds)
                self.assertIn(f"TABSTOP_VIA=plugin exec tabstop {argument}", one["command"])

    def test_nothing_else_ships_in_the_plugin(self):
        for name in ("bin", "commands", "skills", "agents", ".mcp.json", "monitors", "hooks"):
            self.assertFalse((ROOT / name).exists(), name)  # none at the repository root either
        self.assertEqual(
            [p.name for p in (ROOT / ".claude-plugin").iterdir()], ["marketplace.json"]
        )
        self.assertEqual(
            sorted(p.name for p in (ROOT / "plugin").iterdir()), [".claude-plugin", "hooks"]
        )
        self.assertEqual(
            [p.name for p in (ROOT / "plugin/.claude-plugin").iterdir()], ["plugin.json"]
        )
        self.assertEqual([p.name for p in (ROOT / "plugin/hooks").iterdir()], ["hooks.json"])

    def test_install_and_the_plugin_agree_on_events_and_timeouts(self):
        from tabstop.cli.commands import install as install_module

        source = Path(install_module.__file__).read_text()
        for event, (argument, seconds) in EVENTS.items():
            self.assertRegex(source, rf'\("{event}", "{argument}", {seconds}\)')


class Plugin(CliTest):
    def setUp(self):
        super().setUp()
        self.claude = self.dir / "claude"
        self.claude.mkdir()
        self.home = self.dir / "home"
        self.home.mkdir()
        self.env["CLAUDE_CONFIG_DIR"] = str(self.claude)
        self.env["HOME"] = str(self.home)
        self.bin = self.dir / "bin"
        tool_path(self.bin, False)
        self.hooks = load("plugin/hooks/hooks.json")["hooks"]

    def shim(self):
        """A tabstop on the path that runs this checkout, as an installed command would."""
        stub = self.bin / "tabstop"
        stub.write_text(f'#!/bin/sh\nexec {sys.executable} {ROOT / "tabstop.py"} "$@"\n')
        stub.chmod(0o755)

    def enable_plugin(self, where=None, value=True):
        path = Path(where) if where else self.claude / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"enabledPlugins": {PLUGIN_ID: value}}))

    def plugin_hook(self, event, stdin="{}"):
        env = {**self.env, "PATH": str(self.bin)}
        command = self.hooks[event][0]["hooks"][0]["command"]
        return subprocess.run(
            ["sh", "-c", command],
            input=stdin,
            text=True,
            capture_output=True,
            env=env,
            cwd=self.dir,
            timeout=60,
        )

    def settings_hook(self, argument="hook"):
        return self.run_tabstop(argument, stdin=json.dumps({"cwd": "/work/alpha"}))

    def project(self, name="proj"):
        folder = self.dir / name
        folder.mkdir()
        return folder

    # missing command

    def test_session_start_without_the_command_prints_one_plain_line_and_exits_0(self):
        result = self.plugin_hook("SessionStart")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("needs the tabstop command", lines[0])
        self.assertIn("uv tool install git+https://github.com/nyladic/tabstop", lines[0])
        self.assertNotRegex(lines[0].split("run ")[0], r"[:;]")

    def test_the_other_events_without_the_command_are_silent_and_exit_0(self):
        for event in ("UserPromptSubmit", "Stop"):
            with self.subTest(event=event):
                result = self.plugin_hook(event)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_with_the_command_the_plugin_hook_gives_the_card(self):
        self.shim()
        self.session().ai("tabstop decided: use sqlite")
        self.run_tabstop("read")
        result = self.plugin_hook("SessionStart", json.dumps({"cwd": "/work/alpha"}))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "use sqlite", json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        )

    # never twice

    def test_without_the_plugin_the_settings_hook_still_runs(self):
        self.session().ai("tabstop decided: use sqlite")
        self.assertIn("use sqlite", self.context())

    def test_with_the_plugin_on_the_settings_copy_is_silent_and_the_plugin_copy_speaks_once(self):
        self.shim()
        self.session().ai("tabstop decided: use sqlite")
        self.enable_plugin()
        stdin = json.dumps({"cwd": "/work/alpha"})
        settings = self.settings_hook()
        plugin = self.plugin_hook("SessionStart", stdin)
        self.assertEqual((settings.returncode, settings.stdout), (0, ""))
        delivered = [r for r in (settings, plugin) if "use sqlite" in r.stdout]
        self.assertEqual(len(delivered), 1)
        self.assertIs(delivered[0], plugin)

    def test_every_event_yields_to_the_plugin_not_only_the_card(self):
        self.enable_plugin()
        for argument in ("hook", "prompt", "stop"):
            with self.subTest(event=argument):
                result = self.settings_hook(argument)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_a_plugin_enabled_in_the_project_settings_also_silences_the_settings_copy(self):
        folder = self.project()
        for name in ("settings.json", "settings.local.json"):
            with self.subTest(file=name):
                self.enable_plugin(folder / ".claude" / name)
                self.session().ai("tabstop decided: use sqlite")
                result = self.run_tabstop(
                    "hook", stdin=json.dumps({"cwd": "/work/alpha"}), cwd=folder
                )
                self.assertEqual(result.stdout, "")
                (folder / ".claude" / name).unlink()

    def test_a_disabled_or_absent_plugin_never_silences_the_settings_copy(self):
        self.session().ai("tabstop decided: use sqlite")
        self.enable_plugin(value=False)
        self.assertIn("use sqlite", self.context())
        (self.claude / "settings.json").write_text("{not json")
        self.assertIn("use sqlite", self.context())

    def test_when_the_plugin_is_off_again_the_settings_copy_resumes(self):
        self.session().ai("tabstop decided: use sqlite")
        self.enable_plugin()
        self.assertEqual(self.settings_hook().stdout, "")
        (self.claude / "settings.json").unlink()
        self.assertIn("use sqlite", self.context())

    def test_install_with_the_plugin_on_adds_no_hooks_and_says_why(self):
        self.enable_plugin()
        folder = self.project()
        result = self.run_tabstop("install", str(folder), tty=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((folder / ".claude" / "settings.local.json").exists())
        self.assertIn("plugin", result.stdout)
        self.assertNotRegex(result.stdout, r"changed\s+hooks in")
        self.assertIn(str(folder), self.run_tabstop("folders", "--json").stdout)

    def test_install_with_the_plugin_off_still_writes_the_hooks(self):
        folder = self.project()
        self.run_tabstop("install", str(folder), tty=True)
        written = json.loads((folder / ".claude" / "settings.local.json").read_text())
        self.assertEqual(set(written["hooks"]), set(EVENTS))

    def test_install_with_the_plugin_on_keeps_hooks_an_earlier_install_wrote(self):
        folder = self.project()
        self.run_tabstop("install", str(folder), tty=True)
        before = (folder / ".claude" / "settings.local.json").read_text()
        self.enable_plugin()
        result = self.run_tabstop("install", str(folder), tty=True)
        self.assertEqual((folder / ".claude" / "settings.local.json").read_text(), before)
        self.assertIn("tabstop uninstall", result.stdout)

    def test_uninstall_after_a_plugin_install_leaves_no_settings_file_behind(self):
        self.enable_plugin()
        folder = self.project()
        self.run_tabstop("install", str(folder), tty=True)
        result = self.run_tabstop("uninstall", str(folder), tty=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((folder / ".claude" / "settings.local.json").exists())
        self.assertEqual(json.loads(self.run_tabstop("folders", "--json").stdout)["folders"], [])

    def test_folders_reports_the_plugin_and_the_settings_hooks_together(self):
        folder = self.project()
        self.run_tabstop("install", str(folder), tty=True)
        self.assertNotIn("plugin", self.run_tabstop("folders").stdout.lower())
        self.enable_plugin()
        shown = self.run_tabstop("folders").stdout
        self.assertIn("settings.local.json", shown)
        self.assertRegex(shown, r"(?i)plugin is on")


class Docs(unittest.TestCase):
    def read(self, name):
        return (ROOT / name).read_text()

    def test_the_documented_install_and_uninstall_commands_are_the_real_ones(self):
        for name in ("README.md", "docs/install.md"):
            text = self.read(name)
            with self.subTest(doc=name):
                self.assertIn("claude plugin marketplace add nyladic/tabstop", text)
                self.assertIn(f"claude plugin install {PLUGIN_ID}", text)
        install = self.read("docs/install.md")
        self.assertIn(f"claude plugin uninstall {PLUGIN_ID}", install)
        self.assertIn("claude plugin marketplace remove tabstop", install)
        self.assertIn(f"claude plugin uninstall {PLUGIN_ID}", self.read("docs/reference.md"))

    def test_the_changelog_names_the_plugin_under_unreleased(self):
        unreleased = self.read("CHANGELOG.md").split("## [Unreleased]", 1)[1].split("\n## [", 1)[0]
        self.assertIn("plugin", unreleased)

    def test_the_spec_names_a_test_that_exists_for_every_check(self):
        spec = self.read("docs/plugin-spec.md")
        mine = Path(__file__).read_text()
        names = set(re.findall(r"`(test_[a-z0-9_]+)`", spec))
        self.assertGreaterEqual(len(names), 15)
        for name in names:
            with self.subTest(test=name):
                self.assertRegex(mine, rf"def {name}\(")


if __name__ == "__main__":
    unittest.main()

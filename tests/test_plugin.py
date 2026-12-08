"""The Claude Code plugin: its files, the missing command, and never delivering a hook twice.
Spec: docs/plugin-spec.md. Each test name is the one that spec names for its check."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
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
                self.assertIn(f"exec tabstop {argument}", one["command"])

    def test_nothing_else_ships_in_the_plugin(self):
        for name in ("bin", "commands", "skills", "agents", ".mcp.json", "monitors", "hooks"):
            self.assertFalse((ROOT / name).exists(), name)  # none at the repository root either
        self.assertEqual(
            [p.name for p in (ROOT / ".claude-plugin").iterdir()], ["marketplace.json"]
        )
        self.assertEqual(
            sorted(p.name for p in (ROOT / "plugin").iterdir()),
            [".claude-plugin", ".codex-plugin", "hooks"],
        )
        self.assertEqual(
            [p.name for p in (ROOT / "plugin/.codex-plugin").iterdir()], ["plugin.json"]
        )
        self.assertEqual([p.name for p in (ROOT / ".agents").iterdir()], ["plugins"])
        self.assertEqual(
            [p.name for p in (ROOT / ".agents/plugins").iterdir()], ["marketplace.json"]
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

    def hook_input(self, session="sess-1", **more):
        return json.dumps({"cwd": "/work/alpha", "session_id": session, **more})

    def test_without_the_plugin_the_settings_hook_still_runs(self):
        self.session().ai("tabstop decided: use sqlite")
        self.assertIn("use sqlite", self.context())

    def test_the_second_copy_of_one_hook_is_silent_however_each_was_loaded(self):
        self.shim()
        self.session().ai("tabstop decided: use sqlite")
        self.run_tabstop("read")
        stdin = self.hook_input()
        first = self.plugin_hook("SessionStart", stdin)  # as the plugin loads it
        second = self.settings_hook_with(stdin)  # as settings load it
        third = self.plugin_hook("SessionStart", stdin)  # a second plugin load, --plugin-dir
        self.assertIn("use sqlite", first.stdout)
        for later in (second, third):
            self.assertEqual((later.returncode, later.stdout, later.stderr), (0, "", ""))

    def settings_hook_with(self, stdin, argument="hook"):
        return self.run_tabstop(argument, stdin=stdin)

    def test_a_plugin_listed_in_any_settings_file_changes_nothing(self):
        self.session().ai("tabstop decided: use sqlite")
        folder = self.project()
        self.enable_plugin()
        self.enable_plugin(folder / ".claude" / "settings.json")
        result = self.run_tabstop("hook", stdin=self.hook_input(), cwd=folder)
        self.assertIn("use sqlite", result.stdout)  # no settings file is read to decide

    def test_a_different_session_or_source_speaks_again(self):
        self.session().ai("tabstop decided: use sqlite")
        for stdin in (
            self.hook_input("a"),
            self.hook_input("b"),
            self.hook_input("b", source="compact"),
            self.hook_input("b", source="resume"),
        ):
            with self.subTest(stdin=stdin):
                self.assertIn("use sqlite", self.settings_hook_with(stdin).stdout)

    def test_a_hook_without_a_usable_session_id_always_runs(self):
        self.session().ai("tabstop decided: use sqlite")
        for stdin in (
            json.dumps({"cwd": "/work/alpha"}),
            json.dumps({"cwd": "/work/alpha", "session_id": ""}),
            json.dumps({"cwd": "/work/alpha", "session_id": 7}),
            json.dumps(["session_id"]),
        ):
            for _ in range(2):
                with self.subTest(stdin=stdin):
                    got = self.settings_hook_with(stdin)
                    self.assertEqual(got.returncode, 0)
                    if stdin.startswith("{"):
                        self.assertIn("use sqlite", got.stdout)

    def test_each_prompt_is_claimed_apart_and_a_missing_prompt_id_never_silences(self):
        self.session().ai("tabstop decided: use sqlite")
        from tabstop.hooks import once

        folder = self.dir / "claims"
        for command in ("prompt", "stop"):
            same = json.dumps({"session_id": "s", "prompt_id": "p1"})
            other = json.dumps({"session_id": "s", "prompt_id": "p2"})
            bare = json.dumps({"session_id": "s"})
            with self.subTest(command=command):
                self.assertFalse(once.duplicate(command, same, folder))
                self.assertTrue(once.duplicate(command, same, folder))
                self.assertFalse(once.duplicate(command, other, folder))
                self.assertFalse(once.duplicate(command, bare, folder))
                self.assertFalse(once.duplicate(command, bare, folder))
        self.assertFalse(once.duplicate("hook", same, folder))  # another event, own claim

    def test_two_stores_in_one_folder_do_not_share_claims(self):
        from tabstop.hooks import once

        where = self.dir / "claims"
        stdin = json.dumps({"session_id": "s"})
        before = os.environ.get("TABSTOP_DB")
        try:
            os.environ["TABSTOP_DB"] = str(self.dir / "one.db")
            self.assertFalse(once.duplicate("hook", stdin, where))
            os.environ["TABSTOP_DB"] = str(self.dir / "two.db")
            self.assertFalse(once.duplicate("hook", stdin, where))
            self.assertTrue(once.duplicate("hook", stdin, where))
        finally:
            if before is None:
                os.environ.pop("TABSTOP_DB", None)
            else:
                os.environ["TABSTOP_DB"] = before

    def test_a_claim_is_forgotten_after_the_window(self):
        from tabstop.hooks import once

        folder = self.dir / "claims"
        stdin = json.dumps({"session_id": "s"})
        self.assertFalse(once.duplicate("hook", stdin, folder, now=1000.0))
        self.assertTrue(once.duplicate("hook", stdin, folder, now=1000.0 + once.START_WINDOW - 1))
        later = 1000.0 + once.START_WINDOW + 5
        self.assertFalse(once.duplicate("hook", stdin, folder, now=later))
        self.assertFalse(once.duplicate("hook", stdin, folder, now=1000.0 + once.WINDOW + 10))
        self.assertEqual(len(list(folder.iterdir())), 1)  # the old ones were pruned, not piled up

    def test_a_claim_with_a_future_time_is_forgotten(self):
        from tabstop.hooks import once

        folder = self.dir / "claims"
        stdin = json.dumps({"session_id": "s"})
        self.assertFalse(once.duplicate("hook", stdin, folder, now=1000.0))
        (stale,) = list(folder.iterdir())
        os.utime(stale, (1000.0 + 5000, 1000.0 + 5000))  # the clock stepped back since
        self.assertFalse(
            once.duplicate(
                "stop", json.dumps({"session_id": "t", "prompt_id": "p"}), folder, now=1000.0
            )
        )
        self.assertFalse(stale.exists())

    def test_many_copies_at_once_give_exactly_one_answer(self):
        import threading

        from tabstop.hooks import once

        folder = self.dir / "claims"
        stdin = json.dumps({"session_id": "s"})
        got = []
        gate = threading.Barrier(16)

        def one():
            gate.wait()
            got.append(once.duplicate("hook", stdin, folder))

        threads = [threading.Thread(target=one) for _ in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(got.count(False), 1)
        self.assertEqual(got.count(True), 15)

    def test_a_claim_that_cannot_be_made_runs_the_hook(self):
        from tabstop.hooks import once

        blocked = self.dir / "claims"
        blocked.write_text("a file where the folder should be")
        stdin = json.dumps({"session_id": "s"})
        self.assertFalse(once.duplicate("hook", stdin, blocked))
        self.assertFalse(once.duplicate("hook", stdin, blocked))
        self.assertFalse(once.duplicate("hook", "{not json", blocked))

    def test_the_claims_sit_beside_the_store_and_are_private(self):
        self.session().ai("tabstop decided: use sqlite")
        self.settings_hook_with(self.hook_input())
        folder = self.db_path.parent / "claims"
        self.assertTrue(folder.is_dir())
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        (one,) = list(folder.iterdir())
        self.assertRegex(one.name, r"^[0-9a-f]{32}$")  # a hash, never the session id
        self.assertEqual(one.read_bytes(), b"")

    def test_install_writes_the_hooks_whether_or_not_the_plugin_is_on(self):
        self.enable_plugin()
        folder = self.project()
        result = self.run_tabstop("install", str(folder), tty=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        written = json.loads((folder / ".claude" / "settings.local.json").read_text())
        self.assertEqual(set(written["hooks"]), set(EVENTS))
        self.assertRegex(result.stdout, r"changed\s+hooks in")

    def test_removing_the_plugin_leaves_an_installed_project_with_its_hooks(self):
        folder = self.project()
        self.enable_plugin()
        self.run_tabstop("install", str(folder), tty=True)
        (self.claude / "settings.json").unlink()  # claude plugin uninstall
        written = json.loads((folder / ".claude" / "settings.local.json").read_text())
        self.assertEqual(set(written["hooks"]), set(EVENTS))

    def test_an_empty_hooks_setting_the_owner_added_survives_install_and_uninstall(self):
        folder = self.project()
        settings = folder / ".claude" / "settings.local.json"
        for shape in ({"hooks": {}}, {}, {"hooks": {"Stop": []}}):
            with self.subTest(shape=shape):
                self.enable_plugin()
                settings.parent.mkdir(exist_ok=True)
                settings.write_text(json.dumps(shape))
                self.run_tabstop("install", str(folder), tty=True)
                (self.claude / "settings.json").unlink()
                settings.write_text(json.dumps({"hooks": {}}))  # the owner adds it afterwards
                self.run_tabstop("install", str(folder), tty=True)
                self.run_tabstop("uninstall", str(folder), tty=True)
                self.assertEqual(json.loads(settings.read_text()), {"hooks": {}})

    def test_folders_names_only_files_that_exist_and_says_nothing_of_the_plugin(self):
        folder = self.project()
        other = self.project("other")
        self.run_tabstop("install", str(folder), tty=True)
        self.enable_plugin(other / ".claude" / "settings.json")  # on for one project only
        said = self.run_tabstop("install", str(other), tty=True)
        self.assertEqual(said.returncode, 0, said.stderr)
        shown = self.run_tabstop("folders").stdout
        self.assertNotIn("plugin", shown.lower())
        listed = json.loads(self.run_tabstop("folders", "--json").stdout)["folders"]
        self.assertTrue(listed)
        for entry in listed:
            for file in [entry["settings"], *entry["settings_more"]]:
                self.assertTrue(Path(file).exists(), file)

    def test_the_command_is_missing_message_names_the_version_and_both_remedies(self):
        line = self.plugin_hook("SessionStart").stdout
        self.assertIn("0.5.0", line)
        self.assertRegex(line, r"(?i)\bPATH\b")
        self.assertIn("uv tool install git+https://github.com/nyladic/tabstop", line)
        self.assertEqual(len(line.splitlines()), 1)
        self.assertNotIn("TABSTOP_VIA", json.dumps(self.hooks))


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

    def test_the_changelog_names_the_plugin_under_the_release_that_ships_it(self):
        section = self.read("CHANGELOG.md").split("## [0.5.0]", 1)[1].split("\n## [", 1)[0]
        self.assertIn("plugin", section)

    def test_the_release_commits_every_place_that_names_the_version(self):
        workflow = self.read(".github/workflows/release.yml")
        release = self.read("scripts/release.py")
        self.assertIn("plugin/.claude-plugin/plugin.json", release)
        self.assertRegex(workflow, r"git add [^\n]*plugin/\.claude-plugin/plugin\.json")
        self.assertIn("plugin/.codex-plugin/plugin.json", release)
        self.assertRegex(workflow, r"git add [^\n]*plugin/\.codex-plugin/plugin\.json")

    def test_the_release_says_0_5_0_in_every_place(self):
        self.assertEqual(package_version(), "0.5.0")
        self.assertEqual(load("plugin/.claude-plugin/plugin.json")["version"], "0.5.0")
        self.assertEqual(load("plugin/.codex-plugin/plugin.json")["version"], "0.5.0")
        self.assertRegex(self.read("CHANGELOG.md"), r"(?m)^## \[0\.5\.0\] - ")
        self.assertIn('__version__ = "0.5.0"', self.read("src/tabstop/__init__.py"))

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

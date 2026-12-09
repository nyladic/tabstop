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
        from tabstop.core import projects

        written = {event: (argument, seconds) for event, argument, seconds in projects.HOOKS}
        self.assertEqual(written, EVENTS)  # both installs are made from this one list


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

    def plugin_hook(self, event, stdin="{}", plugin_root=None):
        env = {k: v for k, v in self.env.items() if k != "PLUGIN_ROOT"}
        env["PATH"] = str(self.bin)
        if plugin_root:
            env["PLUGIN_ROOT"] = plugin_root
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

    # one source of hooks: the platform's own list says whether the plugin is on

    def fake_claude(self, listing, code=0):
        """A `claude` on the path whose `plugin list --json` prints `listing`."""
        stub = self.bin / "claude"
        stub.write_text(f"#!/bin/sh\nprintf '%s\\n' '{listing}'\nexit {code}\n")
        stub.chmod(0o755)
        self.env["PATH"] = f"{self.bin}{os.pathsep}{self.env['PATH']}"

    def plugin_listing(self, enabled=True, name=PLUGIN_ID):
        return json.dumps([{"id": name, "version": "0.5.0", "scope": "user", "enabled": enabled}])

    def local_settings(self, folder):
        path = folder / ".claude" / "settings.local.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def test_install_with_the_plugin_on_writes_no_hooks_and_still_turns_the_project_on(self):
        self.fake_claude(self.plugin_listing())
        folder = self.project()
        done = self.run_tabstop("install", str(folder), tty=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("hooks", self.local_settings(folder))
        self.assertIn("plugin is on in Claude Code", " ".join(done.stdout.split()))
        shown = " ".join(self.run_tabstop("folders").stdout.split())
        self.assertIn(folder.name, shown)
        self.assertNotIn("settings.local.json", shown)  # no file holds hooks, so none is named
        self.assertIn("the Tabstop plugin runs the hooks", shown)

    def test_folders_names_a_settings_file_only_when_it_holds_our_hooks(self):
        folder = self.project()
        self.run_tabstop("install", str(folder), tty=True)  # no plugin: the file holds the hooks
        self.assertIn("settings.local.json", self.run_tabstop("folders").stdout)
        path = folder / ".claude" / "settings.local.json"
        path.write_text("{}")  # emptied by hand, so it holds none
        shown = " ".join(self.run_tabstop("folders").stdout.split())
        self.assertNotIn("settings.local.json", shown)
        self.assertRegex(shown, r"hooks\s+none")

    def test_folders_says_when_the_plugin_could_not_be_asked(self):
        folder = self.project()
        self.run_tabstop("install", str(folder), tty=True)
        (self.bin / "claude").unlink(missing_ok=True)
        (self.dir / "stub-bin" / "claude").unlink(missing_ok=True)
        shown = " ".join(self.run_tabstop("folders").stdout.split())
        self.assertIn("could not check", shown)

    def test_install_with_the_plugin_on_takes_out_an_earlier_copy_and_keeps_the_rest(self):
        folder = self.project()
        self.run_tabstop("install", str(folder), tty=True)  # no plugin yet: hooks are written
        path = folder / ".claude" / "settings.local.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "model": "x"}))
        self.fake_claude(self.plugin_listing())
        self.run_tabstop("install", str(folder), tty=True)
        self.assertEqual(self.local_settings(folder), {"model": "x"})

    def test_install_writes_the_hooks_when_the_plugin_is_known_to_be_off(self):
        folder = self.project()
        listings = {
            "plugin disabled": self.plugin_listing(False),
            "another plugin": self.plugin_listing(True, "other@tabstop"),
            "no plugins": "[]",
        }
        for label, listing in listings.items():
            with self.subTest(case=label):
                (folder / ".claude" / "settings.local.json").unlink(missing_ok=True)
                self.fake_claude(listing)
                self.run_tabstop("install", str(folder), tty=True)
                self.assertEqual(set(self.local_settings(folder)["hooks"]), set(EVENTS))

    def test_install_writes_no_hooks_when_the_plugin_state_is_unknown(self):
        folder = self.project()
        cases = {
            "no claude on the path": None,
            "claude fails": (self.plugin_listing(), 1),
            "not json": ("hello", 0),
        }
        for label, listing in cases.items():
            with self.subTest(case=label):
                (folder / ".claude" / "settings.local.json").unlink(missing_ok=True)
                if listing:
                    self.fake_claude(*listing)
                else:
                    (self.bin / "claude").unlink(missing_ok=True)
                    (self.dir / "stub-bin" / "claude").unlink(missing_ok=True)
                done = self.run_tabstop("install", str(folder), tty=True)
                self.assertNotIn("hooks", self.local_settings(folder))
                self.assertIn("tabstop install --hooks", " ".join(done.stdout.split()))

    def test_uninstall_after_a_plugin_install_turns_the_project_off_and_leaves_the_file(self):
        self.fake_claude(self.plugin_listing())
        folder = self.project()
        self.run_tabstop("install", str(folder), tty=True)
        done = self.run_tabstop("uninstall", str(folder), tty=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.local_settings(folder), {})

    def test_status_names_settings_hooks_that_run_beside_the_plugin(self):
        folder = self.project()
        self.run_tabstop("install", str(folder), tty=True)  # settings hooks, no plugin yet
        quiet = self.run_tabstop("status", cwd=folder)
        self.assertNotIn("beside the plugin", quiet.stdout + quiet.stderr)
        self.fake_claude(self.plugin_listing())  # the plugin is added afterwards
        late = self.run_tabstop("status", cwd=folder)
        said = " ".join((late.stdout + late.stderr).split())
        self.assertIn("settings.local.json runs Tabstop hooks beside the plugin", said)
        self.assertIn("run tabstop uninstall --hooks-only", said)

    def test_the_install_screen_claims_only_what_was_written(self):
        folder = self.project()
        self.fake_claude(self.plugin_listing())  # the plugin runs the hooks
        done = self.run_tabstop("install", str(folder), tty=True)
        said = " ".join(done.stdout.split())
        self.assertNotRegex(said, r"changed\s+hooks in")
        self.assertFalse((folder / ".claude" / "settings.local.json").exists())
        (self.bin / "claude").unlink()
        (self.dir / "stub-bin" / "claude").unlink(missing_ok=True)
        other = self.project("other")
        done = self.run_tabstop("install", str(other), tty=True)  # unknown: none written
        self.assertNotRegex(" ".join(done.stdout.split()), r"changed\s+hooks in")
        self.assertFalse((other / ".claude" / "settings.local.json").exists())

    def test_the_install_screen_says_hooks_were_written_when_they_were(self):
        folder = self.project()
        done = self.run_tabstop("install", str(folder), tty=True)
        self.assertRegex(" ".join(done.stdout.split()), r"changed hooks in")

    def test_status_for_a_named_project_checks_that_project_not_the_folder(self):
        here = self.project("here")
        named = self.project("named")
        self.run_tabstop("install", str(here), tty=True)  # settings hooks, so covered
        self.run_tabstop("install", str(named), tty=True)
        (named / ".claude" / "settings.local.json").write_text("{}")  # named has no hooks now
        late = self.run_tabstop("status", "named", cwd=here)
        said = " ".join((late.stdout + late.stderr).split())
        self.assertIn(f"on for {named.resolve()} but no hooks cover it", said)
        self.assertNotIn(f"on for {here.resolve()}", said)

    def test_folders_asks_claude_once_for_every_project(self):
        log = self.dir / "asked.log"
        stub = self.bin / "claude"
        stub.write_text(f"#!/bin/sh\necho x >> '{log}'\nprintf '%s\\n' '[]'\n")
        stub.chmod(0o755)
        self.env["PATH"] = f"{self.bin}{os.pathsep}{self.env['PATH']}"
        for name in ("one", "two", "three"):
            self.run_tabstop("install", str(self.project(name)), tty=True)
        log.unlink(missing_ok=True)
        self.run_tabstop("folders")
        self.assertEqual(len(log.read_text().split()), 1)

    def repository_with_a_subfolder(self):
        folder = self.project("repo")
        subprocess.run(["git", "init", "-q", str(folder)], check=True)
        inside = folder / "a" / "b"
        inside.mkdir(parents=True)
        return folder, inside

    def test_status_from_a_subfolder_finds_hooks_in_the_project_root(self):
        # Claude Code reads the repository root's settings in a session started below it
        folder, inside = self.repository_with_a_subfolder()
        self.run_tabstop("install", str(folder), tty=True)
        self.fake_claude(self.plugin_listing())
        late = self.run_tabstop("status", cwd=inside)
        said = " ".join((late.stdout + late.stderr).split())
        self.assertIn("settings.local.json runs Tabstop hooks beside the plugin", said)

    def test_install_from_a_subfolder_takes_out_the_root_copy_when_the_plugin_covers_it(self):
        folder, inside = self.repository_with_a_subfolder()
        self.run_tabstop("install", str(folder), tty=True)
        path = folder / ".claude" / "settings.local.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "model": "x"}))
        self.fake_claude(self.plugin_listing())
        done = self.run_tabstop("install", str(inside), tty=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.local_settings(folder), {"model": "x"})

    def test_the_session_reads_the_start_folders_files_and_the_roots_local_file_only(self):
        # checked live (Claude Code 2.1.339): the start folder's two files and the main checkout's
        # root settings.local.json; a folder between them and the root's settings.json are not read
        from tabstop.cli import settings

        folder, inside = self.repository_with_a_subfolder()
        real, here = os.path.realpath(folder), os.path.realpath(inside)
        self.assertEqual(
            settings.session_settings_files(str(inside)),
            [
                Path(here, ".claude", "settings.local.json"),
                Path(here, ".claude", "settings.json"),
                Path(real, ".claude", "settings.local.json"),
            ],
        )
        self.assertEqual(
            settings.session_settings_files(str(folder)),
            [Path(real, ".claude", "settings.local.json"), Path(real, ".claude", "settings.json")],
        )

    def repository_with_a_worktree(self):
        folder, _inside = self.repository_with_a_subfolder()
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(folder)]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "i"], check=True)
        tree = folder.parent / "tree"
        subprocess.run([*git, "worktree", "add", "-q", str(tree)], check=True)
        below = tree / "x" / "y"
        below.mkdir(parents=True)
        return folder, tree, below

    def test_install_from_a_worktree_subfolder_leaves_the_main_repositorys_settings_alone(self):
        folder, _tree, below = self.repository_with_a_worktree()
        self.run_tabstop("install", str(folder), tty=True)
        main = folder / ".claude" / "settings.local.json"
        before = main.read_text()
        self.fake_claude(self.plugin_listing())
        done = self.run_tabstop("install", str(below), tty=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(main.read_text(), before)

    def test_install_from_a_worktree_takes_out_its_own_copy_beside_the_plugin(self):
        _folder, tree, _below = self.repository_with_a_worktree()
        self.run_tabstop("install", str(tree), tty=True)
        own = tree / ".claude" / "settings.local.json"
        own.write_text(json.dumps({**json.loads(own.read_text()), "model": "x"}))
        self.fake_claude(self.plugin_listing())
        done = self.run_tabstop("install", str(tree), tty=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.local_settings(tree), {"model": "x"})

    def test_status_in_a_subfolder_says_no_hooks_when_only_the_roots_shared_file_holds_them(self):
        folder, inside = self.repository_with_a_subfolder()
        self.fake_claude(self.plugin_listing(enabled=False))
        self.run_tabstop("install", str(folder), tty=True)
        local = folder / ".claude" / "settings.local.json"
        (folder / ".claude" / "settings.json").write_text(local.read_text())
        local.unlink()  # the root's shared file is not read by a session started below it
        self.session("deep", cwd=str(inside)).ai("tabstop decided: use sqlite")
        self.run_tabstop("read")
        late = self.run_tabstop("status", cwd=inside)
        said = " ".join((late.stdout + late.stderr).split())
        self.assertIn("no hooks cover it", said)

    def test_hooks_only_uninstall_leaves_another_folders_settings_byte_identical(self):
        folder, inside = self.repository_with_a_subfolder()
        self.fake_claude(self.plugin_listing(enabled=False))
        self.run_tabstop("install", str(folder), tty=True)
        self.run_tabstop("install", str(inside), tty=True)
        other = folder / ".claude" / "settings.local.json"
        before = other.read_bytes()
        done = self.run_tabstop("uninstall", "--hooks-only", str(inside), stdin="y\n", tty=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(other.read_bytes(), before)
        self.assertNotIn("tabstop-hook", (inside / ".claude" / "settings.local.json").read_text())

    def test_the_duplicate_warning_names_the_folder_that_holds_the_hook_and_its_command_works(self):
        folder, inside = self.repository_with_a_subfolder()
        self.run_tabstop("install", str(folder), tty=True)  # the hook is in the root's local file
        self.session("deep", cwd=str(inside)).ai("tabstop decided: use sqlite")
        self.run_tabstop("read")
        self.fake_claude(self.plugin_listing())
        warned = " ".join(self.run_tabstop("status", cwd=inside).stderr.split())
        self.assertIn(f"tabstop uninstall --hooks-only {os.path.realpath(folder)}.", warned)
        self.assertNotIn(f"hooks-only {os.path.realpath(inside)}", warned)
        done = self.run_tabstop("uninstall", "--hooks-only", str(folder), stdin="y\n", tty=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        again = " ".join(self.run_tabstop("status", cwd=inside).stderr.split())
        self.assertNotIn("beside the plugin", again)

    def test_status_in_a_subfolder_with_its_own_hooks_warns_about_the_duplicate(self):
        folder, inside = self.repository_with_a_subfolder()
        self.run_tabstop("install", str(inside), tty=True)  # hooks in a/b/.claude, the plugin off
        self.fake_claude(self.plugin_listing())
        self.run_tabstop("install", str(folder), tty=True)  # the project is on at its root
        self.assertFalse((folder / ".claude" / "settings.local.json").exists())
        self.session("deep", cwd=str(inside)).ai("tabstop decided: use sqlite")
        self.run_tabstop("read")  # status now names the project by its root, not by this folder
        self.fake_claude(self.plugin_listing())
        late = self.run_tabstop("status", cwd=inside)
        said = " ".join((late.stdout + late.stderr).split())
        self.assertIn(str(inside / ".claude" / "settings.local.json"), said)
        self.assertIn("runs Tabstop hooks beside the plugin", said)

    def test_a_second_copy_of_a_session_start_stays_silent_and_a_call_without_a_source_prints(self):
        self.shim()
        self.session().ai("tabstop decided: use sqlite")
        self.run_tabstop("read")
        stdin = self.hook_input(source="resume")
        shown = [self.plugin_hook("SessionStart", stdin).stdout for _ in range(3)]
        self.assertIn("use sqlite", shown[0])
        self.assertEqual(shown[1:], ["", ""])  # one print for one start, whatever the source
        no_source = self.hook_input(session="sess-2")
        for _ in range(2):  # no exact key, so no claim, and each call prints
            self.assertIn("use sqlite", self.plugin_hook("SessionStart", no_source).stdout)

    def test_the_missing_command_message_names_the_tool_it_runs_under(self):
        # Codex sets PLUGIN_ROOT for a plugin hook, Claude Code does not (checked live in both)
        for root, named, other in (("/x", "Codex", "Claude Code"), (None, "Claude Code", "Codex")):
            with self.subTest(root=root):
                line = self.plugin_hook("SessionStart", plugin_root=root).stdout
                self.assertIn(f"PATH {named} uses", line)
                self.assertNotIn(other, line)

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
        # the release workflow numbers the Unreleased section, so the plugin is named there
        section = self.read("CHANGELOG.md").split("## [Unreleased]", 1)[1].split("\n## [", 1)[0]
        self.assertIn("plugin", section)

    def test_the_release_commits_every_place_that_names_the_version(self):
        workflow = self.read(".github/workflows/release.yml")
        release = self.read("scripts/release.py")
        self.assertIn("plugin/.claude-plugin/plugin.json", release)
        self.assertRegex(workflow, r"git add [^\n]*plugin/\.claude-plugin/plugin\.json")
        self.assertIn("plugin/.codex-plugin/plugin.json", release)
        self.assertRegex(workflow, r"git add [^\n]*plugin/\.codex-plugin/plugin\.json")

    def test_every_place_says_the_package_version_and_the_release_workflow_numbers_the_next(self):
        version = package_version()
        self.assertEqual(load("plugin/.claude-plugin/plugin.json")["version"], version)
        self.assertEqual(load("plugin/.codex-plugin/plugin.json")["version"], version)
        self.assertIn(f'__version__ = "{version}"', self.read("src/tabstop/__init__.py"))
        changelog = self.read("CHANGELOG.md")
        self.assertEqual(changelog.count("## [Unreleased]"), 1)
        self.assertRegex(changelog, rf"(?m)^## \[{re.escape(version)}\] - ")  # the last release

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

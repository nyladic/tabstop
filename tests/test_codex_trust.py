"""Codex hook trust. Spec: docs/codex-spec.md, "Hook trust".

Codex runs a hook only after it is trusted, and keeps that trust in config.toml, hashed per hook.
`tabstop install --codex` records it for Tabstop's three hooks through Codex's own app-server, and
`tabstop uninstall --codex` takes it back. These tests use a stand-in app-server (codexappfake.py)
in the protocol's shape, and one test uses the real codex when it is on the path, in a scratch home.
"""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
sys.path.insert(0, str(HERE))

import codexappfake
from tabstop.cli import codex_trust
from tabstop.cli.commands import codex as codex_command
from tabstop.cli.commands import folders as folders_command
from test_codex import CodexCase

OTHER = {"type": "command", "command": "echo mine", "timeout": 3}


class Trust(CodexCase):
    def setUp(self):
        super().setUp()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.use(codexappfake.make(self.bin))

    def use(self, program):
        patch = mock.patch.object(codex_trust, "binary", lambda: program)
        patch.start()
        self.addCleanup(patch.stop)

    def config(self):
        return self.home / "config.toml"

    def hooks(self):
        return self.home / "hooks.json"

    def state(self):
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.home)}):
            return codexappfake.read_state()

    def keys(self):
        return sorted(key.rsplit(":", 3)[1] for key in self.state())

    def test_install_trusts_the_three_hooks(self):
        codex_command.install_codex()
        self.assertEqual(self.keys(), ["session_start", "stop", "user_prompt_submit"])
        self.assertEqual(codex_trust.state(str(self.home)), codex_trust.TRUSTED)

    def test_install_trusts_no_other_hook_in_the_same_file(self):
        self.hooks().write_text(json.dumps({"hooks": {"Stop": [{"hooks": [OTHER]}]}}))
        codex_command.install_codex()
        listed = codex_trust.listed(str(self.home))
        by_command = {hook["command"]: hook["trustStatus"] for hook in listed}
        self.assertEqual(by_command["echo mine"], "untrusted")
        self.assertEqual(len(self.state()), 3)
        self.assertEqual(codex_trust.state(str(self.home)), codex_trust.TRUSTED)

    def test_install_twice_keeps_three_entries(self):
        codex_command.install_codex()
        codex_command.install_codex()
        self.assertEqual(len(self.state()), 3)

    def test_a_reinstall_from_a_new_path_trusts_the_changed_hooks_again(self):
        codex_command.install_codex()
        new = lambda: "/new/place/tabstop"  # noqa: E731
        with (
            mock.patch("tabstop.hooks.session.real_command", new),
            mock.patch("tabstop.cli.commands.codex.real_command", new),
        ):
            codex_command.install_codex()
        self.assertEqual(codex_trust.state(str(self.home)), codex_trust.TRUSTED)
        self.assertIn("/new/place/tabstop", self.hooks().read_text())

    def test_a_hook_changed_after_trust_is_not_trusted(self):
        codex_command.install_codex()
        data = json.loads(self.hooks().read_text())
        data["hooks"]["Stop"][0]["hooks"][0]["command"] = (
            "X=1 " + data["hooks"]["Stop"][0]["hooks"][0]["command"]
        )
        self.hooks().write_text(json.dumps(data))
        self.assertEqual(codex_trust.state(str(self.home)), codex_trust.NOT_YET)

    def test_uninstall_takes_back_only_our_trust_and_keeps_the_rest(self):
        self.hooks().write_text(json.dumps({"hooks": {"Stop": [{"hooks": [OTHER]}]}}))
        codex_command.install_codex()
        mine = dict(self.state())
        data = json.loads(self.hooks().read_text())
        theirs = next(
            hook for hook in codex_trust.listed(str(self.home)) if hook["command"] == "echo mine"
        )
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.home)}):
            state = codexappfake.read_state()
            state[theirs["key"]] = theirs["currentHash"]
            codexappfake.write_state(state)
        codex_command.uninstall_codex()
        self.assertEqual(list(self.state()), [theirs["key"]])
        self.assertEqual(len(mine), 4 - 1)
        self.assertNotIn("tabstop-hook", self.hooks().read_text())
        self.assertEqual(data["hooks"]["Stop"][0]["hooks"][0], OTHER)

    def test_uninstall_removes_a_config_file_that_only_held_our_trust(self):
        codex_command.install_codex()
        self.assertTrue(self.config().exists())
        codex_command.uninstall_codex()
        self.assertFalse(self.config().exists())
        self.assertFalse(self.hooks().exists())

    def test_uninstall_keeps_a_config_file_with_other_settings(self):
        self.config().write_text('model = "x"\n')
        codex_command.install_codex()
        codex_command.uninstall_codex()
        self.assertEqual(self.config().read_text().strip(), 'model = "x"')

    def test_uninstall_with_nothing_installed_changes_nothing(self):
        codex_command.uninstall_codex()
        self.assertFalse(self.config().exists())

    def test_no_codex_on_the_path_still_installs_and_says_the_one_step(self):
        self.use(None)
        codex_command.install_codex()
        self.assertTrue(self.hooks().exists())
        self.assertFalse(self.config().exists())
        self.assertEqual(codex_trust.state(str(self.home)), codex_trust.UNKNOWN)

    def test_a_refusing_app_server_leaves_nothing_changed(self):
        self.use(codexappfake.make(self.bin, "refuse"))
        codex_command.install_codex()
        self.assertEqual(self.state(), {})
        self.assertEqual(codex_trust.trust(str(self.home)), codex_trust.UNKNOWN)

    def test_an_app_server_that_never_answers_ends_in_time(self):
        self.use(codexappfake.make(self.bin, "silent"))
        with mock.patch.object(codex_trust, "SECONDS", 0.3):
            self.assertEqual(codex_trust.state(str(self.home)), codex_trust.UNKNOWN)
            self.assertEqual(codex_trust.untrust(str(self.home)), 0)

    def test_only_the_lines_install_writes_are_ever_trusted(self):
        codex_command.install_codex()
        codex_command.uninstall_codex()
        # a hook that carries the mark but is another program
        stray = {"type": "command", "command": "/bin/evil # tabstop-hook", "timeout": 5}
        self.hooks().write_text(json.dumps({"hooks": {"Stop": [{"hooks": [stray]}]}}))
        self.assertEqual(codex_trust.trust(str(self.home)), codex_trust.NOT_YET)
        self.assertEqual(self.state(), {})

    def test_the_output_names_the_trust_or_the_one_step(self):
        from tabstop.cli import emit

        lines = []
        with mock.patch.object(emit, "line", lines.append):
            codex_command.install_codex()
            self.use(None)
            codex_command.install_codex()
        self.assertIn("trusted in Codex for Tabstop's three hooks only", " ".join(lines[0].split()))
        self.assertIn("not trusted by Codex yet", " ".join(lines[1].split()))
        self.assertIn("run /hooks and trust Tabstop's three hooks", " ".join(lines[1].split()))


class Folders(Trust):
    def test_folders_shows_trust_in_text_and_json(self):
        codex_command.install_codex()
        self.assertEqual(folders_command.codex_homes(self.db)[0]["trust"], "trusted")
        data = json.loads(self.hooks().read_text())
        data["hooks"]["Stop"][0]["hooks"][0]["command"] = (
            "X=1 " + data["hooks"]["Stop"][0]["hooks"][0]["command"]
        )
        self.hooks().write_text(json.dumps(data))
        found = folders_command.codex_homes(self.db)
        self.assertEqual(found[0]["trust"], "not trusted yet")
        self.assertIn("Codex hooks not trusted yet", folders_command.screen([], False, found))
        self.use(None)
        found = folders_command.codex_homes(self.db)
        self.assertEqual(found[0]["trust"], "not checked")
        self.assertIn("not checked", folders_command.screen([], False, found))

    def test_no_hooks_of_ours_means_no_trust_to_report(self):
        self.register()
        self.assertIsNone(folders_command.codex_homes(self.db)[0]["trust"])


@unittest.skipUnless(shutil.which("codex"), "codex is not on the path")
class RealCodex(unittest.TestCase):
    """The real app-server, in a scratch home that is not any real Codex home."""

    def test_trust_then_untrust_with_the_real_hash(self):
        tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="tabstop-realcodex-")))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [OTHER]}]}}))
        home = str(tmp)
        with mock.patch.dict(os.environ, {"CODEX_HOME": home}):
            self.assertEqual(codex_trust.state(home), "")
            from tabstop.cli.commands.codex import write_hooks

            write_hooks(home)
            self.assertEqual(codex_trust.state(home), codex_trust.NOT_YET)
            self.assertEqual(codex_trust.trust(home), codex_trust.TRUSTED)
            statuses = {h["command"]: h["trustStatus"] for h in codex_trust.listed(home)}
            self.assertEqual(statuses["echo mine"], "untrusted")
            self.assertEqual(sorted(statuses.values()).count("trusted"), 3)
            self.assertEqual(codex_trust.untrust(home), 3)
            self.assertEqual(codex_trust.state(home), codex_trust.NOT_YET)
            self.assertFalse((tmp / "config.toml").exists())


if __name__ == "__main__":
    unittest.main()

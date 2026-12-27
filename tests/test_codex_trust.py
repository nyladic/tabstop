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
from tabstop.cli import codex_trust, emit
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
        # a person at a terminal who answers yes, unless a test says otherwise
        self.asked: list[str] = []
        self.said: list[str] = []
        self.reply = "y"
        self.tty = True
        for target, name, new in (
            (codex_command, "terminal", lambda: self.tty),
            (emit, "ask", self.answer),
            (emit, "line", lambda text="", **_: self.said.append(text)),
        ):
            patch = mock.patch.object(target, name, new)
            patch.start()
            self.addCleanup(patch.stop)

    def answer(self, prompt="", **_):
        self.asked.append(prompt)
        if isinstance(self.reply, BaseException):
            raise self.reply
        return self.reply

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
            self.assertIsNone(codex_trust.untrust(str(self.home)))

    def test_only_the_lines_install_writes_are_ever_trusted(self):
        codex_command.install_codex()
        codex_command.uninstall_codex()
        # a hook that carries the mark but is another program
        stray = {"type": "command", "command": "/bin/evil # tabstop-hook", "timeout": 5}
        self.hooks().write_text(json.dumps({"hooks": {"Stop": [{"hooks": [stray]}]}}))
        self.assertEqual(codex_trust.trust(str(self.home)), codex_trust.NOT_YET)
        self.assertEqual(self.state(), {})

    def test_the_output_names_the_trust_or_the_one_step(self):
        codex_command.install_codex()
        self.use(None)
        codex_command.install_codex()
        screens = [line for line in self.said if "reading is on" in line]
        self.assertIn(
            "trusted in Codex for Tabstop's three hooks only", " ".join(screens[0].split())
        )
        self.assertIn("not trusted by Codex yet", " ".join(screens[1].split()))
        self.assertIn("run /hooks and trust Tabstop's three hooks", " ".join(screens[1].split()))


class Asks(Trust):
    """Install shows the three hooks and asks first, as Codex's own /hooks does. With no terminal
    it records nothing and prints the one step, so an agent can never trust hooks silently."""

    def shown(self) -> str:
        return "\n".join(self.said)

    def test_install_shows_the_three_hooks_with_their_command_lines_before_asking(self):
        seen = []
        self.answer_was = self.answer

        def look(prompt="", **kw):
            seen.append(("\n".join(self.said), self.state()))
            return self.answer_was(prompt, **kw)

        with mock.patch.object(emit, "ask", look):
            codex_command.install_codex()
        before, stored = seen[0]
        self.assertEqual(stored, {})  # nothing is trusted when the question is put
        for word in ("hook", "prompt", "stop"):
            self.assertRegex(before, rf"tabstop.* {word} # tabstop-hook")
        for event in ("session_start", "user_prompt_submit", "stop"):
            self.assertIn(event, before)
        self.assertEqual(len(self.asked), 1)
        self.assertRegex(self.asked[0], r"\[y/N\] $")
        self.assertEqual(codex_trust.state(str(self.home)), codex_trust.TRUSTED)

    def test_the_list_holds_only_tabstops_hooks(self):
        self.hooks().write_text(json.dumps({"hooks": {"Stop": [{"hooks": [OTHER]}]}}))
        codex_command.install_codex()
        self.assertNotIn("echo mine", " ".join(self.asked) + self.shown().split("reading is on")[0])

    def test_yes_in_words_trusts_too(self):
        self.reply = " Yes "
        codex_command.install_codex()
        self.assertEqual(len(self.state()), 3)

    def test_anything_but_yes_trusts_nothing_and_says_the_one_step(self):
        for reply in ("n", "", "no", "yep", "y please", "ok"):
            with self.subTest(reply=reply):
                self.reply = reply
                self.said.clear()
                codex_command.install_codex()
                self.assertEqual(self.state(), {})
                self.assertTrue(self.hooks().exists())  # the hooks are in, only trust is held back
                flat = " ".join(self.shown().split())
                self.assertIn("not trusted by Codex yet", flat)
                self.assertIn(codex_trust.ONE_LINE, flat)

    def test_no_answer_at_all_trusts_nothing(self):
        self.reply = EOFError()
        codex_command.install_codex()
        self.assertEqual(self.state(), {})
        self.assertIn(codex_trust.ONE_LINE, " ".join(self.shown().split()))

    def test_an_interrupted_question_trusts_nothing_and_leaves_the_hooks_file_whole(self):
        self.reply = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            codex_command.install_codex()
        self.assertEqual(self.state(), {})
        json.loads(self.hooks().read_text())

    def test_with_no_terminal_nothing_is_asked_or_trusted(self):
        self.tty = False
        codex_command.install_codex()
        self.assertEqual(self.asked, [])
        self.assertEqual(self.state(), {})
        self.assertTrue(self.hooks().exists())
        flat = " ".join(self.shown().split())
        self.assertIn("not trusted by Codex yet", flat)
        self.assertIn(codex_trust.ONE_LINE, flat)

    def test_with_no_terminal_a_yes_waiting_in_the_input_is_not_read(self):
        self.tty = False
        self.reply = "y"
        codex_command.install_codex()
        self.assertEqual(self.state(), {})

    def test_hooks_already_trusted_are_not_asked_about_again(self):
        codex_command.install_codex()
        self.asked.clear()
        codex_command.install_codex()
        self.assertEqual(self.asked, [])
        self.assertEqual(len(self.state()), 3)

    def test_hooks_that_changed_are_asked_about_again(self):
        codex_command.install_codex()
        self.asked.clear()
        new = lambda: "/new/place/tabstop"  # noqa: E731
        with (
            mock.patch("tabstop.hooks.session.real_command", new),
            mock.patch("tabstop.cli.commands.codex.real_command", new),
        ):
            codex_command.install_codex()
        self.assertEqual(len(self.asked), 1)
        self.assertIn("/new/place/tabstop", self.shown())

    def test_a_no_after_a_yes_keeps_the_old_trust_of_unchanged_hooks_only(self):
        codex_command.install_codex()
        self.reply = "n"
        new = lambda: "/new/place/tabstop"  # noqa: E731
        with (
            mock.patch("tabstop.hooks.session.real_command", new),
            mock.patch("tabstop.cli.commands.codex.real_command", new),
        ):
            codex_command.install_codex()
        self.assertEqual(codex_trust.state(str(self.home)), codex_trust.NOT_YET)

    def test_no_codex_on_the_path_asks_nothing_and_says_the_one_step(self):
        self.use(None)
        codex_command.install_codex()
        self.assertEqual(self.asked, [])
        self.assertIn(codex_trust.ONE_LINE, " ".join(self.shown().split()))

    def test_uninstall_takes_the_trust_back_without_asking(self):
        codex_command.install_codex()
        self.asked.clear()
        self.reply = AssertionError("uninstall must not ask")
        codex_command.uninstall_codex()
        self.assertEqual(self.asked, [])
        self.assertEqual(self.state(), {})

    def test_uninstall_without_a_terminal_still_takes_the_trust_back(self):
        codex_command.install_codex()
        self.tty = False
        codex_command.uninstall_codex()
        self.assertEqual(self.state(), {})
        self.assertFalse(self.hooks().exists())

    def test_the_question_is_plain_prose(self):
        codex_command.install_codex()
        for line in (*self.asked, *self.said):
            self.assertNotIn(";", line)
            self.assertNotRegex(line, r"\w:(\s|$)")


class Folders(Trust):
    def test_folders_starts_no_codex_and_does_not_claim_a_trust_it_did_not_check(self):
        codex_command.install_codex()
        asked = []
        with mock.patch.object(codex_trust, "talk", side_effect=lambda *a, **_: asked.append(a)):
            found = folders_command.codex_homes(self.db)
        self.assertEqual(asked, [])  # no app-server was started
        self.assertEqual(found[0]["trust"], codex_trust.UNKNOWN)
        shown = " ".join(folders_command.screen([], False, found).split())
        self.assertIn("not checked here", shown)

    def test_folders_names_the_codex_plugin_state_like_status(self):
        from tabstop.cli import plugins

        self.register()
        on = {"installed": [{"name": "tabstop", "marketplaceName": "tabstop", "enabled": True}]}
        for label, asked, want in (
            ("on", plugins.Asked(on), "the Tabstop plugin runs the hooks"),
            ("unknown", plugins.Asked(None, "codex failed"), "could not check, codex failed"),
            ("off", plugins.Asked({"installed": []}), "none of ours"),
        ):
            plugins.forget()
            with self.subTest(state=label), mock.patch.object(plugins, "ask", return_value=asked):
                found = folders_command.codex_homes(self.db)
                self.assertEqual(found[0]["plugin"], label)
                shown = " ".join(folders_command.screen([], False, found).split())
                self.assertIn(want, shown)
                if label != "off":
                    self.assertNotIn("none of ours", shown)

    def test_no_hooks_of_ours_means_no_trust_to_report(self):
        self.register()
        self.assertIsNone(folders_command.codex_homes(self.db)[0]["trust"])

    def test_the_selected_home_that_is_not_on_is_listed_and_says_reading_is_off(self):
        from tabstop.ingest import codex

        codex_command.install_codex()
        codex.unregister_home(self.db, codex.default_home())
        found = folders_command.codex_homes(self.db)
        self.assertEqual([one["read"] for one in found], [False])
        self.assertIsNotNone(found[0]["hooks"])
        shown = " ".join(folders_command.screen([], False, found).split())
        self.assertIn("off here", shown)
        self.register()
        self.assertEqual([one["read"] for one in folders_command.codex_homes(self.db)], [True])

    def test_uninstall_says_when_trust_could_not_be_taken_back(self):
        codex_command.install_codex()
        (self.home / "config.toml").write_text('[hooks.state."k"]\ntrusted_hash = "x"\n')
        self.said.clear()
        for left, shown in ((None, True), (0, False)):
            with (
                self.subTest(left=left),
                mock.patch.object(codex_trust, "untrust", return_value=left),
            ):
                codex_command.uninstall_codex()
                said = " ".join(" ".join(self.said).split())
                self.assertEqual("trust may stay in config.toml" in said, shown)
                self.said.clear()

    def test_not_listed_is_said_in_words_not_as_not_checked(self):
        said = folders_command.trust_said(codex_trust.NOT_LISTED)
        self.assertIn("does not list", said)
        self.assertNotIn("not checked", said)


HOST_PATH = os.environ.get("TABSTOP_TEST_HOST_PATH", os.environ.get("PATH", ""))


def host_codex() -> str | None:
    """The codex of the machine, never the stand-in the suite puts first on the path."""
    found = shutil.which("codex", path=HOST_PATH)
    if found and "exit 127" in Path(found).read_text(errors="replace")[:200]:
        return None
    return found


@unittest.skipUnless(host_codex(), "codex is not on the path")
class RealCodex(unittest.TestCase):
    """The real app-server, in a scratch home that is not any real Codex home."""

    def test_trust_then_untrust_with_the_real_hash(self):
        tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="tabstop-realcodex-")))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [OTHER]}]}}))
        home = str(tmp)
        with mock.patch.dict(os.environ, {"CODEX_HOME": home, "PATH": HOST_PATH}):
            self.assertEqual(codex_trust.state(home), codex_trust.NOT_LISTED)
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

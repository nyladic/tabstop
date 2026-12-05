"""`tabstop install <folder> --status-style` turns on a short status reply style for that folder
only, refuses to replace a style the user chose, and uninstall removes it only while it is still
Tabstop's own. Spec: status-style-spec.md."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
sys.path.insert(0, str(HERE))

from linkkit import make_link
from test_cli import CliTest

NAME = "tabstop-status"


def shipped() -> str:
    from tabstop.cli import style

    return style.STYLE_TEXT


class StatusStyle(CliTest):
    def setUp(self):
        super().setUp()
        self.proj = self.dir / "proj"
        self.proj.mkdir()
        self.settings_file = self.proj / ".claude" / "settings.local.json"
        self.style_file = self.proj / ".claude" / "output-styles" / f"{NAME}.md"

    def settings(self):
        return json.loads(self.settings_file.read_text())

    def install(self, *flags):
        return self.run_tabstop("install", str(self.proj), *flags, tty=True)

    def uninstall(self):
        return self.run_tabstop("uninstall", str(self.proj), tty=True)

    def test_install_with_the_flag_writes_the_style_and_turns_it_on(self):
        result = self.install("--status-style")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.style_file.read_text(), shipped())
        settings = self.settings()
        self.assertEqual(settings["outputStyle"], NAME)
        self.assertIn("SessionStart", settings["hooks"])
        screen = " ".join(result.stdout.split())
        self.assertIn("style replies here use short status lines", screen)
        self.assertIn("/output-style default", screen)

    def test_a_folder_install_takes_the_style_and_codex_together(self):
        """The help and reference present both flags as additions to a folder install."""
        result = self.install("--codex", "--status-style")
        self.assertNotIn("goes with a folder", result.stderr)
        self.assertNotEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.settings()["outputStyle"], NAME)

    def test_the_style_without_a_folder_is_still_refused(self):
        result = self.run_tabstop("install", "--codex", "--status-style", tty=True)
        self.assertEqual(result.returncode, 2, result.stderr)

    def test_installing_the_style_twice_changes_nothing(self):
        self.install("--status-style")
        result = self.install("--status-style")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.style_file.read_text(), shipped())
        self.assertEqual(self.settings()["outputStyle"], NAME)
        self.assertEqual(len(self.settings()["hooks"]["SessionStart"]), 1)

    def test_another_style_already_set_is_refused_and_nothing_changes(self):
        self.settings_file.parent.mkdir()
        before = json.dumps({"outputStyle": "Explanatory", "model": "x"})
        self.settings_file.write_text(before)
        result = self.install("--status-style")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, "")
        error = " ".join(result.stderr.split())
        self.assertIn("already uses the output style Explanatory, so nothing changed", error)
        self.assertEqual(self.settings_file.read_text(), before)
        self.assertEqual(
            [p.name for p in self.settings_file.parent.iterdir()], ["settings.local.json"]
        )
        self.assertFalse((self.dir / "backups").exists())

    def test_a_style_file_of_your_own_is_refused(self):
        self.style_file.parent.mkdir(parents=True)
        self.style_file.write_text("---\nname: tabstop-status\n---\nMine.\n")
        result = self.install("--status-style")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("so it was left alone", " ".join(result.stderr.split()))
        self.assertEqual(self.style_file.read_text(), "---\nname: tabstop-status\n---\nMine.\n")
        self.assertFalse(self.settings_file.exists())

    def test_a_style_folder_that_links_outside_is_refused(self):
        away = self.dir / "away"
        away.mkdir()
        self.style_file.parent.parent.mkdir()
        make_link(self.style_file.parent, away)
        result = self.install("--status-style")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("is a link that leads outside", " ".join(result.stderr.split()))
        self.assertEqual(list(away.iterdir()), [])
        self.assertFalse(self.settings_file.exists())

    def test_uninstall_removes_an_unchanged_style_and_its_setting(self):
        self.install("--status-style")
        result = self.uninstall()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.style_file.exists())
        settings = self.settings()
        self.assertNotIn("outputStyle", settings)
        self.assertNotIn("hooks", settings)
        self.assertIn("The status reply style is off", " ".join(result.stdout.split()))
        # Found in the 0.3.0 hand test. The note came after the closing next step.
        last = result.stdout.strip().split("\n\n")[-1]
        self.assertNotIn("style is off", last, result.stdout)

    def test_a_committed_style_file_survives_install_without_the_flag(self):
        self.style_file.parent.mkdir(parents=True)
        self.style_file.write_text(shipped())
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertEqual(self.style_file.read_text(), shipped())

    def test_a_committed_style_file_survives_the_flag_and_uninstall(self):
        self.style_file.parent.mkdir(parents=True)
        self.style_file.write_text(shipped())
        self.assertEqual(self.install("--status-style").returncode, 0)
        self.assertEqual(self.settings()["outputStyle"], NAME)
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertEqual(self.style_file.read_text(), shipped())
        self.assertNotIn("outputStyle", self.settings())

    def test_an_installed_style_file_is_removed_even_after_a_second_install(self):
        self.install("--status-style")
        self.install("--status-style")
        self.uninstall()
        self.assertFalse(self.style_file.exists())

    def test_uninstall_gives_back_an_explicit_default_style(self):
        self.settings_file.parent.mkdir()
        self.settings_file.write_text(json.dumps({"outputStyle": "default"}))
        self.install("--status-style")
        self.assertEqual(self.settings()["outputStyle"], NAME)
        self.install("--status-style")  # a second install keeps the first record
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertEqual(self.settings()["outputStyle"], "default")
        self.assertFalse(self.style_file.exists())

    def preset(self, value):
        self.settings_file.parent.mkdir(exist_ok=True)
        self.settings_file.write_text(json.dumps({"outputStyle": value}))

    def test_plain_install_then_uninstall_leaves_a_chosen_style_alone(self):
        self.preset(NAME)
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertEqual(self.settings()["outputStyle"], NAME)

    def test_status_style_over_an_already_chosen_style_keeps_it_on_uninstall(self):
        self.preset(NAME)
        self.assertEqual(self.install("--status-style").returncode, 0)
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertEqual(self.settings()["outputStyle"], NAME)

    def test_status_style_over_each_prior_setting_gives_it_back(self):
        for before, after in ((None, None), ("default", "default")):
            with self.subTest(before=before):
                self.settings_file.unlink(missing_ok=True)
                if before:
                    self.preset(before)
                self.assertEqual(self.install("--status-style").returncode, 0)
                self.assertEqual(self.uninstall().returncode, 0)
                self.assertEqual(self.settings().get("outputStyle"), after)

    def test_status_style_over_another_style_is_refused_and_uninstall_keeps_it(self):
        self.preset("Explanatory")
        self.assertNotEqual(self.install("--status-style").returncode, 0)
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertEqual(self.settings()["outputStyle"], "Explanatory")

    def test_uninstall_leaves_no_style_setting_when_there_was_none(self):
        self.install("--status-style")
        self.uninstall()
        self.assertNotIn("outputStyle", self.settings())

    def test_uninstall_keeps_a_changed_style_and_says_so(self):
        self.install("--status-style")
        edited = shipped() + "\nAlso keep it shorter.\n"
        self.style_file.write_text(edited)
        result = self.uninstall()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.style_file.read_text(), edited)
        self.assertEqual(self.settings()["outputStyle"], NAME)
        self.assertNotIn("hooks", self.settings())
        self.assertIn("has your own edits, so it was kept", " ".join(result.stdout.split()))

    def test_uninstall_keeps_a_style_the_user_switched_to(self):
        self.install("--status-style")
        settings = self.settings()
        settings["outputStyle"] = "Concise"
        self.settings_file.write_text(json.dumps(settings))
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertEqual(self.settings()["outputStyle"], "Concise")
        self.assertFalse(self.style_file.exists())

    def test_a_default_install_writes_no_style(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.style_file.parent.exists())
        self.assertNotIn("outputStyle", self.settings())
        self.assertNotIn("status lines", result.stdout)

    def test_the_flag_needs_a_folder(self):
        result = self.run_tabstop("install", "--codex", "--status-style", tty=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--status-style", result.stderr)

    def test_the_style_keeps_tabstops_note_lines(self):
        text = shipped()
        self.assertTrue(text.startswith(f"---\nname: {NAME}\n"))
        self.assertIn("keep-coding-instructions: true", text)
        self.assertIn("tabstop decided:", text)
        self.assertIn("Tabstop's own format", text)


class StyleFileRoundTrip(CliTest):
    """Lesson 12. The style file after install --status-style then uninstall, in every shape."""

    def setUp(self):
        super().setUp()
        self.proj = self.dir / "proj"
        self.proj.mkdir()
        self.settings_file = self.proj / ".claude" / "settings.local.json"
        self.style_file = self.proj / ".claude" / "output-styles" / f"{NAME}.md"

    settings = StatusStyle.settings
    install = StatusStyle.install
    uninstall = StatusStyle.uninstall
    preset = StatusStyle.preset

    def commit(self):
        git = ["git", "-C", str(self.proj), "-c", "user.name=t", "-c", "user.email=t@t"]
        for step in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "style"]):
            subprocess.run([*git, *step], check=True, capture_output=True)

    def test_absent_before_and_without_the_flag_nothing_appears(self):
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertFalse(self.style_file.exists())
        self.assertNotIn("outputStyle", self.settings())

    def test_untracked_in_a_repository_and_unchanged_is_removed(self):
        subprocess.run(["git", "-C", str(self.proj), "init", "-q", "-b", "main"], check=True)
        self.install("--status-style")
        result = self.uninstall()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.style_file.exists())
        self.assertNotIn("outputStyle", self.settings())

    def test_committed_and_unchanged_is_kept_and_the_setting_goes_back(self):
        self.install("--status-style")
        self.commit()
        result = self.uninstall()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.style_file.read_text(), shipped())
        self.assertNotIn("outputStyle", self.settings())
        self.assertIn("tracked by git, so it was kept", " ".join(result.stdout.split()))

    def test_committed_over_an_explicit_default_gives_the_default_back(self):
        self.settings_file.parent.mkdir()
        self.settings_file.write_text(json.dumps({"outputStyle": "default"}))
        self.install("--status-style")
        self.commit()
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertEqual(self.style_file.read_text(), shipped())
        self.assertEqual(self.settings()["outputStyle"], "default")

    def test_committed_and_already_chosen_stays_chosen(self):
        self.preset(NAME)
        self.install("--status-style")
        self.commit()
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertEqual(self.style_file.read_text(), shipped())
        self.assertEqual(self.settings()["outputStyle"], NAME)

    def test_committed_is_kept_when_git_cannot_be_run(self):
        self.install("--status-style")
        self.commit()
        self.env = {**self.env, "PATH": str(self.dir / "nowhere")}
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertEqual(self.style_file.read_text(), shipped())

    def test_committed_is_kept_when_a_git_variable_points_elsewhere(self):
        self.install("--status-style")
        self.commit()
        self.env = {**self.env, "GIT_DIR": str(self.dir / "nowhere"), "GIT_INDEX_FILE": "nope"}
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertEqual(self.style_file.read_text(), shipped())

    def test_a_missing_git_says_it_could_not_check_not_that_the_file_is_tracked(self):
        self.install("--status-style")
        self.env = {**self.env, "PATH": str(self.dir / "nowhere")}
        result = self.uninstall()
        out = " ".join(result.stdout.split())
        self.assertIn("could not say whether", out)
        self.assertNotIn("is tracked by git", out)
        self.assertEqual(self.style_file.read_text(), shipped())

    def test_a_committed_link_to_an_untracked_style_is_not_deleted(self):
        self.install("--status-style")
        real = self.proj / "real-style.md"
        real.write_text(shipped())
        self.style_file.unlink()
        make_link(self.style_file, real)
        subprocess.run(["git", "-C", str(self.proj), "init", "-q", "-b", "main"], check=True)
        subprocess.run(["git", "-C", str(self.proj), "add", str(self.style_file)], check=True)
        self.uninstall()
        self.assertTrue(real.exists())

    def test_edited_and_committed_is_kept_with_its_setting(self):
        self.install("--status-style")
        edited = shipped() + "\nAlso keep it shorter.\n"
        self.style_file.write_text(edited)
        self.commit()
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertEqual(self.style_file.read_text(), edited)
        self.assertEqual(self.settings()["outputStyle"], NAME)

    def test_an_explicit_null_style_comes_back_as_null_not_as_absent(self):
        self.settings_file.parent.mkdir()
        self.settings_file.write_text(json.dumps({"outputStyle": None}))
        self.assertEqual(self.install("--status-style").returncode, 0)
        self.assertEqual(self.settings()["outputStyle"], NAME)
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertIn("outputStyle", self.settings())
        self.assertIsNone(self.settings()["outputStyle"])
        self.assertFalse(self.style_file.exists())

    def test_a_null_style_that_install_never_touched_stays_null(self):
        self.settings_file.parent.mkdir()
        self.settings_file.write_text(json.dumps({"outputStyle": None}))
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertEqual(self.settings()["outputStyle"], None)
        self.assertIn("outputStyle", self.settings())

    def test_an_identical_style_file_from_before_install_is_kept(self):
        self.style_file.parent.mkdir(parents=True)
        self.style_file.write_text(shipped())
        self.assertEqual(self.install("--status-style").returncode, 0)
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertEqual(self.style_file.read_text(), shipped())
        self.assertNotIn("outputStyle", self.settings())

    def test_a_committed_link_names_the_link_not_its_untracked_target(self):
        self.install("--status-style")
        real = self.proj / "real-style.md"
        real.write_text(shipped())
        self.style_file.unlink()
        make_link(self.style_file, real)
        subprocess.run(["git", "-C", str(self.proj), "init", "-q", "-b", "main"], check=True)
        subprocess.run(["git", "-C", str(self.proj), "add", str(self.style_file)], check=True)
        out = " ".join(self.uninstall().stdout.split())
        self.assertIn(f"{NAME}.md is tracked by git, so it was kept", out)
        self.assertNotIn("real-style.md is tracked", out)
        self.assertTrue(real.exists())

    def test_a_style_file_another_uninstall_removed_first_is_not_an_error(self):
        from unittest import mock

        from tabstop.cli.commands import install as command

        self.style_file.parent.mkdir(parents=True)
        self.style_file.write_text(shipped())

        def removed_meanwhile(_path, target):
            target.unlink()  # another uninstall got here between the look and the removal
            return False

        with (
            mock.patch.object(command.connection, "connect"),
            mock.patch.object(command.store_scope, "style_record", return_value=(1, 0)),
            mock.patch.object(command, "tracked_state", removed_meanwhile),
        ):
            said = command.drop_style(str(self.proj), {}, "tabstop uninstall")
        self.assertEqual(said, ["The status reply style is off."])

    def test_a_committed_plain_file_still_names_the_file(self):
        self.install("--status-style")
        self.commit()
        out = " ".join(self.uninstall().stdout.split())
        self.assertIn(f"{NAME}.md is tracked by git, so it was kept", out)


if __name__ == "__main__":
    unittest.main()

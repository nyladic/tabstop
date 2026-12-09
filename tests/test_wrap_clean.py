"""Text is cleaned before any wrapping, so a narrow terminal never splits a spaced account name
before the home path masker sees it."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import io
import os
import pty
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from tabstop.cli import output
from tabstop.core import textclean
from tabstop.render import grid
from tabstop.render import text as render_text
from test_output import ROOT, Screen, drain_terminal

FIRST, LAST = "Zorba" + "xia", "Quill" + "feather"
NAME = f"{FIRST} {LAST}"
SLASH, BACK = chr(47), chr(92)
LINUX = SLASH + "home" + SLASH + NAME + SLASH + "work"
WINDOWS = "C" + chr(58) + BACK + "Users" + BACK + NAME + BACK + "work"
MAC = SLASH + "Users" + SLASH + NAME + SLASH + "work"
HOMES = (LINUX, WINDOWS, MAC)
SECRET = "sk-" + "proj-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"


def leaks(shown: str) -> list[str]:
    flat = " ".join(shown.replace(chr(0xAD), "").split())
    return [part for part in (FIRST, LAST, NAME) if part in flat or part in shown]


class ErrorKeepsCommandsWhole(unittest.TestCase):
    """An error's hint offers a command to copy, so a wrapped error never breaks inside it."""

    COMMANDS = (
        "tabstop status /srv/work/apps/billing-service/app",
        "tabstop todo --project /srv/work/apps/billing-service/app",
        "tabstop forget d12345678 --project billing-service",
    )
    LEADS = ("Run it again with one of those names, such as", "Then run", "Try it again with")

    def test_a_command_in_an_error_stays_on_one_line_at_every_width(self):
        for command in self.COMMANDS:
            for lead in self.LEADS:
                text = f"2 folders are named app. {lead} {command}."
                for width in range(40, 97):
                    lines = output.error_text(text, width).split("\n")
                    self.assertTrue(
                        any(command in line for line in lines), (width, lead, command, lines)
                    )


class WrapAfterClean(unittest.TestCase):
    def test_every_wrapper_cleans_before_it_cuts_at_every_narrow_width(self):
        for width in range(30, 41):
            for home in HOMES:
                sentence = f"Tabstop cannot read {home} as a date for --since. Use YYYY-MM-DD."
                for label, shown in (
                    ("wrap_cells", "\n".join(render_text.wrap_cells(sentence, width))),
                    ("wrapped", "\n".join(grid.wrapped(sentence, width))),
                    ("fitted", render_text.fitted("  " + sentence, width)),
                    ("error_text", output.error_text(sentence, width)),
                ):
                    self.assertEqual(leaks(shown), [], (label, width, home, shown))

    def test_a_secret_beside_a_home_is_cleaned_before_it_is_cut(self):
        for width in range(30, 41):
            sentence = f"Token {SECRET} was in {LINUX} today."
            shown = "\n".join(render_text.wrap_cells(sentence, width))
            self.assertEqual(leaks(shown), [], (width, shown))
            self.assertNotIn(SECRET[3:12], shown.replace("\n", ""))

    def test_particles_and_a_name_ending_the_text_are_cleaned(self):
        users, home = SLASH + "Users" + SLASH, SLASH + "home" + SLASH
        for path in (
            users + "Zorbaxia van Quillfeather" + SLASH + "project",
            home + NAME,
            home + NAME + ".",
            "(" + users + NAME + ")",
        ):
            for width in (30, 36, 40):
                shown = "\n".join(render_text.wrap_cells("Open " + path, width))
                self.assertEqual(leaks(shown), [], (width, path, shown))

    def test_a_current_home_that_is_a_prefix_of_a_spaced_name(self):
        with mock.patch.dict(os.environ, {"HOME": SLASH + "home" + SLASH + FIRST}):
            textclean._forms.cache_clear()
            shown = textclean.home("Open " + SLASH + "home" + SLASH + NAME + SLASH + "work")
            textclean._forms.cache_clear()
        self.assertEqual(leaks(shown), [], shown)

    def test_digits_and_accented_lowercase_after_a_home_stay(self):
        home = SLASH + "home" + SLASH + "bob"
        for tail, want in (("24/7.", "~ 24/7."), ("\u00e9chec.", "~ \u00e9chec.")):
            self.assertEqual(textclean.home("See " + home + " " + tail), "See " + want)

    def test_a_home_then_prose_and_a_relative_path_keeps_the_prose(self):
        for text, want in (
            (
                "See " + SLASH + "home" + SLASH + "alice and docs/readme for details.",
                "See ~ and docs/readme for details.",
            ),
            (
                "Open " + SLASH + "Users" + SLASH + "bob and then notes/x too.",
                "Open ~ and then notes/x too.",
            ),
        ):
            self.assertEqual(" ".join(render_text.wrap_cells(text, 80)), want)

    def test_lookalikes_stay_unchanged(self):
        for sentence in (
            "Open /srv/zed and then /tmp/x to see it.",
            "Files in /homework/zed are listed, and /tmp/x too.",
            "Run tabstop status now and read the notes.",
            "The folder Users and the word home are plain words.",
            "See the notes in ~/projects/shop for more.",
        ):
            self.assertEqual(" ".join(render_text.wrap_cells(sentence, 80)), sentence)

    def test_fail_paths_clean_at_narrow_widths(self):
        for width in (30, 35, 40):
            for home in HOMES:
                for call in (
                    lambda home=home: output.fail(f"Tabstop cannot read {home}", "Use a date."),
                    lambda home=home: output.fail_message(f"Tabstop cannot read {home} here."),
                ):
                    err = io.StringIO()
                    with (
                        mock.patch.object(output, "screen_width", return_value=width),
                        mock.patch("sys.stderr", err),
                        self.assertRaises(SystemExit),
                    ):
                        call()
                    self.assertEqual(leaks(err.getvalue()), [], (width, home, err.getvalue()))


class NarrowTerminal(Screen):
    def run_both(self, *arguments, columns):
        """Run with stdout and stderr both on a terminal of the given width."""
        leader, follower = pty.openpty()
        environment = {**self.env, "COLUMNS": str(columns), "TERM": "xterm"}
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "tabstop.py"), *arguments],
            stdin=follower,
            stdout=follower,
            stderr=follower,
            env=environment,
            cwd=self.dir,
        )
        raw = drain_terminal(leader, follower, process)
        os.close(leader)
        process.wait(timeout=60)
        return re.sub(r"\r+\n", "\n", raw.decode(errors="replace"))

    def test_commands_at_narrow_widths_show_no_part_of_the_name(self):
        commands = (
            ("agents", "--since", "{home}"),
            ("search", "{home}"),
            ("status", "{home}"),
            ("show", "{home}"),
            ("uninstall", "{home}"),
        )
        for columns in (30, 34, 40):
            for home in HOMES:
                for command in commands:
                    arguments = tuple(part.format(home=home) for part in command)
                    shown = self.run_both(*arguments, columns=columns)
                    self.assertEqual(leaks(shown), [], (columns, arguments, shown))


if __name__ == "__main__":
    unittest.main()

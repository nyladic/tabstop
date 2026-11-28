"""Nothing is wider than the terminal: every screen wraps its footers, hints and messages, and piped
output is left alone."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import re
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake import FakeSession
from tabstop.render import text as render_text
from test_cli import CliTest
from test_layout import Busy, screen

SGR = re.compile(r"\x1b\[[0-9;]*m")


class Fitted(unittest.TestCase):
    def test_a_line_that_fits_is_untouched(self):
        self.assertEqual(
            render_text.fitted("\x1b[2mshort line\x1b[0m", 40), "\x1b[2mshort line\x1b[0m"
        )

    def test_no_width_leaves_everything_alone(self):
        self.assertEqual(render_text.fitted("word " * 50, None), "word " * 50)

    def test_a_long_line_wraps_under_its_indent_in_the_same_colour(self):
        out = render_text.fitted("  \x1b[2m" + "word " * 12 + "\x1b[0m", 30).split("\n")
        self.assertGreater(len(out), 1)
        for line in out:
            self.assertLessEqual(len(SGR.sub("", line)), 30)
            self.assertTrue(line.startswith("  \x1b[2m"), line)
            self.assertFalse(line != line.rstrip())

    def test_a_word_wider_than_the_terminal_is_split_with_a_mark(self):
        out = render_text.fitted("x" * 45, 20).split("\n")
        self.assertEqual(out, ["x" * 19 + "-", "x" * 19 + "-", "x" * 7])

    def test_a_coloured_wide_word_breaks_after_a_separator_in_its_colour(self):
        out = render_text.fitted("\x1b[2m" + "abcdef_" * 4 + "end\x1b[0m", 20).split("\n")
        self.assertEqual(
            [SGR.sub("", line) for line in out], ["abcdef_abcdef_", "abcdef_abcdef_end"]
        )
        self.assertTrue(all(line.startswith("\x1b[2m") for line in out), out)


class WideWord(unittest.TestCase):
    """A word wider than its column breaks after a separator in it, or else with a hyphen."""

    NAME = "tests.test_proof.DocsEdits.test_an_ending_inside_a_name_is_code,"

    def test_a_name_breaks_after_its_last_separator_that_fits(self):
        self.assertEqual(
            render_text.wrap_cells(f"{self.NAME} no result in output", 62),
            [
                "tests.test_proof.DocsEdits.test_an_ending_inside_a_name_is_",
                "code, no result in output",
            ],
        )

    def test_a_word_with_no_separator_ends_its_cut_with_a_hyphen(self):
        self.assertEqual(
            render_text.wrap_cells("a" * 25, 10), ["a" * 9 + "-", "a" * 9 + "-", "a" * 7]
        )

    def test_a_separator_too_early_is_not_used(self):
        word = "ab." + "c" * 30
        self.assertEqual(render_text.wrap_cells(word, 20)[0], "ab." + "c" * 16 + "-")

    def test_a_room_under_three_columns_wraps_as_three_wide(self):
        """A 1- or 2-column room is 3 wide, so a word is never split without a mark."""
        for room in (1, 2):
            self.assertEqual(render_text.wrap_cells("abc", room), ["abc"])
            self.assertEqual(render_text.wrap_cells("abcd", room), ["ab-", "cd"])
            self.assertEqual(render_text.wrap_cells("a\u6f22b", room), ["a-", "\u6f22b"])

    def test_a_wide_character_before_the_hyphen_never_overflows(self):
        wide = "\u6f22\u5b57" * 3 + "a\u6f22"
        for room in (1, 2, 3):
            plain = [SGR.sub("", x) for x in render_text.fitted(wide, room).split("\n")]
            for lines in (render_text.wrap_cells(wide, room), plain):
                self.assertTrue(all(render_text.cells(x) <= 3 for x in lines), (room, lines))
                self.assertTrue(all(x.endswith("-") for x in lines[:-1]), (room, lines))
                self.assertEqual("".join(x[:-1] for x in lines[:-1]) + lines[-1], wide)



class Adjacent(unittest.TestCase):
    def plain(self, text, width):
        return [SGR.sub("", line) for line in render_text.fitted(text, width).split("\n")]

    def test_punctuation_after_a_styled_word_stays_attached(self):
        text = "prefix \x1b[1mword\x1b[0m. suffix"
        self.assertEqual(self.plain(text, 12), ["prefix word.", "suffix"])
        self.assertIn("\x1b[1mword\x1b[0m.", render_text.fitted(text, 12))

    def test_a_styled_id_and_its_comma_stay_together(self):
        lines = self.plain("see \x1b[1mabc12345\x1b[0m, then more words here", 14)
        self.assertTrue(any("abc12345," in line for line in lines), lines)
        self.assertFalse(any(line.startswith(",") for line in lines), lines)

    def test_two_styles_inside_one_word_do_not_gain_a_space(self):
        out = self.plain("a \x1b[1mfoo\x1b[0m\x1b[2mbar\x1b[0m baz qux quux corge", 10)
        self.assertTrue(any("foobar" in line for line in out), out)


class Narrow(Busy):
    def assert_fits(self, *arguments, columns=40):
        lines = screen(self.run_tty(*arguments, columns=columns))
        self.assertTrue(lines)
        for line in lines:
            self.assertLessEqual(render_text.cells(line), columns, line)


    def test_search_footer_and_nothing_found(self):
        self.session().typed("pineapple launch readme words")
        self.assert_fits("search", "pineapple")
        self.assert_fits("search", "zzzqqq")



class Off(Busy):
    seeded = False



class Errors(CliTest):
    def test_an_error_names_a_message_by_its_short_id(self):
        full = "12345678-aaaa-bbbb-cccc-1234567890ab"
        FakeSession(self.root, "s1", cwd="/work/alpha").typed("a message", uuid=full)
        self.run_tabstop("status", "alpha")
        result = self.run_tabstop("forget", "12345678", "--yes")
        self.assertEqual(result.returncode, 2)
        self.assertIn("12345678 is a message", result.stderr)
        self.assertNotIn(full, result.stderr)


if __name__ == "__main__":
    unittest.main()

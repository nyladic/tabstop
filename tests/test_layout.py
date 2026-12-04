"""Layout of every screen (format D): a header block, then sections of numbered points with the day
and id as a grey tail; one blank line between sections and none inside."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sys
from itertools import pairwise
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tabstop.render import text as render_text
from test_cli import re_strip
from test_output import Screen

DATE = r"(today|yesterday|\d+ \w{3}( \d{4})?)"
LONG = (
    "Write the landing page and README from real output of the final product, then do launch "
    "work full time and then some more words"
)


def first(items, condition):
    for item in items:
        if condition(item):
            return item
    raise AssertionError("no matching line in:\n" + "\n".join(map(str, items)))


def screen(output):
    return [re_strip(line) for line in output.splitlines()]


class Busy(Screen):
    def busy(self, long_text=LONG):
        folder = self.repo(commits=6)
        lines = (
            [f"tabstop decided: {long_text} {n}" for n in range(3)]
            + [f"tabstop decided: {long_text}, because" for _ in range(2)]
            + ["tabstop rule: a short rule", "tabstop state: here"]
        )
        self.session(cwd=str(folder)).ai("\n".join(lines))
        self.add_runs("shop", ["passed", "failed"])
        return folder

    def busy_at(self, cwd):
        lines = [f"tabstop decided: {LONG} {n}" for n in range(3)] + ["tabstop state: here"]
        self.session(cwd=cwd).ai("\n".join(lines))
        self.add_runs("alpha", ["passed"])

    def status(self, columns=190, *arguments):
        return screen(self.run_tty("status", "shop", "--all", *arguments, columns=columns))


class MetaOnTheRight(Busy):
    def test_nothing_is_wider_than_the_terminal_and_a_pipe_wraps_at_80(self):
        self.busy()
        for columns in (190, 120, 100, 60):
            for line in self.status(columns):
                self.assertLessEqual(render_text.cells(line), columns, line)
        for line in self.run_tabstop("status", "shop", "--all").stdout.splitlines():
            self.assertLessEqual(render_text.cells(line), 80, line)

    def test_no_trailing_spaces_anywhere(self):
        self.busy()
        for columns in (190, 100, 60, 40):
            for line in self.status(columns):
                self.assertEqual(line, line.rstrip())

    def test_the_day_and_the_id_are_a_tail_after_the_text(self):
        self.busy()
        lines = self.status(120)
        commit = first(lines, lambda line: line.startswith("1. commit number 5"))
        self.assertRegex(commit, r"^1\. commit number 5\.  " + DATE + r" · [0-9a-f]{7}$")
        run = first(lines, lambda line: line.startswith("1. python3 -m unittest"))
        self.assertRegex(run, r"^1\. python3 -m unittest  (passed|failed) · " + DATE + "$")
        self.assertIn("2 runs, 2 with a result.", lines)

    def test_wide_characters_are_measured_by_cells(self):
        self.busy("界" * 30 + " " + "界" * 30)
        for line in self.status(120):
            self.assertLessEqual(render_text.cells(line), 120, line)

    def test_a_long_item_wraps_under_its_text_and_is_never_cut(self):
        self.busy()
        lines = self.status(100)
        at = first(range(len(lines)), lambda i: lines[i].startswith("1. Write the landing"))
        self.assertTrue(lines[at + 1].startswith("   ") and lines[at + 1][3] != " ", lines[at + 1])
        self.assertNotIn("…", " ".join(lines))
        self.assertIn(LONG.rsplit(maxsplit=1)[-1], " ".join(lines))
        self.assertRegex(lines[at + 1], r"\S  " + DATE + "$")

    def test_a_pipe_wraps_the_text_at_80_and_keeps_the_day(self):
        self.busy()
        out = self.run_tabstop("status", "shop", "--all").stdout.splitlines()
        row = first(out, lambda line: line.startswith("1. Write the landing"))
        self.assertEqual(row[:3], "1. ")
        self.assertNotIn("…", "\n".join(out))
        self.assertIn(LONG.rsplit(maxsplit=1)[-1], "\n".join(out))
        self.assertTrue(any(line.endswith("  today") for line in out if line.startswith("   ")))

    def test_a_narrow_terminal_keeps_the_whole_text_and_the_day(self):
        self.busy()
        lines = self.status(50)
        self.assertNotIn("…", " ".join(lines))
        self.assertIn(LONG.rsplit(maxsplit=1)[-1], " ".join(lines))
        self.assertTrue(any(line.endswith("today") for line in lines))
        for line in lines:
            self.assertLessEqual(render_text.cells(line), 50, line)


class Rhythm(Busy):
    def test_one_blank_line_after_the_header_and_one_between_sections(self):
        self.busy()
        lines = self.status(120)
        self.assertEqual(lines[-1], lines[-1].rstrip())
        self.assertNotEqual(lines[-1], "")
        self.assertEqual(lines[:3], ["shop", "stopped   today", "branch    main"])
        self.assertEqual(lines[3], "")
        self.assertNotIn(("", ""), list(pairwise(lines)), "one blank line between sections")
        for heading in ("Decided", "Rules", "Commits", "Test runs"):
            at = lines.index(heading)
            self.assertEqual(lines[at - 1], "", heading)
            self.assertRegex(lines[at + 1], r"^1\. ", heading)  # the points follow at once

    def test_status_shows_every_row_and_never_shrinks_to_the_height(self):
        self.busy()
        out = self.run_tabstop("status", "shop", "--all").stdout
        self.assertEqual(out.count("Write the landing page"), 3 + 2)


class Overview(Busy):
    def test_projects_are_numbered_points_in_one_section(self):
        self.busy_at("/work/alpha")
        self.session("s2", cwd="/work/beta").ai(
            "tabstop state: other here\ntabstop decided: something for later"
        )
        text = "\n".join(screen(self.run_tty(columns=120)))
        parts = text.split("\n\n")
        self.assertTrue(parts[0].startswith("Tabstop\n"), parts[0])
        self.assertEqual(parts[1].splitlines()[0], "Where each project stopped")
        names = [line.split()[1] for line in parts[1].splitlines() if line[:1].isdigit()]
        self.assertEqual(sorted(names), ["alpha", "beta"])
        self.assertNotIn("Next, run", text)
        self.assertNotIn("\n\n\n", text)

    def test_the_overview_has_no_test_command_row(self):
        self.busy_at("/work/alpha")
        lines = screen(self.run_tty(columns=120))
        self.assertFalse(any("unittest" in line for line in lines), lines)


class Lists(Busy):
    def test_search_puts_the_day_and_id_after_the_text(self):
        s = self.session()
        s.typed("pineapple launch readme words")
        lines = screen(self.run_tty("search", "pineapple", columns=150))
        row = first(lines, lambda line: "pineapple" in line and line[:1].isdigit())
        self.assertRegex(row, r"^1\. You · .*pineapple.*  " + DATE + r" · \S+$")

    def test_search_in_a_pipe_has_the_id_after_the_text(self):
        self.session().typed("pineapple launch")
        row = first(
            self.run_tabstop("search", "pineapple").stdout.splitlines(),
            lambda line: "pineapple launch" in line,
        )
        self.assertRegex(row, r"You · pineapple launch  " + DATE + r" · \S+$")


class Report(Busy):
    def report(self, *arguments, columns=150):
        return screen(self.run_tty("report", "today", "--no-model", *arguments, columns=columns))

    def test_there_is_no_horizontal_rule(self):
        self.busy_at("/work/alpha")
        self.assertFalse(any("─" in line for line in self.report()))

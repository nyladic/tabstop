"""Layout of every screen (design v2): labels in a 12-wide column, text next, then the ID column and
the date, which end at column 96 on any terminal; one blank line between blocks and none inside."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import re
import sys
from itertools import pairwise
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tabstop.render import text as render_text
from test_cli import re_strip
from test_output import Screen

DATE = r"(today|yesterday|\d+ \w{3}( \d{4})?)"
ID_AT = 76  # the ID column starts 20 columns before the cap of 96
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
        return screen(self.run_tty("status", "shop", *arguments, columns=columns))


class MetaOnTheRight(Busy):
    def test_nothing_is_wider_than_96_and_ids_and_dates_end_at_the_cap(self):
        self.busy()
        lines = self.status(190)
        dated = [line for line in lines if re.search(DATE + "$", line)]
        self.assertTrue(dated)
        for line in lines:
            self.assertLessEqual(render_text.cells(line), 96, line)
        for line in dated:
            self.assertEqual(render_text.cells(line), 96, line)

    def test_the_id_column_starts_in_one_place_and_dates_line_up(self):
        """The ID and date columns are fixed: IDs from column 76, dates ending at 96, whatever the
        result label or the text before them."""
        self.busy()
        lines = self.status(120)
        id_starts, label = set(), ""
        for line in lines:
            if line[:12].strip():
                label = line[:12].strip()
            found = re.search(r"^(.{12}.*?\S)( {2,})(\S+)( {2,})" + DATE + "$", line)
            if found and label in ("to do", "decided", "rules", "commits", "tests"):
                id_starts.add(found.start(3))
                self.assertEqual(render_text.cells(line), 96, line)
        self.assertEqual(id_starts, {ID_AT}, lines)


    def test_no_trailing_spaces_anywhere(self):
        self.busy()
        for columns in (190, 100, 60, 40):
            for line in self.status(columns):
                self.assertEqual(line, line.rstrip())

    def test_the_text_comes_before_the_id_and_the_commit_has_a_day(self):
        self.busy()
        lines = self.status(120)
        commit = first(lines, lambda line: line.startswith("commits"))
        self.assertRegex(commit, r"^commits {5}- commit number 5 +[0-9a-f]{7} {2,}" + DATE + "$")
        test = first(lines, lambda line: line.startswith("tests"))
        self.assertRegex(test, r"^tests {7}\d+ runs? today, \d+ failed, the last at \d\d:\d\d$")

    def test_wide_characters_are_measured_by_cells(self):
        self.busy("界" * 30 + " " + "界" * 30)
        for line in self.status(120):
            self.assertLessEqual(render_text.cells(line), 96, line)

    def test_a_long_item_wraps_and_is_never_cut(self):
        self.busy()
        lines = self.status(100)
        at = first(range(len(lines)), lambda i: lines[i].startswith("decided"))
        self.assertRegex(lines[at], r"\w {2,}\w{6,} {2,}" + DATE + "$")  # the ID and day stay up
        self.assertNotIn("…", " ".join(lines))
        self.assertIn(LONG.rsplit(maxsplit=1)[-1], " ".join(lines))
        self.assertTrue(lines[at + 1].startswith(" " * 14), lines[at + 1])
    def test_a_pipe_has_the_same_cap_and_wraps_the_text(self):
        self.busy()
        out = self.run_tabstop("status", "shop").stdout.splitlines()
        row = first(out, lambda line: line.startswith("decided"))
        self.assertEqual(render_text.cells(row), 96)
        self.assertNotIn("…", "\n".join(out))
        self.assertIn(LONG.rsplit(maxsplit=1)[-1], "\n".join(out))
    def test_a_narrow_terminal_keeps_the_id_and_drops_the_date(self):
        self.busy()
        lines = self.status(50)
        self.assertTrue(any(line.startswith("decided") for line in lines))
        self.assertTrue(any(re.search(r"\w{6,}$", line) for line in lines))
        self.assertFalse(
            any(re.search(DATE + "$", line) for line in lines if line.startswith("decided"))
        )
        for line in lines:
            self.assertLessEqual(render_text.cells(line), 50, line)





class Rhythm(Busy):
    def test_one_blank_line_after_the_header_and_one_between_label_groups(self):
        self.busy()
        lines = self.status(120)
        self.assertEqual(lines[-1], lines[-1].rstrip())
        self.assertNotEqual(lines[-1], "")
        self.assertEqual(lines[1], "")
        body = lines[2:]
        self.assertNotIn(("", ""), list(pairwise(body)), "one blank line between groups")
        self.assertTrue(all(line[:1] != " " for line in body[:1]) and body[0] != "")

    def test_a_blank_line_after_the_header(self):
        self.busy()
        lines = self.status(120)
        self.assertTrue(lines[0].startswith("Tabstop · status · shop"), lines[0])
        self.assertEqual(lines[2].split()[:2], ["now", "-"])

    def test_status_shows_every_row_and_never_shrinks_to_the_height(self):
        self.busy()
        out = self.run_tabstop("status", "shop").stdout
        self.assertEqual(out.count("Write the landing page"), 3 + 2)


class Overview(Busy):
    def test_projects_are_one_blank_line_apart(self):
        self.busy_at("/work/alpha")
        self.session("s2", cwd="/work/beta").ai(
            "tabstop state: other here\ntabstop decided: something for later"
        )
        text = "\n".join(screen(self.run_tty(columns=120)))
        parts = text.split("\n\n")
        self.assertTrue(parts[0].startswith("Tabstop · overview · "), parts[0])
        names = [part.split()[0] for part in parts[1:-1]]
        self.assertEqual(sorted(names), ["alpha", "beta"])
        self.assertTrue(parts[-1].startswith("Next, run "), parts[-1])
        self.assertNotIn("\n\n\n", text)

    def test_the_overview_has_no_test_command_row(self):
        self.busy_at("/work/alpha")
        lines = screen(self.run_tty(columns=120))
        self.assertFalse(any("unittest" in line for line in lines), lines)


class Lists(Busy):

    def test_search_puts_the_id_on_the_right_and_keeps_who_before_the_text(self):
        s = self.session()
        s.typed("pineapple launch readme words")
        lines = screen(self.run_tty("search", "pineapple", columns=150))
        row = first(lines, lambda line: "pineapple" in line and line.startswith("alpha"))
        self.assertRegex(row, r"^alpha +(asked|answered) +.*pineapple.* +\S+ +" + DATE + "$")

    def test_search_in_a_pipe_has_the_id_after_the_text(self):
        self.session().typed("pineapple launch")
        row = first(
            self.run_tabstop("search", "pineapple").stdout.splitlines(),
            lambda line: "pineapple launch" in line,
        )
        self.assertRegex(row, r"asked +pineapple launch +\S+ +" + DATE + "$")


class Report(Busy):
    def report(self, *arguments, columns=150):
        return screen(self.run_tty("report", "today", "--no-model", *arguments, columns=columns))

    def test_there_is_no_horizontal_rule(self):
        self.busy_at("/work/alpha")
        self.assertFalse(any("─" in line for line in self.report()))




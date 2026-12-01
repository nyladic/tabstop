"""Long rows are shown in full, under the text column, with the right-hand columns kept on the
first line. Nothing is cut and there is no flag for it."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_agents import Agents
from test_output import Screen, plain

WORDS = [f"word{n:02d}" for n in range(1, 25)]
LONG = " ".join(WORDS)  # 167 columns, longer than any row's room


def pieces(*counts):
    """LONG cut into lines of the given word counts."""
    out, at = [], 0
    for count in counts:
        out.append(" ".join(WORDS[at : at + count]))
        at += count
    return out


def first(head, text, ident, date, width, start):
    """A row's first line: head, text, gap, then the ID and the date at the right."""
    block = max(9, len(ident)) + 11
    gap = " " * max(width - block - start - len(text), 2)
    right = ident + " " * (max(9 - len(ident), 0) + 2 + 9 - len(date)) + date
    return head + text + gap + right


class Wrap(Screen):
    def shown(self, *arguments, columns):
        return plain(self.run_tty(*arguments, columns=columns)).splitlines()

    def after(self, lines, head, count):
        """The `count` lines from the row that starts with `head`."""
        at = next(i for i, line in enumerate(lines) if line.startswith(head))
        return lines[at : at + count]

    def ref(self, *arguments):
        rich = ("--rich",) if arguments[:1] in (("status",), ("search",), ("show",)) else ()
        found = json.loads(self.run_tabstop(*arguments, "--json", *rich).stdout)
        return found["decisions"][0]["id"]


class Rows(Wrap):
    """Status and todo rows: label, text, then an ID and a date."""

    def setUp(self):
        super().setUp()
        self.session().ai(f"tabstop state: here\ntabstop decided: {LONG}")
        self.id = self.ref("status", "alpha")

    def wrap_check(self, command, label, start):
        for columns, counts in ((80, (6, 6, 6, 6)), (120, (8, 8, 8))):
            width = min(columns, 96)
            parts = pieces(*counts)
            want = [first(label, parts[0], self.id, "today", width, start)]
            want += [" " * start + text for text in parts[1:]]
            lines = self.shown(*command, columns=columns)
            self.assertEqual(self.after(lines, label, len(want)), want, columns)

    def test_status_rows_wrap_under_the_text_column(self):
        self.wrap_check(("status", "alpha", "--all"), "decided     - ", 14)

    def test_no_ellipsis_from_cutting(self):
        out = "\n".join(self.shown("status", "alpha", "--all", columns=80))
        self.assertNotIn("…", out)
        self.assertIn(WORDS[-1], out)

    def test_wrap_is_not_an_option(self):
        for command in (("status", "alpha"), ("agents",), ()):
            self.assertEqual(self.run_tabstop(*command, "--wrap").returncode, 2, command)
            self.assertNotIn("--wrap", self.run_tabstop(*(command or ("--help",)), "--help").stdout)


class Overview(Wrap):
    """The overview row: project, label, text, then a date."""

    HEAD = "alpha    now         - "

    def test_the_stopped_at_row_wraps_under_the_text_column(self):
        self.session().ai(f"tabstop state: {LONG}")
        for columns, counts in ((80, (6, 6, 6, 6)), (120, (9, 9, 6))):
            width = min(columns, 96)
            parts = pieces(*counts)
            want = [self.top(self.HEAD, parts[0], width)] + [" " * 23 + p for p in parts[1:]]
            lines = self.shown(columns=columns)
            self.assertEqual(self.after(lines, "alpha", len(want)), want, columns)

    @staticmethod
    def top(head, text, width):
        """The row's first line: no ID and no room kept for one, so only the date at the right."""
        gap = " " * max(width - 9 - len(head) - len(text), 2)
        return head + text + gap + "today".rjust(9)


TASK = " ".join(WORDS[:14])  # an agent's task is stored at most 100 columns long


class AgentRows(Agents):
    """An agent's row: the state and ID first, then the task, then its facts under the task."""

    FACTS = "1 edit · not a git folder · tests passed · ran 4 min"

    def setUp(self):
        super().setUp()
        self.run = self.agent(self.main(), TASK, [("edit", "a.py"), ("test", True)])
        self.head = f"done       {self.run.id}  worker  "

    def shown(self, *arguments, columns):
        return plain(self.run_tty("agents", *arguments, columns=columns)).splitlines()

    def test_a_long_task_wraps_in_full(self):
        """One project has no empty "!" gutter: the row starts with its state, the task wraps
        under itself, and the facts follow on their own lines under the task, whole."""
        for columns in (80, 120):
            lines = self.shown(columns=columns)
            at = next(i for i, line in enumerate(lines) if line.startswith(self.head))
            column = len(self.head)
            row = [lines[at][column:]]
            for line in lines[at + 1 :]:
                if not line.startswith(" " * column) or not line.strip():
                    break
                row.append(line[column:])
            self.assertTrue(all(len(line) <= min(columns, 96) for line in lines[at:]), columns)
            joined = " ".join(row)
            self.assertEqual(joined, f"{TASK} {self.FACTS}", columns)
            facts_start = next(i for i, part in enumerate(row) if part.startswith("1 edit"))
            self.assertGreater(facts_start, 0, row)  # the facts never share the task's line
            self.assertNotIn("…", "\n".join(lines))

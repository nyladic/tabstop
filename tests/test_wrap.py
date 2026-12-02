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


def section(lines, heading):
    """The lines under `heading`, up to the next blank line."""
    at = lines.index(heading) + 1
    end = next((i for i in range(at, len(lines)) if not lines[i]), len(lines))
    return lines[at:end]


def point_words(rows):
    """The words of one numbered point whose wrapped lines hang under its text."""
    assert rows[0].startswith("1. "), rows
    assert all(row.startswith("   ") and not row.startswith("    ") for row in rows[1:]), rows
    return " ".join(row.strip() for row in rows).split(" ", 1)[1]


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

    def test_status_points_wrap_under_the_text(self):
        for columns in (80, 120):
            lines = self.shown("status", "alpha", "--all", columns=columns)
            rows = section(lines, "Decided")
            self.assertGreater(len(rows), 1, columns)
            self.assertTrue(all(len(row) <= columns for row in rows), columns)
            self.assertEqual(point_words(rows), f"{LONG}.  today", columns)

    def test_no_ellipsis_from_cutting(self):
        out = "\n".join(self.shown("status", "alpha", "--all", columns=80))
        self.assertNotIn("…", out)
        self.assertIn(WORDS[-1], out)

    def test_wrap_is_not_an_option(self):
        for command in (("status", "alpha"), ("agents",), ()):
            self.assertEqual(self.run_tabstop(*command, "--wrap").returncode, 2, command)
            self.assertNotIn("--wrap", self.run_tabstop(*(command or ("--help",)), "--help").stdout)


class Overview(Wrap):
    """The overview point: project and day, then the stopped-at text under it."""

    def test_the_stopped_at_text_wraps_under_the_project(self):
        self.session().ai(f"tabstop state: {LONG}")
        for columns in (80, 120):
            lines = self.shown(columns=columns)
            rows = section(lines, "Where each project stopped")
            self.assertGreater(len(rows), 2, columns)
            self.assertTrue(all(len(row) <= columns for row in rows), columns)
            words = " ".join(row.strip() for row in rows[1:])
            self.assertEqual(rows[0], "1. alpha  today")
            self.assertEqual(words, f"{LONG}.", columns)


TASK = " ".join(WORDS[:14])  # an agent's task is stored at most 100 columns long


class AgentRows(Agents):
    """An agent's point: its quoted task wraps, then its facts follow under it."""

    def setUp(self):
        super().setUp()
        self.run = self.agent(self.main(), TASK, [("edit", "a.py"), ("test", True)])

    def shown(self, *arguments, columns):
        return plain(self.run_tty("agents", *arguments, columns=columns)).splitlines()

    def test_a_long_task_wraps_in_full(self):
        for columns in (80, 120):
            lines = self.shown(columns=columns)
            rows = section(lines, "Done")
            self.assertTrue(all(len(line) <= columns for line in lines), columns)
            last = next(i for i, row in enumerate(rows) if row.endswith(f"{self.run.id}"))
            head = " ".join(row.strip() for row in rows[: last + 1])
            self.assertEqual(head, f'1. Worker, "{TASK}"  {self.run.id}', columns)
            facts = [row.strip().split(None, 1) for row in rows[last + 1 :]]
            self.assertEqual(facts[0], ["edits", "1 in this project"])
            self.assertEqual(facts[-1], ["ran", "4 min"])
            self.assertNotIn("…", "\n".join(lines))

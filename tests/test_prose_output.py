"""Format D: the seven reading commands print short sentences under headings.

Spec shape, from the design page. A header block (bold name, then facts in a 10 wide grey label
column), the answer sentence, sections that each have a heading and a blank line, headings never
numbered and points numbered, "Needs you" last, then a grey hint line. Empty sections are left out.
A wrapped line lines up under the first character of its text, and a command is never wrapped.
"""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import re
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake import FakeSession
from test_agents import Agents
from test_cli import RECENT
from test_output import Screen
from test_resume import Trace
from test_runs import PYTEST_BAD, call, result

FAILED = PYTEST_BAD.replace("FAILED t.py::a", "FAILED tests/test_limit.py::test_limit")

SHA = "abc" + "1234"
ESC = "\x1b["
GOLDEN = Path(__file__).resolve().parent / "fixtures" / "prose_json"
FIXED = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)  # a store whose times never move


def exact_json(shown: str, folder) -> str:
    """The JSON as printed, with only what a run cannot repeat changed: the temporary folder and
    the clock time of the run itself (as_of, until), and a since that defaults to the run's own
    day. Every ID and recorded time stays as printed."""
    shown = shown.replace(str(folder), "<dir>")
    today = date.today().isoformat()
    shown = shown.replace(f'"since": "{today}"', '"since": "<run day>"')
    return re.sub(r'"(as_of|until)": "[^"]*"', r'"\1": "<run time>"', shown)


def golden_check(case, name: str, shown: str) -> None:
    path = GOLDEN / f"{name}.json"
    if os.environ.get("TABSTOP_WRITE_GOLDEN"):
        GOLDEN.mkdir(parents=True, exist_ok=True)
        path.write_text(shown)
    case.assertEqual(shown, path.read_text(), name)


TRUE = f"{ESC}1;38;2;91;108;255m"
C256 = f"{ESC}1;38;5;63m"
BOLD = f"{ESC}1m"
RED = f"{ESC}1;31m"
DIM = f"{ESC}2m"


class Format(Screen):
    """A project named shop with notes, driven through the real command."""

    name = "shop"

    def project(
        self, state=("Checkout page works and tests pass",), decided=(), failing=False, bare=False
    ):
        # a failing run is only read for a folder that is not a checkout, as test_proof does
        bare = bare or failing
        folder = "/work/alpha" if bare else self.repo(commits=1)
        self.name = "alpha" if bare else "shop"
        file = FakeSession(self.root, "s1", cwd=str(folder), at=RECENT)
        for text in state:
            file.ai(f"tabstop now: {text}")
        for text in decided:
            file.ai(f"tabstop decided: {text}")
        if failing:
            tests = FakeSession(self.root, "t", cwd=str(folder), at=RECENT)
            tests.typed("go")
            tests.tool_edit("Edit", f"{folder}/f.py")
            call(tests, "pytest -q", "t1")
            result(tests, "t1", FAILED, error=True)
        return folder

    def out(self, *arguments, columns=80, **env):
        self.env["COLUMNS"] = str(columns)
        self.env.update(env)
        done = self.run_tabstop(*arguments, tty=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("\x1b", done.stdout)
        return done.stdout.splitlines()

    def heading_at(self, lines, heading):
        """The index of a heading line, which has a blank line before it and points right after."""
        self.assertIn(heading, lines)
        at = lines.index(heading)
        self.assertEqual(lines[at - 1], "", heading)
        self.assertNotEqual(lines[at + 1], "", heading)  # the points follow the heading at once
        return at


class Status(Format):
    def test_status_is_a_header_a_sentence_sections_and_a_hint(self):
        self.project(
            state=("Cart totals are fixed", "Checkout page works and tests pass"),
            decided=("Payments go through one gateway, because it is simpler",),
        )
        lines = self.out("status", "shop")
        self.assertEqual(lines[0], "shop")
        self.assertTrue(lines[1].startswith("stopped   today"), lines[1])
        self.assertIn("branch    main", lines)
        self.assertIn("Checkout page works and tests pass.", lines)
        self.assertEqual(lines[lines.index("Checkout page works and tests pass.") - 1], "")
        at = self.heading_at(lines, "Earlier today")
        self.assertEqual(lines[at + 1], "1. Cart totals are fixed.")
        at = self.heading_at(lines, "Decided today")
        self.assertEqual(
            lines[at + 1], "1. Payments go through one gateway, because it is simpler."
        )
        self.assertEqual(lines[-1], "Every decision, rule, commit and test run with --all.")
        text = "\n".join(lines)
        for old in ("Tabstop ·", "- ", "more  "):
            self.assertNotIn(old, text)

    def test_the_label_column_is_ten_wide(self):
        self.project()
        lines = self.out("status", "shop")
        facts = [line for line in lines[1:5] if re.match(r"^[a-z]+ +\S", line)]
        self.assertTrue(facts)
        for line in facts:
            self.assertEqual(len(re.match(r"^[a-z]+ +", line).group(0)), 10, line)

    def test_a_note_gets_a_full_stop_only_when_it_has_none(self):
        self.project(state=("Ends with a stop.", "Has none"))
        text = "\n".join(self.out("status", "shop"))
        self.assertIn("Has none.", text)
        self.assertIn("Ends with a stop.", text)
        self.assertNotIn("stop..", text)

    def test_empty_sections_are_left_out(self):
        self.project()
        text = "\n".join(self.out("status", "shop"))
        for heading in ("Earlier today", "Decided today", "Needs you"):
            self.assertNotIn(heading, text)

    def test_needs_you_comes_last_before_the_hint(self):
        self.project(failing=True)
        lines = self.out("status", self.name)
        at = self.heading_at(lines, "Needs you")
        self.assertTrue(lines[at + 1].startswith("1. Tests failed "), lines[at + 1])
        self.assertTrue(lines[at + 1].endswith("Run them again."), lines[at + 1])
        self.assertEqual(lines[at + 2], "")
        self.assertEqual(len(lines) - at, 4, lines[at:])
        self.assertIn("state     needs you", lines)

    def test_a_long_point_wraps_under_its_first_letter(self):
        words = " ".join(f"word{n}" for n in range(30))
        self.project(state=(f"Earlier {words}", "Short answer"))
        lines = self.out("status", "shop", columns=40)
        first = next(i for i, line in enumerate(lines) if line.startswith("1. Earlier"))
        end = first
        while lines[end + 1] != "":
            end += 1
        self.assertGreater(end, first)
        for line in lines[first + 1 : end + 1]:
            self.assertTrue(line.startswith("   ") and line[3] != " ", repr(line))
        for line in lines:
            self.assertLessEqual(len(line), 40, line)

    def test_a_long_header_fact_wraps_under_its_text(self):
        folder = self.project()
        import subprocess

        branch = "feature/" + "-".join(["a-very-long-branch-name"] * 3)
        subprocess.run(["git", "-C", str(folder), "switch", "-q", "-c", branch], check=True)
        lines = self.out("status", "shop", columns=50)
        at = next(i for i, line in enumerate(lines) if line.startswith("branch    "))
        self.assertTrue(lines[at + 1].startswith(" " * 10), lines[at : at + 2])
        self.assertFalse(lines[at + 1].startswith(" " * 11))

    def test_the_width_is_80_when_nothing_says_otherwise(self):
        self.project(state=("Short", " ".join(["longer"] * 40)))
        self.env.pop("COLUMNS", None)
        done = self.run_tabstop("status", "shop", tty=False)
        lines = done.stdout.splitlines()
        self.assertTrue(all(len(line) <= 80 for line in lines))
        self.assertTrue(any(len(line) > 70 for line in lines))

    def test_all_lists_every_decision(self):
        self.project(decided=[f"Decision number {n}, because" for n in range(7)])
        lines = self.out("status", "shop", "--all")
        self.heading_at(lines, "Decided")
        self.assertEqual(sum("Decision number" in line for line in lines), 7)


class Colour(Format):
    def run_colour(self, *arguments, columns=80, **env):
        self.env.pop("NO_COLOR", None)
        self.env.pop("COLORTERM", None)
        return self.run_tty(*arguments, columns=columns, **env)

    def setUp(self):
        super().setUp()
        self.project(
            state=("Cart totals are fixed", "Checkout page works and tests pass"),
            decided=("Payments go through one gateway",),
            failing=True,
        )

    def test_truecolor_headings(self):
        raw = self.run_colour("status", self.name, COLORTERM="truecolor")
        self.assertIn(f"{TRUE}Earlier today{ESC}0m", raw)
        self.assertEqual(
            self.run_colour("status", self.name, COLORTERM="24bit").count(TRUE), raw.count(TRUE)
        )

    def test_256_colour_headings(self):
        raw = self.run_colour("status", self.name, TERM="xterm-256color")
        self.assertIn(f"{C256}Earlier today{ESC}0m", raw)
        self.assertNotIn("38;2;", raw)

    def test_sixteen_colour_headings_are_bold_with_no_colour(self):
        raw = self.run_colour("status", self.name, TERM="xterm")
        self.assertIn(f"{BOLD}Earlier today{ESC}0m", raw)
        self.assertNotIn("38;", raw)

    def test_needs_you_and_failures_are_red(self):
        raw = self.run_colour("status", self.name, COLORTERM="truecolor")
        self.assertIn(f"{RED}Needs you{ESC}0m", raw)
        self.assertIn(f"{ESC}31mTests failed{ESC}0m ", raw)

    def test_name_is_bold_and_labels_are_grey(self):
        raw = self.run_colour("status", self.name, COLORTERM="truecolor")
        self.assertTrue(raw.startswith(f"{BOLD}{self.name}{ESC}0m\n"), repr(raw[:40]))
        self.assertIn(f"{DIM}stopped   {ESC}0m", raw)
        self.assertIn(f"{DIM}Every decision", raw)

    def test_no_escapes_with_no_color_dumb_terminal_or_a_pipe(self):
        self.assertNotIn("\x1b", self.run_colour("status", self.name, NO_COLOR="1"))
        self.assertNotIn("\x1b", self.run_colour("status", self.name, TERM="dumb"))
        piped = self.run_tabstop("status", self.name, tty=False)
        self.assertNotIn("\x1b", piped.stdout)

    def test_search_still_marks_the_match(self):
        raw = self.run_colour("search", "cart", COLORTERM="truecolor")
        self.assertIn(f"{ESC}1;33mCart{ESC}0m", raw)


class Overview(Format):
    def test_overview_lists_each_project_as_one_point(self):
        self.project(bare=True)
        lines = self.out()
        self.assertEqual(lines[0], "Tabstop")
        self.assertTrue(re.match(r"^date      \w{3} \d+ \w{3}$", lines[1]), lines[1])
        self.assertIn("projects  1", lines)
        at = self.heading_at(lines, "Where each project stopped")
        self.assertEqual(lines[at + 1], "1. alpha  today")
        self.assertEqual(lines[at + 2], "   Checkout page works and tests pass.")
        self.assertEqual(lines[-1], "See one project with tabstop status <name>.")

    def test_a_project_that_needs_you_is_counted_and_listed_last(self):
        self.project(failing=True)
        lines = self.out()
        self.assertIn("projects  1, and 1 needs you", lines)
        at = self.heading_at(lines, "Needs you")
        self.assertEqual(lines[at + 1], f"1. {self.name}")
        self.assertTrue(lines[at + 2].startswith("   Tests failed "), lines[at + 2])
        self.assertTrue(lines[at + 2].endswith("Run them again."))
        self.assertEqual(lines[-1], "See one project with tabstop status <name>.")

    def test_passing_tests_are_not_repeated(self):
        self.project(bare=True)
        self.assertNotIn("tests", "\n".join(self.out()).lower().replace("tests pass", ""))


class Check(Format):
    def test_a_failure_is_a_header_and_one_instruction(self):
        self.project(failing=True)
        done = self.run_tabstop("check", self.name, tty=False)
        self.assertEqual(done.returncode, 1)
        lines = done.stdout.splitlines()
        self.assertEqual(lines[0], self.name)
        self.assertTrue(lines[1].startswith("tests     failed "), lines[1])
        self.assertEqual(lines[2], "test      test_limit")
        self.assertEqual(lines[3], "state     needs you")
        at = self.heading_at(lines, "Needs you")
        self.assertEqual(lines[at + 1], "1. Run the tests again before saying the work is done.")

    def test_a_pass_has_no_needs_you_section(self):
        folder = "/work/alpha"
        file = FakeSession(self.root, "s1", cwd=folder, at=RECENT)
        file.typed("go")
        file.tool_edit("Edit", f"{folder}/f.py")
        from test_runs import PYTEST_OK

        call(file, "pytest -q", "t1")
        result(file, "t1", PYTEST_OK)
        lines = self.out("check", "alpha")
        self.assertEqual(lines[0], "alpha")
        self.assertTrue(lines[1].startswith("tests     passed after the last edit"), lines[1])
        self.assertIn("state     ok", lines)
        self.assertNotIn("Needs you", lines)


class AgentList(Agents):
    def out(self, *arguments, columns=80):
        self.env["COLUMNS"] = str(columns)
        done = self.run_tabstop(*arguments, tty=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.splitlines()

    def test_agents_are_sections_of_points_with_facts_under_each(self):
        main = self.main()
        run = self.agent(main, steps=[("edit", "a.py"), ("test", True)])
        lines = self.out("agents", "alpha")
        self.assertEqual(lines[0], "alpha agents")
        self.assertEqual(lines[1], "date      today")
        self.assertEqual(lines[2], "runs      2, with 1 done and 1 no result")
        at = lines.index("Done")
        self.assertEqual(lines[at - 1], "")
        self.assertEqual(lines[at + 1], f'1. Worker, "split the module"  {run.id}')
        self.assertEqual(lines[at + 2], "   edits     1 in this project")
        self.assertTrue(any(line.startswith("   tests     ") for line in lines))
        self.assertTrue(lines[-1].startswith("To carry one on, run tabstop resume"))

    def test_one_agent_is_a_header_then_edits_commits_and_tests(self):
        main = self.main()
        run = self.agent(
            main,
            task="split the module",
            steps=[("edit", "a.py"), ("edit", "b.py"), ("test", True), ("commit", SHA)],
        )
        lines = self.out("agents", run.id)
        self.assertEqual(lines[0], f"Worker {run.id}")
        blank = lines.index("")
        header = lines[1:blank]
        for line in header:
            self.assertRegex(line, r"^[a-z]{3,8} +\S", line)
            self.assertEqual(line[:10].rstrip(), line[:10].strip(), line)  # a 10 wide label
            self.assertNotEqual(line[10], " ", line)
        self.assertEqual(header[0], "project   alpha")
        self.assertEqual(header[1], "asked     split the module")
        self.assertEqual([x[:10].strip() for x in header[2:5]], ["status", "ran", "parent"])
        order = [x for x in lines if x in ("Edits", "Commits", "Tests", "Saved work")]
        self.assertEqual(order[:3], ["Edits", "Commits", "Tests"])
        at = lines.index("Edits")
        self.assertEqual(lines[at + 1 : at + 3], ["1. a.py", "2. b.py"])
        self.assertEqual(lines[lines.index("Commits") + 1], f"1. Recorded commit {SHA}.")
        self.assertRegex(lines[lines.index("Tests") + 1], r"^1\. Passed after its last edit")
        self.assertEqual(lines[-1], f"To carry this run on, run tabstop resume {run.id}.")

    def test_a_failed_test_is_red_in_the_detail_and_the_colour_is_only_the_word(self):
        main = self.main()
        run = self.agent(main, steps=[("edit", "a.py"), ("test", False)])
        self.assertIn("1. Failed after its last edit", "\n".join(self.out("agents", run.id)))
        coloured = self.run_tty("agents", run.id, columns=80)
        self.assertRegex(coloured, r"1\. \x1b\[[0-9;]*mFailed\x1b\[0m after its last edit")

    def test_the_detail_hint_keeps_its_command_whole_at_a_narrow_width(self):
        main = self.main()
        run = self.agent(main, steps=[("edit", f"f{n}.py") for n in range(5)])
        for columns in (40, 60):
            lines = self.out("agents", run.id, columns=columns)
            self.assertEqual([x for x in lines if len(x) > columns], [], columns)
            joined = "\n".join(lines)
            self.assertIn(f"tabstop agents {run.id} --all.", joined, columns)
            self.assertIn(f"tabstop resume {run.id}.", joined, columns)

    def test_an_agent_with_no_edits_says_none_in_this_project(self):
        main = self.main()
        self.agent(main)
        text = "\n".join(self.out("agents", "alpha"))
        self.assertIn("edits     none in this project", text)
        self.assertNotIn("no edits", text)

    def test_times_use_the_24_hour_clock(self):
        main = self.main()
        self.agent(main, steps=[("edit", "a.py")], result_kind=None)
        text = "\n".join(self.out("agents", "alpha"))
        self.assertNotRegex(text, r"\b[AP]M\b|\b\d{1,2}:\d{2} ?[ap]m\b")
        self.assertRegex(text, r"active +\d{2}:\d{2}")

    def test_a_run_with_no_result_comes_before_done(self):
        main = self.main()
        self.agent(main, task="finished job")
        self.agent(main, task="still going", result_kind=None, steps=[("edit", "a.py")])
        lines = self.out("agents", "alpha")
        self.assertLess(lines.index("No result"), lines.index("Done"))


class Resume(Trace):
    def out(self, *arguments, columns=80):
        self.env["COLUMNS"] = str(columns)
        done = self.run_tabstop(*arguments, tty=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.splitlines()

    def test_resume_is_a_header_saved_work_and_a_brief(self):
        main, run = self.world()
        self.write(self.snap(main.session, run.agent))
        lines = self.out("resume", run.id)
        self.assertEqual(lines[0], f"Worker {run.id}")
        self.assertEqual(lines[1], "project   alpha")
        self.assertEqual(lines[2], "asked     split the module")
        self.assertTrue(lines[3].startswith("status    done, "), lines[3])
        self.assertTrue(lines[4].startswith("stopped   today "), lines[4])
        at = lines.index("Saved work")
        self.assertTrue(lines[at + 1].startswith("1. alpha on main, today "), lines[at + 1])
        self.assertIn("Brief for a new agent", lines)
        self.assertEqual(
            lines[-1],
            "Each command brings back one repo into a new folder. Nothing is overwritten.",
        )

    def test_a_command_is_never_wrapped(self):
        main, run = self.world()
        self.write(self.snap(main.session, run.agent))
        command = f"agent-snapshot restore {main.session}/{run.agent} /work/alpha-{run.id}"
        for columns in (80, 40):
            lines = self.out("resume", run.id, columns=columns)
            whole = [line for line in lines if line.strip() == command]
            self.assertTrue(whole, columns)
            self.assertTrue(whole[0].startswith("   "), whole[0])
            self.assertGreaterEqual(len(whole), 2, "the brief repeats the command whole")


class Search(Format):
    def seed(self):
        folder = self.repo(commits=1)
        file = FakeSession(self.root, "s1", cwd=str(folder), at=RECENT)
        file.typed("please fix the cart totals")
        file.ai("tabstop decided: Cart totals use whole cents, because floats drift")
        file.ai("tabstop now: Cart totals are fixed")
        return file

    def ref_of(self, text):
        self.run_tabstop("status", "shop")
        from tabstop.store import connection

        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        return db.execute("SELECT ref FROM notes WHERE text LIKE ?", (text + "%",)).fetchone()[
            "ref"
        ]

    def now_notes(self, start=None):
        """Three now notes in one project. The second replaces the first through was:, and the
        third is the newest, so the first is out of date and the second is an earlier note. All four
        sit in the past by default, ending an hour ago, so a clock near midnight never moves one of
        them to another day (tests/clock.py keeps local time at 22:00 or earlier)."""
        start = start or datetime.now(timezone.utc) - timedelta(hours=4)
        folder = self.repo(commits=1)
        FakeSession(self.root, "s1", cwd=str(folder), at=start).ai("tabstop now: Cart one drafted")
        FakeSession(self.root, "s2", cwd=str(folder), at=start + timedelta(hours=1)).ai(
            "tabstop now: Cart two drafted"
        )
        first = self.ref_of("Cart one drafted")
        FakeSession(self.root, "s3", cwd=str(folder), at=start + timedelta(hours=2)).ai(
            f"tabstop now: Cart three drafted, was: {first}"
        )
        FakeSession(self.root, "s4", cwd=str(folder), at=start + timedelta(hours=3)).ai(
            "tabstop now: Cart four drafted"
        )

    def tails(self, *arguments):
        lines = self.out("search", "cart", *arguments)
        at = self.heading_at(lines, "Where it stopped")
        found = {}
        for line in lines[at + 1 :]:
            if not line.strip():
                break
            word = re.search(r"Cart (\w+) drafted", line)
            if not word:  # a fact line under a point, such as its project
                continue
            found[word.group(1)] = re.search(r"  (today · .*)$", line).group(1)
        return found

    def test_only_the_newest_now_note_is_where_it_stands(self):
        self.now_notes()
        tails = self.tails()
        self.assertRegex(tails["four"], r"^today · \S+$")  # the newest carries no mark
        self.assertRegex(tails["two"], r"^today · earlier · \S+$")  # older, and mechanical
        self.assertNotIn("out of date", tails["two"])
        self.assertRegex(tails["three"], r"^today · earlier · \S+$")
        self.assertNotIn("one", tails)  # a note replaced through was: is not a result at all

    def test_out_of_date_is_kept_for_a_replaced_note_and_earlier_is_not_said_for_it(self):
        from tabstop.cli.commands import search
        from tabstop.core.viewtypes import Status

        def note(ref, status):
            return Status(ref, "p", "state", "Cart " + ref, "", "s", "2026-11-01T10:00:00Z", status)

        def row(found):
            return (found, [], 1)

        shown = [row(note("sold", "replaced")), row(note("sage", "standing"))]
        shown.append(row(note("snew", "standing")))
        hits = search.Hits(
            "cart",
            {"p": "shop"},
            "shop",
            "",
            [],
            [],
            "all",
            shown,
            [],
            [],
            earlier=frozenset({"sage"}),
        )
        points = search.note_points(hits, date(2026, 12, 2))["state"]
        tails = {p.text.split()[1].rstrip("."): p.tail for p in points}
        self.assertIn("out of date", tails["sold"])
        self.assertNotIn("earlier", tails["sold"])
        self.assertIn("earlier", tails["sage"])
        self.assertNotIn("out of date", tails["sage"])
        self.assertNotIn("earlier", tails["snew"])
        self.assertNotIn("out of date", tails["snew"])

    def test_earlier_is_only_for_now_notes_and_json_is_unchanged(self):
        self.now_notes(FIXED)
        json_out = self.run_tabstop("search", "cart", "--json").stdout
        self.assertNotIn("earlier", json_out)
        golden_check(self, "search_earlier", exact_json(json_out, self.dir))

    def test_a_hint_wraps_before_its_command_never_inside_it(self):
        self.seed()
        for columns in (30, 40, 50, 80):
            lines = self.out("search", "cart", columns=columns)
            hint = lines[-2:] if lines[-1].startswith("tabstop show") else lines[-1:]
            text = " ".join(hint)
            self.assertRegex(text, r"To read a whole turn, run tabstop show \S+\.$", columns)
            command = next(x for x in lines if x.startswith("tabstop show") or "tabstop show" in x)
            self.assertRegex(command, r"tabstop show \S+\.$", columns)
            self.assertFalse([x for x in lines if x.rstrip().endswith(("run tabstop", "tabstop"))])

    def test_search_is_sections_by_kind_with_ids_at_the_end(self):
        self.seed()
        lines = self.out("search", "cart")
        self.assertEqual(lines[0], 'Search "cart"')
        self.assertTrue(lines[1].startswith("project   "), lines[1])
        self.assertTrue(lines[2].startswith("found     2 notes and "), lines[2])
        for heading in ("Where it stopped", "Decided", "Messages"):
            self.heading_at(lines, heading)
        at = self.heading_at(lines, "Messages")
        self.assertTrue(
            any(
                re.match(r"^\d\. You · please fix the cart totals\.?  today · \S+$", line)
                for line in lines[at:]
            )
        )
        self.assertRegex(
            lines[self.heading_at(lines, "Decided") + 1],
            r"^1\. Cart totals use whole cents, because floats drift\.  today · \S+$",
        )
        self.assertRegex(lines[-1], r"^To read a whole turn, run tabstop show \S+\.$")

    def test_a_message_that_wraps_hangs_under_its_text(self):
        file = self.seed()
        file.typed("cart " + " ".join(f"word{n}" for n in range(30)))
        lines = self.out("search", "cart", columns=40)
        at = self.heading_at(lines, "Messages")
        point = [line for line in lines[at + 1 :] if line.startswith("1. ")]
        self.assertTrue(point)
        follow = lines[lines.index(point[0]) + 1]
        self.assertTrue(follow.startswith("   ") and follow[3] != " ", repr(follow))

    def test_nothing_found_stays_one_sentence(self):
        self.seed()
        lines = self.out("search", "zebra")
        self.assertTrue(lines[0].startswith('Nothing matches "zebra"'))


class Show(Format):
    def test_show_a_note_has_facts_then_the_text_then_the_turn(self):
        folder = self.repo(commits=1)
        file = FakeSession(self.root, "sess-one", cwd=str(folder), at=RECENT)
        file.typed("please decide the gateway")
        file.ai("tabstop decided: Payments go through one gateway, because it is simpler")
        ref = self.note_id_of("Payments go through one gateway, because it is simpler")
        lines = self.out("show", ref)
        self.assertRegex(lines[0], r"^Note \S+$")
        self.assertEqual(lines[1], "type      decided")
        self.assertRegex(lines[2], r"^written   today \d{2}:\d{2} in shop$")
        self.assertEqual(lines[3], "current   yes")
        self.assertIn("Payments go through one gateway, because it is simpler.", lines)
        self.heading_at(lines, "You asked")
        self.assertIn("please decide the gateway", lines)
        self.assertEqual(lines[-1], "claude --resume sess-one")
        self.assertEqual(lines[-2], "To open that session again, run this.")

    def test_show_keeps_a_notes_forget_and_unforget_history(self):
        folder = self.repo(commits=1)
        file = FakeSession(self.root, "sess-one", cwd=str(folder), at=RECENT)
        file.typed("please decide the gateway")
        file.ai("tabstop decided: Payments go through one gateway, because it is simpler")
        ref = self.note_id_of("Payments go through one gateway, because it is simpler")
        self.run_tabstop("forget", ref, "--yes")
        self.run_tabstop("unforget", ref, "--yes")
        text = "\n".join(self.out("show", ref))
        self.assertIn("History", text)
        self.assertRegex(text, r"(?m)^ +then +forgotten today$")
        self.assertRegex(text, r"(?m)^ +then +brought back today$")

    def test_show_names_what_a_replacement_replaces_and_what_replaced_it(self):
        folder = self.repo(commits=1)
        file = FakeSession(self.root, "sess-one", cwd=str(folder), at=RECENT)
        file.ai("tabstop decided: use A")
        old = self.note_id_of("use A")
        file.ai(f"tabstop decided: use B, was: {old}")
        new = self.note_id_of("use B")
        text = "\n".join(self.out("show", new))
        self.assertRegex(text, rf"(?m)^ +replaces +{old}$")
        self.assertRegex(text, rf"(?m)^ +then +replaced by {new}")
        self.assertRegex(text, r"(?m)^current   yes$")

    def test_a_replaced_note_is_current_no_and_not_red(self):
        folder = self.repo(commits=1)
        file = FakeSession(self.root, "sess-one", cwd=str(folder), at=RECENT)
        file.ai("tabstop decided: use A")
        old = self.note_id_of("use A")
        file.ai(f"tabstop decided: use B, was: {old}")
        shown = self.run_tty("show", old, columns=80, COLORTERM="truecolor")
        line = next(x for x in shown.splitlines() if "current" in x)
        self.assertNotIn("\x1b[31m", line)

    def note_id_of(self, text):
        self.run_tabstop("status", "shop")
        from tabstop.store import connection

        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        row = db.execute("SELECT ref FROM notes WHERE text LIKE ?", (text + "%",)).fetchone()
        return row["ref"]

    def test_the_resume_command_is_never_wrapped(self):
        folder = self.repo(commits=1)
        session = "sess-" + "x" * 40
        file = FakeSession(self.root, session, cwd=str(folder), at=RECENT)
        file.typed("please decide the gateway")
        file.ai("tabstop decided: Payments go through one gateway, because it is simpler")
        ref = self.note_id_of("Payments go through one gateway, because it is simpler")
        lines = self.out("show", ref, columns=40)
        hit = [line for line in lines if session in line]
        self.assertEqual(len(hit), 1, hit)
        self.assertEqual(hit[0], f"claude --resume {session}")
        self.assertEqual(lines[lines.index(hit[0]) - 1], "To open that session again, run this.")


class JsonUnchanged(Format):
    """`--json` is the 0.3.2 output, byte for byte, for a fixed store."""

    DOCS = (
        ("overview", ()),
        ("status", ("status", "shop")),
        ("check", ("check", "shop")),
        ("search", ("search", "cart")),
        ("agents", ("agents", "shop")),
    )

    def build(self):
        folder = self.repo(commits=0)  # no commit, so no hash or time changes between runs
        file = FakeSession(self.root, "s1", cwd=str(folder), at=FIXED)
        file.typed("please fix the cart totals")
        file.ai("tabstop decided: Cart totals use whole cents, because floats drift")
        file.ai("tabstop rule: Never store money as floats")
        file.ai("tabstop now: Cart totals are fixed")
        file.tool_edit("Edit", f"{folder}/cart.py")
        call(file, "pytest -q", "t1")
        result(file, "t1", FAILED, error=True)

    def test_json_matches_the_033_golden_files(self):
        self.build()
        for name, arguments in self.DOCS:
            done = self.run_tabstop(*arguments, "--json", tty=False)
            json.loads(done.stdout)
            golden_check(self, name, exact_json(done.stdout, self.dir))


if __name__ == "__main__":
    unittest.main()

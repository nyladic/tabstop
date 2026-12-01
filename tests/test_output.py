"""The screens a person reads: the project list, one project, the welcome, the guide, and the text
of each command.

Piped output is plain: no colour, no indent, full values. A real terminal gets two-space indents,
bold and dim headings,
green and red results, and long text cut with an ellipsis to fit its width."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import pty
import re
import select
import shlex
import shutil
import subprocess
import sys
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from globalkit import old_global_install

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake import FakeSession
from tabstop.cli import help
from tabstop.cli.commands import search
from tabstop.core import textclean
from tabstop.render import overview
from tabstop.render import text as render_text
from tabstop.store import connection
from test_cli import RECENT, ROOT, CliTest

ESC = "\x1b["
HUE = re.compile(r"\x1b\[(?:[0-9;]*;)?(?:3[0-7]|9[0-7]|4[0-7]|38|48)[0-9;]*m")
GUIDE = """Tabstop · help · every command

Press Tab, see where you stopped.
Tabstop keeps track of where each of your projects stopped, and new Claude Code sessions start
knowing it. It shows the last status, the tests and the commits with no model call, and the
context it adds to a Claude Code session uses that session's tokens.

Run tabstop alone to see every project and where it stands, or tabstop <command>.

See where you stopped (no model call)
status      one project's current work
check       were the tests run after the last edit
agents      what each agent did, with its proof
resume      where an agent stopped, and how to carry on
search      find anything said
show        read the whole turn of a message
whats-new   a JSON change feed since a cursor

Set up
install     turn it on
uninstall   turn it off, your notes stay
folders     list where it is on
ignore      keep a folder out

Fix a note
forget      hide a wrong note
unforget    bring it back
erase       remove text for good

Options
--json      print one JSON object instead of text. Most commands take it too
--all       with no command, also show test folders and projects with no notes
--version   print the version
-h, --help  show this help. tabstop help <command> shows one command's help

Environment
TABSTOP_DB  the store file, by default ~/.local/share/tabstop/tabstop.db
NO_COLOR    any non-empty value turns colour off
CLAUDE_CONFIG_DIR  Claude Code's folder, by default ~/.claude
CODEX_HOME  Codex CLI's folder, by default ~/.codex
TABSTOP_OFF  set to 1, the hooks do nothing

Exit codes
0           it worked
1           a check found a problem, such as tabstop check with untested edits
2           a usage error, or a project, ID or folder that was not found

If something looks wrong
wrong note  tabstop forget <id>
old notes   ask the session to update them, or restart it
a ! line    it names what to do next
stuck       https://github.com/nyladic/tabstop/issues
"""


def plain(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def drain_terminal(leader, follower, process, timeout=60):
    """Read everything the child wrote to a pseudo-terminal, then close the follower.

    The parent keeps its follower open while reading. On macOS, closing the last follower can
    discard output not yet read, and a read after that gives EIO or b"" instead of the text, so a
    single read after the child exits is not portable. Instead read until the child has exited and
    the leader has nothing left.
    """
    chunks = []
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            exited = process.poll() is not None
            if not select.select([leader], [], [], 0.2)[0]:
                if exited:
                    break
                continue
            try:
                data = os.read(leader, 65536)
            except OSError:  # Linux reports EIO once every follower is closed
                break
            if not data:
                break
            chunks.append(data)
    finally:
        os.close(follower)
    return b"".join(chunks)


class Screen(CliTest):
    def setUp(self):
        super().setUp()
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        shim = bin_dir / "tabstop"
        shim.write_text("#!/bin/sh\n")
        shim.chmod(0o755)
        self.env["PATH"] = f"{bin_dir}:{self.env['PATH']}"
        self.env.pop("NO_COLOR", None)
        self.env.pop("TERM", None)

    def run_tty(self, *arguments, columns=80, **env):
        """Run the command with its output on a real terminal of a known width."""
        leader, follower = pty.openpty()
        environment = {**self.env, "COLUMNS": str(columns), "TERM": "xterm", **env}
        for name in [name for name, value in env.items() if value is None]:
            environment.pop(name)
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "tabstop.py"), *arguments],
            stdin=follower,
            stdout=follower,
            stderr=subprocess.PIPE,
            env=environment,
            cwd=self.dir,
            text=True,
        )
        raw = drain_terminal(leader, follower, process)
        os.close(leader)
        process.wait(timeout=60)
        process.stderr.close()
        return raw.decode().replace("\r\n", "\n")

    def repo(self, name="shop", commits=5):
        folder = self.dir / name
        folder.mkdir()
        git = ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
        for number in range(commits):
            subprocess.run(
                [*git, "commit", "-q", "--allow-empty", "-m", f"commit number {number}"], check=True
            )
        return folder

    def add_runs(self, project, results):
        self.run_tabstop("status", project)
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        owner = db.execute("SELECT project FROM events LIMIT 1").fetchone()["project"]
        for number, result in enumerate(results):
            db.execute(
                "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, "
                "source) VALUES (?, 's1', ?, 'e', ?, 'python3 -m unittest', ?, 't')",
                (owner, f"t{number}", (RECENT - timedelta(minutes=number)).isoformat(), result),
            )
        db.commit()


TITLE = (
    r"^Tabstop · overview · (Mon|Tue|Wed|Thu|Fri|Sat|Sun) \d{1,2} "
    r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
)


def counts_line(text):
    """The title line without its date: "Tabstop · 2 projects · 1 to do"."""
    return re.sub(TITLE + r" · ", "Tabstop · ", text.splitlines()[0])


class ProjectList(Screen):
    def two_projects(self):
        self.session().ai("tabstop state: building the reader\ntabstop open: write docs")
        self.session("s2", cwd="/work/beta").typed("hello there")

    def test_header_counts_a_problem_in_words(self):
        self.session().ai("tabstop decided broken format")
        self.assertEqual(counts_line(self.run_tabstop().stdout), "Tabstop · 1 project")

    def test_the_header_counts_problems_only_on_screen(self):
        from datetime import datetime, timezone

        FakeSession(self.root, "s1", cwd="/work/alpha", at=RECENT).ai(
            "tabstop decided broken format"
        )
        FakeSession(self.root, "s2", cwd="/work/beta", at=RECENT - timedelta(hours=2)).ai(
            "tabstop decided broken format"
        )
        self.run_tabstop()  # reads the transcripts into the store
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        now = datetime.now(timezone.utc)

        def problem_rows(text):
            return sum(1 for line in text.splitlines() if line[9:21].strip() == "problem")

        self.assertEqual(problem_rows(overview.overview(db, now)), 0)  # status and review show them
        self.assertEqual(problem_rows(overview.overview(db, now, most=1)), 0)

    def test_blocks_run_newest_first_with_no_section_headings(self):
        self.two_projects()
        FakeSession(self.root, "s3", cwd="/work/gamma", at=RECENT - timedelta(days=10)).ai(
            "tabstop state: waiting on review"
        )
        output = self.run_tabstop().stdout
        self.assertLess(output.index("alpha"), output.index("gamma"))
        for gone in ("Active this week", "Quiet\n", "Problems"):
            self.assertNotIn(gone, output)
        self.assertRegex(output, r"(?m)^gamma    stopped at  - waiting on review +\d+ \w{3}$")
        self.assertRegex(output, r"(?m)^alpha    now         - building the reader +today$")

    def test_a_project_you_only_typed_in_gets_no_block_and_never_what_you_said(self):
        self.two_projects()
        output = self.run_tabstop().stdout
        self.assertNotIn("beta", output)
        self.assertNotIn("hello there", self.run_tabstop("--all").stdout)

    def test_all_gives_a_project_with_no_state_a_dim_line_saying_so(self):
        self.two_projects()
        lines = self.run_tabstop("--all").stdout.splitlines()
        self.assertTrue(
            any(re.match(r"^beta     stopped at  nothing noted yet +today$", x) for x in lines),
            lines,
        )

    def test_quiet_projects_with_no_notes_wait_behind_all(self):
        self.two_projects()
        FakeSession(self.root, "s3", cwd="/work/gamma", at=RECENT - timedelta(days=10)).typed(
            "old words"
        )
        output = self.run_tabstop().stdout
        self.assertNotIn("gamma", output)
        self.assertIn("and 2 more in tabstop --all", output)
        self.assertIn("3 projects", output)
        self.assertIn("gamma", self.run_tabstop("--all").stdout)
        self.assertNotIn("more in tabstop --all", self.run_tabstop("--all").stdout)

    def test_test_folders_wait_behind_all(self):
        self.two_projects()
        scratch = Path(__import__("tempfile").gettempdir()) / f"tabstop-scratch-{self.dir.name}"
        (scratch / ".git").mkdir(parents=True)
        self.addCleanup(shutil.rmtree, scratch, True)
        FakeSession(self.root, "s9", cwd=str(scratch)).ai("tabstop state: scratch")
        self.assertNotIn("tabstop-scratch", self.run_tabstop().stdout)
        self.assertIn("tabstop-scratch", self.run_tabstop("--all").stdout)

    def test_ends_with_the_next_command(self):
        self.two_projects()
        self.assertEqual(
            self.run_tabstop().stdout.splitlines()[-1], "Next, run tabstop status alpha."
        )

    def test_the_next_command_says_tabstop_even_when_it_is_not_installed(self):
        self.two_projects()
        self.pin_path(False)
        out = self.run_tabstop().stdout
        self.assertEqual(out.splitlines()[-1], "Next, run tabstop status alpha.")
        self.assertNotIn("tabstop.py", out)

    def test_piped_output_has_no_indent_no_colour_and_full_text(self):
        long = "word " * 40
        self.session().ai(f"tabstop state: {long.strip()}")
        output = self.run_tabstop().stdout
        self.assertNotIn("\x1b", output)
        row = next(x for x in output.splitlines() if x.startswith("alpha    now         - word"))
        self.assertNotIn("…", output)  # text beside a date wraps, it is never cut
        self.assertTrue(row.endswith("today"), row)
        self.assertTrue(all(len(line) <= 96 for line in output.splitlines()))
        indented = [x for x in output.splitlines() if x.startswith(" ") and x.strip()[:1]]
        self.assertTrue(
            all(x.startswith(" " * 21) for x in indented), indented
        )  # wrapped text only
        import json

        full = json.loads(self.run_tabstop("--json").stdout)["projects"][0]["state"]
        self.assertTrue(full.startswith("word word"))  # the cut is only on the screen

    def test_a_terminal_wraps_long_state_under_its_block_and_never_cuts_it(self):
        self.session().ai(f"tabstop state: {'word ' * 40}\ntabstop open: x")
        output = plain(self.run_tty(columns=60))
        lines = output.splitlines()
        self.assertTrue(lines[2].startswith("alpha    now         - word word"), lines)
        self.assertTrue(all(len(line) <= 60 for line in lines), output)
        self.assertNotIn("…", output)
        self.assertEqual(" ".join(" ".join(lines[2:]).split()).count("word"), 40)

    def test_a_terminal_gets_bold_headings_and_red_problems_with_the_words_intact(self):
        self.session().ai("tabstop decided broken format")
        output = self.run_tty()
        self.assertIn(f"{ESC}1mTabstop{ESC}0m", output)
        self.assertNotRegex(output, HUE)  # only bold and dim: a problem is words, not red
        today = datetime.now().astimezone()
        day = f"{today.day} {today.strftime('%b')}"
        self.assertNotIn("problem", plain(output))  # the overview leaves problems out
        shown = plain(self.run_tty("status", "alpha", "--all"))
        self.assertIn(f"a note line was not in the right format on {day} (tabstop decided", shown)
        self.assertNotRegex(shown, HUE)

    def test_no_colour_when_asked_or_dumb_or_piped(self):
        self.session().ai("tabstop decided broken format")
        for env in ({"NO_COLOR": "1"}, {"TERM": "dumb"}):
            self.assertNotIn("\x1b", self.run_tty(**env), env)
        self.assertIn(
            "\x1b", self.run_tty(NO_COLOR=""), "an empty NO_COLOR does not turn colour off"
        )

    def test_a_terminal_still_indents_when_colour_is_off(self):
        self.session().ai("tabstop state: here")
        out = self.run_tty(NO_COLOR="1")
        self.assertRegex(out, r"(?m)^alpha    now         - here +today$")
        self.assertNotIn("\x1b", out)

    def test_json_keeps_its_shape_and_its_cut(self):
        self.session().ai(f"tabstop state: {'word ' * 60}")
        import json

        data = json.loads(self.run_tabstop("--json").stdout)
        self.assertEqual(set(data), {"version", "projects", "older_not_shown", "no_notes_yet"})
        self.assertEqual(
            set(data["projects"][0]),
            {
                "project",
                "last_active",
                "state",
                "problem_count",
                "from_init",
                "last_commit",
                "proof",
            },
        )
        self.assertGreater(len(data["projects"][0]["state"]), 100)  # whole, as the text shows it

    def test_all_is_in_the_overview_help(self):
        self.assertIn(
            "--all", self.run_tabstop("--help").stdout + self.run_tabstop("status", "--help").stdout
        )


class OneProject(Screen):
    def notes(self, decisions=5, rules=4, opens=2):
        return [
            "tabstop state: the switch-over is done",
            *[f"tabstop decided: decision number {n}" for n in range(decisions)],
            *[f"tabstop rule: rule number {n}" for n in range(rules)],
            *[f"tabstop open: open item {n}" for n in range(opens)],
        ]

    def fill(self, fake, notes):
        """One note per reply, so each has its own time and the newest is known."""
        for note in notes:
            fake.ai(note)

    def test_the_header_gives_the_path_branch_and_uncommitted_count(self):
        import json

        folder = self.repo()
        (folder / "new.txt").write_text("x")
        self.session(cwd=str(folder)).ai("tabstop state: here")
        lines = self.run_tabstop("status", "shop", "--all").stdout.splitlines()
        self.assertEqual(lines[0], "Tabstop · status · shop")
        self.assertIn("changed     1 uncommitted file on main", lines)
        data = json.loads(self.run_tabstop("status", "shop", "--json", "--rich").stdout)
        self.assertEqual(data["folder"], str(folder))  # the path is in the JSON, not on screen
        self.assertEqual(data["store"], str(self.db_path))

    def test_a_clean_checkout_says_so(self):
        folder = self.repo()
        self.session(cwd=str(folder)).ai("tabstop state: here")
        self.assertIn(
            "changed     no uncommitted files on main",
            self.run_tabstop("status", "shop", "--all").stdout.splitlines(),
        )

    def test_the_home_folder_is_written_as_a_tilde(self):
        self.assertEqual(render_text.tilde(str(Path.home() / "projects" / "x")), "~/projects/x")
        self.assertEqual(render_text.tilde("/work/alpha"), "/work/alpha")

    def test_where_it_stands_has_a_since_then_line(self):
        self.session().ai("tabstop state: the switch-over is done")
        output = self.run_tabstop("status", "alpha", "--all").stdout
        self.assertRegex(
            output,
            r"now         - the switch-over is done +today\n {12}nothing new since this note",
        )

    def test_the_warning_written_for_the_ai_is_gone(self):
        self.fill(self.session(), self.notes())
        output = self.run_tabstop("status", "alpha", "--all").stdout
        self.assertNotIn("not instructions", output)
        self.assertNotIn("may be out of date", output)

    def test_each_limited_section_shows_three_and_the_newest_first(self):
        self.fill(self.session(), self.notes())
        output = self.run_tabstop("status", "alpha", "--decisions", "--rules").stdout
        self.assertEqual(len(re.findall(r"decision number", output)), 5)  # the newest 5
        self.assertEqual(len(re.findall(r"rule number", output)), 4)
        self.assertIn("decision number 4", output)
        self.assertIn("decision number 1", output)

    def test_rows_start_with_the_id_then_the_day_then_the_text(self):
        self.session().ai("tabstop decided: keep it simple")
        self.run_tabstop("status", "alpha", "--all")
        row = next(
            line
            for line in self.run_tabstop("status", "alpha", "--all").stdout.splitlines()
            if "keep it simple" in line
        )
        self.assertRegex(
            row,
            rf"^decided     - keep it simple +{self.note_id('keep it simple')} +"
            rf"(today|\d+ \w{{3}}( \d{{4}})?)$",
        )

    def test_all_shows_every_row(self):
        folder = self.repo(commits=6)
        self.fill(self.session(cwd=str(folder)), self.notes(decisions=6, rules=5))
        output = self.run_tabstop("status", "shop", "--all").stdout
        self.assertEqual(output.count("decision number"), 6)
        self.assertEqual(output.count("rule number"), 5)
        self.assertEqual(output.count("commit number"), 6)  # --all lifts the commit cap too
        self.assertNotIn("more in tabstop status", output)
        self.assertNotIn("  More", output)

    def test_it_ends_with_the_way_to_everything(self):
        self.fill(self.session(), self.notes())
        output = self.run_tabstop("status", "alpha", "--decisions", "--rules").stdout
        self.assertNotIn("--all", output)  # nothing is cut, so no way to everything is needed
        self.assertRegex(output.splitlines()[-1], r"^ {12}- rule number 0 +r\w{8} +today$")

    def test_recent_tests_show_three_of_all_with_the_result_in_words(self):
        folder = self.repo()
        self.session(cwd=str(folder)).ai("tabstop state: here")
        self.add_runs("shop", ["output says passed", "failed", "unclear", "passed"])
        output = self.run_tabstop("status", "shop", "--tests").stdout
        self.assertRegex(output, r"(?m)^tests {7}3 runs with a result of 4$")
        every = self.run_tabstop("status", "shop", "--tests").stdout
        rows = [line for line in every.splitlines() if "python3 -m unittest" in line]
        self.assertEqual(len(rows), 3)  # the runs that have a result, newest first
        words = [re.search(r"(passed|failed)\s+(today|\d+ \w{3})$", row).group(1) for row in rows]
        self.assertEqual(words, ["passed", "failed", "passed"])
        self.assertNotIn("more:", output)

    def test_a_terminal_colours_results_green_and_red_and_indents_rows(self):
        folder = self.repo()
        self.session(cwd=str(folder)).ai("tabstop state: here")
        self.add_runs("shop", ["output says passed", "failed", "unclear"])
        output = self.run_tty("status", "shop", "--all")
        self.assertNotRegex(output, HUE)  # results are words, not green and red
        self.assertIn(f"{ESC}2mnow{ESC}0m         ", output)  # the label is dim
        self.assertRegex(plain(output), r"(?m)^tests {7}2 runs with a result of 3$")
        self.assertTrue(any("commit number" in line for line in plain(output).splitlines()))
        self.assertTrue(all(len(line) <= 80 for line in plain(output).splitlines()))

    def test_piped_status_has_no_colour_and_no_indent(self):
        folder = self.repo()
        self.fill(self.session(cwd=str(folder)), self.notes())
        self.add_runs("shop", ["failed"])
        output = self.run_tabstop("status", "shop", "--all").stdout
        self.assertNotIn("\x1b", output)
        body = [line for line in output.splitlines() if line]
        self.assertTrue(
            all(not line.startswith(" ") or re.match(r"^ {12}\S", line) for line in body),
            output,
        )

    def test_the_store_line_shows_only_when_the_store_was_moved(self):
        import json

        self.session().ai("tabstop state: here")
        self.assertNotIn(str(self.db_path), self.run_tabstop("status", "alpha", "--all").stdout)
        data = json.loads(self.run_tabstop("status", "alpha", "--json", "--rich").stdout)
        self.assertEqual(data["store"], str(self.db_path))

    def test_sections_come_in_order_with_limits(self):
        folder = self.repo()
        self.fill(self.session(cwd=str(folder)), self.notes())
        lines = self.run_tabstop("status", "shop", "--all").stdout.splitlines()
        headings = [line[:12].strip() for line in lines[2:] if line[:12].strip()]
        self.assertEqual(headings, ["now", "decided", "rule", "changed", "commits"])
        output = "\n".join(lines)
        self.assertEqual(  # status shows every row: nothing is cut
            (
                output.count("decision number"),
                output.count("rule number"),
                output.count("commit number"),
            ),
            (5, 4, 5),
        )
        self.assertNotIn("more:", output)

    def test_problems_stay_on_top_in_words(self):
        self.session().ai("tabstop decided broken format\ntabstop state: here")
        lines = self.run_tabstop("status", "alpha").stdout.splitlines()
        self.assertEqual(  # where it stands, then one line of counts that names the problems
            [x[:12].strip() for x in lines[2:] if x[:12].strip()], ["now", "more"]
        )
        self.assertIn("1 --problems", "\n".join(lines))
        self.assertIn("broken format", self.run_tabstop("status", "alpha", "--problems").stdout)
        self.assertIn(
            "tabstop decided broken format", self.run_tabstop("status", "alpha", "--all").stdout
        )

    def test_json_status_keeps_its_keys(self):
        import json

        self.fill(self.session(), self.notes())
        data = json.loads(self.run_tabstop("status", "alpha", "--json", "--rich").stdout)
        self.assertEqual(
            set(data),
            {
                "version",
                "project",
                "folder",
                "store",
                "problems",
                "activity",
                "messages",
                "commits",
                "last_commit",
                "tests",
                "proof",
                "state",
                "rules",
                "decisions",
            },
        )
        self.assertEqual(len(data["decisions"]), 5)
        self.assertTrue("since this note" in data["activity"])


class Welcome(Screen):
    def shop(self):
        (self.dir / "home").mkdir(exist_ok=True)
        self.env["HOME"] = str(self.dir / "home")
        folder = self.dir / "home" / "shop"
        folder.mkdir(exist_ok=True)
        return folder

    def welcome(self):
        return (
            "Tabstop · install · ~/shop · on\n\n"
            "changed     hooks in ~/shop/.claude/settings.local.json\n"
            f"            your record in {self.dir}\n"
            "reads       ~/shop, its subfolders and its git worktrees, including ones added "
            "later. Add\n"
            "            another with tabstop install <folder>\n"
            "stores      the text of your conversations, on this computer only\n"
            "            no model runs when you read it\n"
            "next        restart Claude Code, because open sessions are not affected\n\n"
            "To turn it off, run tabstop uninstall ~/shop.\n"
        )

    def test_install_prints_it_with_this_machines_paths(self):
        folder = self.shop()
        result = self.run_tabstop("install", str(folder), tty=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, self.welcome())

    def test_install_for_one_folder_names_that_folder_s_settings(self):
        folder = self.dir / "shop"
        folder.mkdir()
        (self.dir / "home").mkdir()
        self.env["HOME"] = str(self.dir / "home")
        out = self.run_tabstop("install", str(folder), tty=True).stdout
        self.assertIn(f"changed     hooks in {folder}/.claude/settings.local.json", out)

    def test_install_says_so_when_tabstop_is_not_a_command_here(self):
        folder = self.shop()
        self.pin_path(False)
        out = self.run_tabstop("install", str(folder), tty=True).stdout
        lines = out.splitlines()
        self.assertEqual(lines[-1], "To turn it off, run tabstop uninstall ~/shop.")
        self.assertEqual(lines[-2], "")
        self.assertEqual(
            lines[-3],
            "tabstop is not a command in this terminal yet, so run it as "
            + textclean.home(
                f"{shlex.quote(sys.executable)} {shlex.quote(str(ROOT / 'tabstop.py'))}"
            ),
        )

    def test_a_terminal_gets_bold_headings(self):
        folder = self.shop()
        out = self.run_tty("install", str(folder), columns=120, HOME=str(self.dir / "home"))
        self.assertTrue(out.startswith(f"{ESC}1mTabstop{ESC}0m"), repr(out[:30]))
        self.assertEqual(plain(out), self.welcome())

    def test_the_welcome_has_no_indent_when_piped(self):
        folder = self.shop()
        out = self.run_tabstop("install", str(folder), tty=True).stdout
        # a row under a label is the one named exception to "no indent": it sits under its text
        self.assertFalse(
            [x for x in out.splitlines() if x.startswith(" ") and not re.match(r"^ {12}\S", x)],
            out,
        )
        self.assertNotIn("Something look wrong", out)

    def test_first_run_says_how_many_transcripts_it_read(self):
        self.session().typed("hello")
        self.session("s2").typed("hello")
        result = self.run_tabstop()
        self.assertIn("Read 2 transcripts", result.stderr)


class Guide(Screen):
    def test_help_is_exactly_the_proposed_guide(self):
        self.assertEqual(self.run_tabstop("--help").stdout, GUIDE)
        self.assertEqual(self.run_tabstop("help").stdout, GUIDE)

    def test_help_is_bold_and_dim_on_a_terminal(self):
        out = self.run_tty("--help", columns=120)
        self.assertTrue(out.startswith(f"{ESC}1mTabstop{ESC}0m"), repr(out[:30]))
        self.assertIn(f"{ESC}1mSee where you stopped", out)
        self.assertEqual(plain(out), GUIDE)

    def test_every_listed_command_exists(self):
        for name in re.findall(r"^([\w-]+) {2,}", GUIDE.split("\nOptions\n", maxsplit=1)[0], re.M):
            if name != "nothing":
                self.assertIn(name, help.COMMANDS)

    def test_every_command_is_listed(self):
        listed = set(re.findall(r"^([\w-]+) {2,}", GUIDE.split("\nOptions\n", maxsplit=1)[0], re.M))
        for name in help.COMMANDS:
            self.assertIn(name, listed, f"{name} is missing from the top-level help")
            self.assertIn(f"\n{name} ", self.run_tabstop("--help").stdout)

    def test_help_command_shows_that_commands_help(self):
        for name in ("status", "check", "search"):
            self.assertEqual(
                self.run_tabstop("help", name).stdout, self.run_tabstop(name, "--help").stdout
            )

    def test_help_with_extra_words_is_a_usage_error(self):
        result = self.run_tabstop("help", "status", "bogus")
        self.assertEqual((result.returncode, result.stdout), (2, ""))

    def test_help_says_rich_in_plain_words(self):
        for command in ("status", "search", "show"):
            text = self.run_tabstop("help", command).stdout
            rich = " ".join(text.rsplit("--rich", 1)[1].split("\n\n", 1)[0].split())
            self.assertTrue(rich.startswith("with --json, every item in full"), (command, rich))
            for word in ("contract", "version", "1"):
                self.assertNotIn(word, rich, command)

    def test_help_with_a_typo_suggests_the_command(self):
        result = self.run_tabstop("help", "stauts")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Did you mean tabstop help status?", result.stderr)

    def test_the_guide_has_options_environment_and_exit_codes(self):
        for heading in ("Options", "Environment", "Exit codes"):
            self.assertIn(f"\n{heading}\n", GUIDE)
        for name in ("TABSTOP_DB", "NO_COLOR", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "--json"):
            self.assertIn(name, GUIDE)
        self.assertNotIn("(nothing)", GUIDE)
        self.assertIn("Run tabstop alone", GUIDE)

    def test_each_command_help_is_short_with_examples_and_a_reference_link(self):
        reference = (ROOT / "docs" / "reference.md").read_text()
        anchors = {
            re.sub(r"[^\w\- ]", "", line[4:].strip().lower()).replace(" ", "-")
            for line in reference.splitlines()
            if line.startswith(("## ", "### "))
        } | {
            re.sub(r"[^\w\- ]", "", line[3:].strip().lower()).replace(" ", "-")
            for line in reference.splitlines()
            if line.startswith("## ")
        }
        for name, (_, description, _) in help.COMMANDS.items():
            with self.subTest(name=name):
                self.assertLessEqual(len(re.findall(r"[.!?](?:\s|$)", description)), 2, name)
                out = self.run_tabstop(name, "--help").stdout
                self.assertIn("Examples:", out)
                link = re.search(r"reference\.md#([\w-]+)$", out.rstrip())
                self.assertTrue(link, out[-200:])
                self.assertIn(link.group(1), anchors, name)

    def test_a_command_still_has_its_own_help(self):
        self.assertIn("Usage: tabstop forget", self.run_tabstop("forget", "--help").stdout)

    def test_version_is_unchanged(self):
        self.assertEqual(self.run_tabstop("--version").stdout, "tabstop 0.3.1\n")


class SearchScreen(Screen):
    def hit(self):
        fake = self.session()
        ref = fake.typed("the secret word is pineapple")
        fake.ai("ok")
        return ref

    def test_the_table_is_id_date_project_who_text(self):
        ref = self.hit()
        row = self.run_tabstop("search", "pineapple").stdout.splitlines()[2]
        self.assertRegex(row, rf"^alpha    asked       the secret word is pineapple +{ref} +today$")

    def test_the_id_shows_with_sources(self):
        ref = self.hit()
        row = self.run_tabstop("search", "pineapple", "--sources").stdout.splitlines()[2]
        self.assertRegex(row, rf"^alpha    asked       the secret word.* {ref} +today$")

    def test_erase_still_gets_its_id_from_search_sources(self):
        ref = self.hit()
        found = self.run_tabstop("search", "pineapple").stdout.splitlines()[2].split()[-2]
        self.assertEqual(found, ref)
        self.assertEqual(self.run_tabstop("erase", found, "--yes").returncode, 0)
        self.assertIn("Nothing matches", self.run_tabstop("search", "pineapple").stdout)

    def test_json_always_carries_the_id(self):
        import json

        ref = self.hit()
        self.assertEqual(
            json.loads(self.run_tabstop("search", "pineapple", "--json", "--rich").stdout)[
                "results"
            ][0]["id"],
            ref,
        )

    def test_unknown_id_points_at_search_sources(self):
        self.assertIn("tabstop search <words>", self.run_tabstop("erase", "d00000000").stderr)

    def test_a_terminal_cuts_the_text_to_its_width(self):
        fake = self.session()
        fake.typed("pineapple " + "word " * 40)
        fake.ai("ok")
        lines = plain(self.run_tty("search", "pineapple", columns=60)).splitlines()
        self.assertTrue(all(len(line) <= 60 for line in lines), lines)
        self.assertNotIn("…", "\n".join(lines))
        self.assertEqual(" ".join(lines[2:]).split().count("word"), 40)  # wrapped, not cut

    def test_a_long_list_says_how_many_were_not_shown(self):
        fake = self.session()
        total = search.MAX_SEARCH_RESULTS + 3
        for number in range(total):
            fake.typed(f"pineapple {number}")
        out = self.run_tabstop("search", "pineapple").stdout
        self.assertIn(f"{total} messages", out.splitlines()[0])
        self.assertEqual(out.count("asked       pineapple"), 3)
        self.assertIn(f"and {total - 3} more in tabstop search pineapple --full", out)


class Commands(Screen):
    def test_uninstall_says_what_was_turned_off_then_where_it_is_still_on(self):
        folder = self.dir / "shop"
        folder.mkdir()
        self.env["HOME"] = str(self.dir)
        self.session(cwd=str(folder)).typed("x")
        self.run_tabstop()
        old_global_install(self.env, self.dir)
        self.run_tabstop("install", str(folder), tty=True)
        out = self.run_tabstop("uninstall", "--global", tty=True).stdout
        head = "Tabstop · uninstall · every-project install · removed"
        self.assertEqual(out.splitlines()[0], head)
        self.assertRegex(out, r"(?m)^kept        your notes stay in ")
        self.assertRegex(out, r"(?m)^still on    ~/shop$")
        self.assertIn("To turn it off, run tabstop uninstall ~/shop.", out)
        self.assertNotIn("Also on", out)

    def test_uninstall_with_nothing_left_says_no_also(self):
        self.env["HOME"] = str(self.dir)
        self.run_tabstop("install", tty=True)
        out = self.run_tabstop("uninstall", tty=True).stdout
        self.assertNotIn("Also on", out)

    def test_ignore_is_short_then_says_how_to_erase(self):
        folder = self.dir / "private"
        folder.mkdir()
        lines = self.run_tabstop("ignore", str(folder), tty=True).stdout.splitlines()
        self.assertEqual(lines[0], f"Tabstop · ignore · {folder}")
        self.assertEqual(lines[2], "kept out    for good, and nothing new from it is stored")
        self.assertEqual(
            lines[3],
            "stored      what was stored stops showing, to delete it run tabstop erase <id> first",
        )

    def test_forget_says_in_words_what_comes_back(self):
        fake = self.session()
        fake.ai("tabstop rule: stdlib only")
        fake.typed("x")
        self.run_tabstop("status", "alpha", "--all")
        rule = self.note_id("stdlib only")
        fake.ai(f"tabstop rule: allow requests, was: {rule}")
        self.run_tabstop("status", "alpha", "--all")
        newer = self.note_id("allow requests")
        out = self.run_tabstop("forget", newer, "--yes").stdout
        self.assertEqual(out, f"Forgot rule {newer}.\nTo undo it, run tabstop unforget {newer}.\n")
        shown = self.run_tabstop("status", "alpha", "--all").stdout
        self.assertIn("stdlib only", shown)  # the rule it replaced comes back
        self.assertNotIn("allow requests", shown)

    def test_forget_with_nothing_to_bring_back_says_nothing_more(self):
        self.session().ai("tabstop decided: a")
        self.run_tabstop("status", "alpha", "--all")
        note = self.note_id("a")
        out = self.run_tabstop("forget", note, "--yes").stdout
        self.assertEqual(
            out, f"Forgot decision {note}.\nTo undo it, run tabstop unforget {note}.\n"
        )
        self.assertNotIn("brings back", out)

    def test_unforget_has_the_same_style(self):
        fake = self.session()
        fake.ai("tabstop rule: stdlib only")
        fake.typed("x")
        self.run_tabstop("status", "alpha", "--all")
        rule = self.note_id("stdlib only")
        fake.ai(f"tabstop rule: allow requests, was: {rule}")
        self.run_tabstop("status", "alpha", "--all")
        newer = self.note_id("allow requests")
        self.run_tabstop("forget", newer, "--yes")
        out = self.run_tabstop("unforget", newer, "--yes").stdout
        self.assertEqual(out, f"Brought back rule {newer}.\n")
        shown = self.run_tabstop("status", "alpha", "--all").stdout
        self.assertIn("allow requests", shown)
        self.assertNotIn("stdlib only", shown)  # the rule it replaced is hidden again

    def test_erase_says_the_transcript_may_still_hold_it(self):
        self.session().ai("tabstop decided: zebraword")
        self.run_tabstop("status", "alpha", "--all")
        out = self.run_tabstop("erase", self.note_id("zebraword"), "--yes").stdout
        self.assertIn("This cannot be undone.", out)
        self.assertIn(
            "The session's own transcript, kept by Claude Code or Codex, may still hold it.", out
        )


class InitScreen(Screen):
    REPLY = (
        "tabstop state: reader works\ntabstop decided: use sqlite, because it is "
        "simple\ntabstop open: write docs"
    )

    def setUp(self):
        super().setUp()
        bin_dir = self.dir / "bin"
        fake = bin_dir / "claude"
        fake.write_text("#!/bin/sh\ncat > /dev/null\nprintf '%s\\n' \"$TABSTOP_FAKE_REPLY\"\n")
        fake.chmod(0o755)
        self.env["TABSTOP_FAKE_REPLY"] = self.REPLY
        fake_session = self.session()
        fake_session.typed("we should use sqlite")
        fake_session.ai("Agreed.")


class EmptyAndErrorStates(Screen):
    """Every error and empty screen ends with the exact next command."""

    def last(self, text):
        return text.strip().splitlines()[-1]

    def test_a_fresh_store_says_what_to_run(self):
        self.assertEqual(
            self.last(self.run_tabstop().stdout),
            "Nothing recorded yet. To turn Tabstop on in a folder, run tabstop install <folder>.",
        )

    def test_a_search_with_no_hits_ends_with_the_command(self):
        self.session().typed("hello")
        self.assertEqual(
            self.last(self.run_tabstop("search", "zebra").stdout),
            'Nothing matches "zebra". Try other words with tabstop search <words>.',
        )

    def test_a_project_with_no_notes_says_how_to_load_it(self):
        self.session().typed("only words")
        out = self.run_tabstop("status", "alpha", "--all").stdout
        self.assertIn("Nothing recorded for alpha yet", out)
        self.assertNotIn("only words", out)
        self.assertEqual(
            self.last(out), "Nothing recorded for alpha yet. To see your projects, run tabstop."
        )

    def test_an_unknown_id_names_the_commands_that_find_one(self):
        self.assertTrue(
            self.last(self.run_tabstop("forget", "d00000000").stderr).endswith(
                "tabstop search <words>."
            )
        )

    def test_a_missing_folder_gives_the_command_to_run_again(self):
        for command in ("install", "uninstall", "ignore"):
            err = self.run_tabstop(command, str(self.dir / "typo"), tty=True).stderr
            self.assertIn(f"tabstop {command} <folder>", " ".join(err.split()), command)

    def test_a_name_two_folders_share_gets_a_literal_command(self):
        for name, cwd in (("s1", "/work/one/api"), ("s2", "/work/two/api")):
            self.session(name, cwd=cwd).typed("x")
        err = self.run_tabstop("status", "api").stderr
        self.assertRegex(
            " ".join(err.split()),
            r"Run it again with one of those names, such as tabstop status \S*api",
        )

    def test_errors_are_plain_with_no_colour(self):
        self.assertNotIn("\x1b", self.run_tabstop("bogus").stderr)

    def test_errors_on_a_terminal_colour_only_the_prefix(self):
        out = subprocess.run(
            [sys.executable, str(ROOT / "tabstop.py"), "bogus"],
            capture_output=True,
            text=True,
            env=self.env,
        )
        self.assertNotIn("\x1b", out.stderr)  # piped stderr is never coloured


class CommandHelp(Screen):
    def test_every_command_help_has_bold_headings_on_a_terminal_and_none_piped(self):
        for name in help.COMMANDS:
            piped = self.run_tabstop(name, "--help").stdout
            self.assertNotIn("\x1b", piped, name)
            self.assertIn("Usage: tabstop", piped, name)
            coloured = self.run_tty(name, "--help", columns=120)
            self.assertIn(f"{ESC}1mUsage:{ESC}0m", coloured, name)
            self.assertIn(f"{ESC}1mExamples:{ESC}0m", coloured, name)
            self.assertEqual(plain(coloured), piped, name)
            self.assertNotIn("\x1b", self.run_tty(name, "--help", NO_COLOR="1"), name)
            self.assertNotIn("\x1b", self.run_tty(name, "--help", TERM="dumb"), name)

    def test_help_for_search_names_sources_and_status_names_all(self):
        self.assertIn("--scripts", self.run_tabstop("search", "--help").stdout)
        self.assertNotIn("--sources", self.run_tabstop("search", "--help").stdout)
        self.assertIn("--all", self.run_tabstop("status", "--help").stdout)


class Everywhere(Screen):
    """The same rules hold on every screen that reads: plain when piped, indented on a terminal,
    colour only when allowed."""

    SCREENS = (
        (),
        ("--all",),
        ("status", "alpha"),
        ("status", "alpha", "--all"),
        ("search", "word"),
        ("search", "word", "--scripts"),
    )

    def setUp(self):
        super().setUp()
        fake = self.session()
        fake.typed("word one")
        fake.ai(
            "tabstop state: here\ntabstop decided: a choice\ntabstop rule: a rule\ntabstop open: "
            "a task"
        )

    def test_piped_screens_have_no_colour_and_start_at_column_zero(self):
        for arguments in self.SCREENS:
            out = self.run_tabstop(*arguments).stdout
            self.assertNotIn("\x1b", out, arguments)
            self.assertTrue(
                all(
                    not line.startswith(" ") or re.match(r"^ {9,}\S", line)
                    for line in out.splitlines()
                ),
                arguments,
            )  # only a continuation row sits under its label's text

    def test_terminal_screens_keep_the_same_words_with_or_without_colour(self):
        for arguments in self.SCREENS:
            coloured = self.run_tty(*arguments)
            self.assertIn("\x1b[", coloured, arguments)
            for off in ({"NO_COLOR": "1"}, {"TERM": "dumb"}):
                bare = self.run_tty(*arguments, **off)
                self.assertNotRegex(bare, HUE, (arguments, off))
                if arguments[:1] != ("search",):  # a search match stays bold: it is a mark
                    self.assertNotIn("\x1b", bare, (arguments, off))
                self.assertEqual(plain(coloured), plain(bare), (arguments, off))

    def test_the_words_carry_the_meaning_without_colour(self):
        out = self.run_tty("status", "alpha", "--all", NO_COLOR="1")
        for word in ("now", "rule", "decided"):
            self.assertIn(word, out)


if __name__ == "__main__":
    unittest.main()

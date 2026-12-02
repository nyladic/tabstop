"""Messages and displays a person meets on a first run: the wording each fix pins, exactly."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import re
import sqlite3
import subprocess
import sys
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake import FakeSession
from tabstop.cli.commands.folders import settle
from tabstop.store import connection, scope
from test_agents import Agents
from test_cli import RECENT, ROOT, CliTest
from test_output import Screen


def history(root, name, cwd):
    """A session in the folder Claude Code names after the working folder."""
    folder = re.sub(r"[^A-Za-z0-9]", "-", cwd)
    return FakeSession(root, name, cwd=cwd, folder=folder, at=RECENT)


ON = "{} is on, nothing recorded yet. Notes appear after your next AI session there.\n"


class Installed(CliTest):
    """A folder turned on that has had no session yet."""

    seeded = False

    def setUp(self):
        super().setUp()
        self.blog = self.dir / "blog"
        self.blog.mkdir()
        self.assertEqual(self.run_tabstop("install", str(self.blog), tty=True).returncode, 0)

    def test_status_says_it_is_on_and_exits_0(self):
        out = self.run_tabstop("status", "blog")
        self.assertEqual((out.returncode, out.stdout, out.stderr), (0, ON.format("blog"), ""))

    def test_check_says_it_is_on_and_exits_0(self):
        out = self.run_tabstop("check", "blog")
        self.assertEqual((out.returncode, out.stdout, out.stderr), (0, ON.format("blog"), ""))

    def test_check_json_is_an_empty_proof_and_exits_0(self):
        out = self.run_tabstop("check", "blog", "--json")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout)["project"], "blog")

    def test_agents_json_is_the_normal_empty_object(self):
        out = self.run_tabstop("agents", "blog", "--json")
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        data = json.loads(out.stdout)
        self.assertEqual((data["version"], data["agents"]), (1, []))

    def test_an_unknown_id_stays_an_error_even_when_a_folder_has_that_name(self):
        out = self.run_tabstop("agents", "--id", "blog")
        self.assertEqual(out.returncode, 2)
        self.assertIn("No project or agent matches blog", out.stderr)

    def test_two_empty_folders_with_one_name_are_ambiguous(self):
        other = self.dir / "other" / "blog"
        other.mkdir(parents=True)
        self.assertEqual(self.run_tabstop("install", str(other), tty=True).returncode, 0)
        both = f"2 folders are named blog ({self.blog}, {other})"
        for command, code in (("status", 2), ("check", 2), ("agents", 2)):
            out = self.run_tabstop(command, "blog")
            self.assertEqual(out.returncode, code, command)
            self.assertIn(both, " ".join(out.stderr.split()), command)
            self.assertEqual(out.stdout, "", command)
        self.assertEqual(self.run_tabstop("status", str(other)).stdout, ON.format("blog"))

    def test_a_path_with_capitals_is_matched_as_written(self):
        big = self.dir / "Big"
        big.mkdir()
        self.assertEqual(self.run_tabstop("install", str(big), tty=True).returncode, 0)
        for word in (str(big), "big", "Big"):
            out = self.run_tabstop("status", word)
            self.assertEqual((out.returncode, out.stdout), (0, ON.format("Big")), word)
        self.assertEqual(self.run_tabstop("status", str(big).lower()).returncode, 2)

    def test_agents_says_no_runs_are_recorded_and_exits_0(self):
        out = self.run_tabstop("agents", "blog")
        text = "blog is on. No agent runs are recorded for blog yet.\n"
        self.assertEqual((out.returncode, out.stdout, out.stderr), (0, text, ""))

    def test_a_folder_with_no_notes_is_named_as_this_folder_not_by_its_id(self):
        # Found in the 0.3.0 hand test. Status in a new folder printed the internal project ID.
        way = "To see your projects, run tabstop."
        plain = self.dir / "plain"
        plain.mkdir()
        subprocess.run(["git", "init", "-q", str(plain)], check=True)
        for command in ("status", "check"):
            out = self.run_tabstop(command, cwd=plain)
            self.assertEqual(out.returncode, 2, command)
            self.assertEqual(
                out.stderr,
                f"Tabstop has no notes or messages for this folder yet. {way}\n",
                command,
            )

    def test_an_unknown_name_keeps_the_not_found_errors_and_the_way_on(self):
        way = "To see your projects, run tabstop."
        out = self.run_tabstop("status", "ghost")
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stderr, f"Tabstop has no notes or messages for ghost yet. {way}\n")
        out = self.run_tabstop("check", "ghost")
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stderr, f"Tabstop has no notes or messages for ghost yet. {way}\n")
        out = self.run_tabstop("agents", "ghost")
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stderr, f"No project or agent matches ghost. {way}\n")

    def test_the_overview_says_nothing_is_recorded_not_to_turn_it_on(self):
        out = self.run_tabstop()
        self.assertEqual(
            out.stdout,
            "Nothing recorded yet. Notes appear after your first AI session in an "
            "installed folder (see tabstop folders).\n",
        )

    def test_a_read_that_finds_nothing_prints_no_first_run_lines(self):
        for command in ("", "agents"):
            out = self.run_tabstop(*([command] if command else []))
            self.assertEqual(out.stderr, "", command)

    def test_a_read_that_finds_a_session_still_says_so(self):
        history(self.root, "s1", str(self.blog)).ai("tabstop state: here")
        err = self.run_tabstop("status", "blog").stderr
        self.assertEqual(
            err,
            "Reading your Claude Code transcripts on this computer for the first time.\n"
            "Read 1 transcript.\n",
        )


class Off(CliTest):
    seeded = False

    def test_an_empty_store_with_no_history_offers_install_at_once(self):
        out = self.run_tabstop()
        self.assertEqual(
            out.stdout,
            "Tabstop is off, so it has read nothing.\n"
            f"No Claude Code history found in {self.root}. To turn it on for a project, run "
            "tabstop install <folder>. To read Codex sessions too, run tabstop install --codex.\n",
        )

    def test_off_with_notes_kept_does_not_say_it_has_read_nothing(self):
        blog = self.dir / "blog"
        blog.mkdir()
        self.run_tabstop("install", str(blog), tty=True)
        history(self.root, "s1", str(blog)).ai("tabstop state: here")
        self.run_tabstop("status", "blog")
        self.assertEqual(self.run_tabstop("uninstall", str(blog), tty=True).returncode, 0)
        want = (
            "Tabstop is off here. Your earlier notes are kept. To turn it on again, run "
            "tabstop install <folder>."
        )
        out = self.run_tabstop()
        self.assertEqual(out.stdout, want + "\n")
        out = self.run_tabstop("check")
        self.assertEqual(out.returncode, 2)
        self.assertEqual(
            " ".join(out.stderr.split()),
            "Tabstop is off here. Your earlier notes are kept. To turn it on again, run "
            "tabstop install <folder>.",
        )

    def test_the_off_json_says_whether_notes_are_kept(self):
        self.assertFalse(json.loads(self.run_tabstop("--json").stdout)["notes_kept"])
        blog = self.dir / "blog"
        blog.mkdir()
        self.run_tabstop("install", str(blog), tty=True)
        history(self.root, "s1", str(blog)).ai("tabstop state: here")
        self.run_tabstop("status", "blog")
        self.run_tabstop("uninstall", str(blog), tty=True)
        data = json.loads(self.run_tabstop("--json").stdout)
        self.assertEqual((data["off"], data["notes_kept"]), (True, True))

    def test_a_refusal_puts_the_command_on_its_own_unwrapped_line(self):
        word = "x" * 120
        out = self.run_tabstop("forget", word, tty=False)
        self.assertEqual(out.returncode, 2)
        lines = out.stderr.splitlines()
        self.assertEqual(lines[-2:], ["Run this in your own terminal.", f"  tabstop forget {word}"])


class NewerStore(CliTest):
    seeded = False

    def newer(self):
        self.run_tabstop()
        db = sqlite3.connect(self.db_path)
        db.execute("PRAGMA user_version = 99")
        db.close()

    def test_the_error_names_the_schemas_and_puts_the_path_on_its_own_line(self):
        self.newer()
        out = self.run_tabstop("status")
        self.assertEqual(out.returncode, 2)
        lines = out.stderr.splitlines()
        self.assertNotIn("tabstop:", lines)
        self.assertEqual(lines[-1], str(self.db_path))
        said = " ".join(" ".join(lines[:-1]).split())
        self.assertEqual(
            said,
            "This store is from a newer Tabstop (schema 99, and this one reads 14). "
            "Install the matching Tabstop, or move this file aside to start a new store.",
        )

    def test_check_and_agents_keep_exit_2(self):
        self.newer()
        for command in ("check", "agents"):
            self.assertEqual(self.run_tabstop(command).returncode, 2, command)

    def test_the_session_hook_does_not_send_the_user_to_a_failing_command(self):
        self.newer()
        out = subprocess.run(
            [sys.executable, str(ROOT / "tabstop.py"), "hook"],
            input=json.dumps({"session_id": "s1", "cwd": str(self.dir), "source": "startup"}),
            env=self.env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        said = json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(
            said,
            "Tabstop could not load this project's notes. Run tabstop in a terminal to see why.",
        )


class Problems(Screen):
    def reply(self, text="tabstop decided: a thing\n\nclosing words after the note"):
        self.session().ai(text)

    def test_a_note_not_at_the_end_is_named_in_words_with_its_day(self):
        self.reply()
        self.assertNotIn("problem", self.run_tabstop().stdout)  # the overview leaves problems out
        out = " ".join(self.run_tabstop("status", "alpha", "--all").stdout.split())
        self.assertRegex(
            out,
            r"Problems 1\. a note was not at the end of a reply on \d{1,2} \w{3} "
            r"\(tabstop decided: a thing\)\.$",
        )

    def test_the_status_page_does_not_point_at_itself(self):
        self.reply()
        out = self.run_tabstop("status", "alpha", "--all").stdout
        self.assertRegex(
            out,
            r"(?m)^Problems\n1\. a note was not at the end of a reply on \d{1,2} \w{3} "
            r"\(tabstop decided: a thing\)\.$",
        )
        self.assertNotIn("see tabstop status", out)

    def test_a_cut_detail_ends_with_an_ellipsis(self):
        self.reply(
            "tabstop decided: " + "word " * 500 + "\n\nclosing words"
        )  # over 2,000 characters
        out = self.run_tabstop("status", "alpha", "--all").stdout
        self.assertRegex(out, r"…\)\n\Z")


class Spans(Agents):
    def long_run(self, **fields):
        """A run resumed 40 hours after its first turn: one minute of work on each side."""
        run = self.agent(
            self.main(),
            "long",
            [("say", "x")],
            result_kind="async_launched",
            finished=True,
            **fields,
        )
        run.sub.step = timedelta(hours=40)
        run.sub.typed("go on", origin=None)
        run.sub.step = timedelta(minutes=1)
        run.sub.ai("x")
        return run

    def test_a_run_resumed_days_later_shows_its_active_time(self):
        row = self.line(self.long_run())
        self.assertRegex(row, r"ran 2 min$")
        self.assertNotIn("started", row)

    def test_the_detail_names_the_span_too(self):
        run = self.long_run()
        shown = self.agents(run.id).stdout
        self.assertRegex(shown, r"(?m)^ran +.* to .* · active 2 min over 40 h 02 min$")

    def test_a_short_run_labels_its_duration(self):
        run = self.agent(self.main(), "short", [("say", "x")] * 2)
        self.assertRegex(self.line(run), r"ran \d+ (s|min)$")

    def test_a_quiet_run_labels_its_last_activity(self):
        run = self.agent(self.main(), result_kind=None, finished=False)
        self.assertRegex(self.line(run), r"active \d\d:\d\d$")


ENTRY = {
    "tool": "codex",
    "state": "done",
    "duration_ms": 300_000,
    "started_at": "2026-11-15T10:00:00Z",
    "ended_at": "2026-11-15T10:05:00Z",
    "last_active_at": "2026-11-18T10:00:00Z",
}


class Latest(unittest.TestCase):
    def test_activity_after_the_result_is_the_last_active_day(self):
        from tabstop.render import agents

        facts = agents.facts_of(ENTRY)
        self.assertRegex(facts, r"^started 15 Nov( \d{4})? · last active 18 Nov( \d{4})?$")

    def test_a_result_after_the_last_activity_is_the_later_time(self):
        from tabstop.render import agents

        entry = {
            **ENTRY,
            "ended_at": "2026-11-20T10:00:00Z",
            "last_active_at": "2026-11-15T11:00:00Z",
        }
        self.assertRegex(agents.facts_of(entry), r"last active 20 Nov")

    def test_a_close_pair_is_still_a_duration(self):
        from tabstop.render import agents

        entry = {**ENTRY, "last_active_at": "2026-11-15T10:06:00Z"}
        self.assertEqual(agents.facts_of(entry), "ran 5 min")


class Cut(unittest.TestCase):
    def detail(self, size, above=False):
        from tabstop.core import notes

        lead = "tabstop decided: " if above else "tabstop decided broken "
        line = lead + "x" * (size - len(lead))
        text = f"{line}\n\ntrailing words" if above else line
        found = notes.parse_reply(text, "r1")[1]
        self.assertEqual(len(found), 1, found)
        return line, found[0].detail

    def test_1999_and_2000_characters_are_kept_whole(self):
        for size in (1999, 2000):
            line, detail = self.detail(size)
            self.assertEqual(detail, line)

    def test_a_longer_line_says_it_was_cut(self):
        for above in (False, True):
            line, detail = self.detail(2001, above)
            self.assertEqual((len(detail), detail[-1]), (2000, "…"))
            self.assertEqual(detail[:-1], line[:1999])


class Names(CliTest):
    """One name, several folders: recorded and empty ones are weighed together."""

    seeded = False

    def setUp(self):
        super().setUp()
        self.a, self.b = self.dir / "a" / "blog", self.dir / "b" / "blog"
        for folder in (self.a, self.b):
            folder.mkdir(parents=True)
            self.assertEqual(self.run_tabstop("install", str(folder), tty=True).returncode, 0)
        subprocess.run(["git", "init", "-q", str(self.a)], check=True)  # /tmp has no project else
        history(self.root, "s1", str(self.a)).ai("tabstop state: stopped here")

    def test_a_recorded_and_an_empty_folder_with_one_name_are_ambiguous(self):
        for command, code in (("status", 2), ("check", 2), ("agents", 2)):
            out = self.run_tabstop(command, "blog")
            self.assertEqual(out.returncode, code, command)
            self.assertIn(
                f"2 folders are named blog ({self.a}, {self.b})", " ".join(out.stderr.split())
            )
            self.assertEqual(out.stdout, "", command)

    def test_an_empty_folder_turned_on_after_the_read_is_still_counted(self):
        late = self.dir / "c" / "blog"
        late.mkdir(parents=True)
        self.run_tabstop("status", str(self.a))  # reads the session
        self.assertEqual(self.run_tabstop("install", str(late), tty=True).returncode, 0)
        for command, code in (("status", 2), ("check", 2), ("agents", 2)):
            out = self.run_tabstop(command, "blog")
            self.assertEqual(out.returncode, code, command)
            self.assertIn(str(late), " ".join(out.stderr.split()), command)
            self.assertIn("3 folders are named blog", " ".join(out.stderr.split()), command)

    def test_an_exact_path_wins_over_the_shared_name(self):
        recorded = self.run_tabstop("status", str(self.a))
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        self.assertIn("stopped here", recorded.stdout)
        self.assertEqual(self.run_tabstop("status", str(self.b)).stdout, ON.format("blog"))
        self.assertEqual(self.run_tabstop("check", str(self.b)).stdout, ON.format("blog"))
        self.assertEqual(self.run_tabstop("check", str(self.a)).returncode, 0)


class IdCollision(Agents):
    def test_a_folder_that_is_on_wins_over_an_agent_id_of_the_same_name(self):
        run = self.agent(self.main(), "split it", [("say", "x")])
        folder = self.dir / run.id
        folder.mkdir()
        self.assertEqual(self.run_tabstop("install", str(folder), tty=True).returncode, 0)
        out = self.run_tabstop("agents", run.id)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(
            out.stdout, f"{run.id} is on. No agent runs are recorded for {run.id} yet.\n"
        )
        found = self.run_tabstop("agents", "--id", run.id)
        self.assertIn(run.id, found.stdout)


class Candidates(CliTest):
    """The refusal lists every folder a name can mean: recorded roots and installed folders."""

    seeded = False

    def folder(self, parent, recorded):
        path = self.dir / parent / "blog"
        path.mkdir(parents=True)
        if recorded:
            subprocess.run(["git", "init", "-q", str(path)], check=True)  # /tmp has no project else
        self.assertEqual(self.run_tabstop("install", str(path), tty=True).returncode, 0)
        if recorded:
            history(self.root, f"s-{parent}", str(path)).ai(f"tabstop state: {parent} stopped")
        return path

    def test_agents_takes_an_exact_path_over_the_shared_name(self):
        recorded, empty = self.folder("a", True), self.folder("b", False)
        self.folder("c", False)
        self.run_tabstop("status", str(recorded))  # reads the session
        out = self.run_tabstop("agents", str(empty))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout, "blog is on. No agent runs are recorded for blog yet.\n")
        found = self.run_tabstop("agents", str(recorded))
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertNotIn("folders are named", found.stderr)


class Settle(CliTest):
    """What status, check and agents all ask: one project, an empty folder, or every folder."""

    seeded = False

    def setUp(self):
        super().setUp()
        self.db = connection.connect(self.db_path)
        self.addCleanup(self.db.close)

    def on(self, *names):
        paths = []
        for name in names:
            path = self.dir / name / "blog"
            path.mkdir(parents=True)
            self.db.execute("BEGIN IMMEDIATE")
            scope.add_scope(self.db, str(path))
            self.db.execute("COMMIT")
            paths.append(str(path))
        return paths

    def test_two_recorded_roots_and_an_empty_folder_are_all_listed(self):
        (empty,) = self.on("c")
        roots = {"p1": "/x/a/blog", "p2": "/x/b/blog"}
        got = settle(self.db, roots, "blog", "")
        self.assertEqual(got, ("", None, sorted(["/x/a/blog", "/x/b/blog", empty])))

    def test_one_recorded_root_and_two_empty_folders_are_all_listed(self):
        first, second = self.on("b", "c")
        got = settle(self.db, {"p1": "/x/a/blog"}, "blog", "")
        self.assertEqual(got, ("", None, sorted(["/x/a/blog", first, second])))

    def test_recorded_roots_alone_are_left_to_the_name_lookup(self):
        roots = {"p1": "/x/a/blog", "p2": "/x/b/blog"}
        self.assertEqual(settle(self.db, roots, "blog", ""), ("", None, []))

    def test_an_exact_recorded_path_wins(self):
        (empty,) = self.on("c")
        roots = {"p1": "/x/a/blog", "p2": "/x/b/blog"}
        self.assertEqual(settle(self.db, roots, "/x/b/blog", ""), ("p2", None, []))
        self.assertEqual(settle(self.db, roots, empty, "")[1]["folder"], empty)

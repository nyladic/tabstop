"""Design v2: the exact text of every command, from the approved mockups and the consistency rules.

The spec is ~/Documents/launch/redesign-spec.md; each test name is in its acceptance table. The
layout helpers in v2kit state the columns once, so a test reads as the screen a person sees."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import pty
import re
import shlex
import subprocess
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from globalkit import old_global_install
from tabstop.cli import help
from tabstop.core import textclean
from tabstop.store import connection
from test_cli import RECENT, ROOT
from test_output import drain_terminal
from test_proof import KEYS, iso_z
from v2kit import (
    BOLD,
    COLOUR,
    ESCAPE,
    FAILED,
    RESET,
    UNTESTED_1,
    UNTESTED_10,
    YELLOW,
    World,
    blocks,
    day_word,
    head,
    header,
    line,
    plain,
    row,
    rows,
    wrap,
)

TODAY = "today"
PROOF_KEYS = (KEYS - {"version", "project"}) | {"failed"}


def clocked(text: str) -> str:
    """A status page with the clock times replaced, since a run's time is the clock's."""
    return re.sub(r"\b\d\d:\d\d\b", "HH:MM", text)


class Fake:
    """A stand-in `claude` on PATH, for the commands that use a model."""

    def fake_claude(self, reply="", code=0):
        bin_dir = self.dir / "claude-bin"
        bin_dir.mkdir(exist_ok=True)
        script = bin_dir / "claude"
        script.write_text(
            f"#!/bin/sh\ncat > '{self.dir}/seen.txt'\nprintf '%s\\n' \"$FAKE_REPLY\"\nexit {code}\n"
        )
        script.chmod(0o755)
        self.env.update(PATH=f"{bin_dir}:{self.env['PATH']}", FAKE_REPLY=reply)


class Overview(World):
    def overview(self, name_width=9, extra=(), count=6, width=96):
        d, nw = TODAY, name_width
        width = max(min(width, 96), 40)

        def r(name, label, text, date_=""):
            return row(name, label, text, date_=date_, width=width, name_width=nw)

        def flat(*groups):
            return [x for g in groups for x in g]

        groups = [
            flat(
                r("web", "now", "- layout helpers renamed", d),
                r(None, "!", UNTESTED_10),
            ),
            flat(
                r("api", "now", "- rate limiting half done, tests failing", d),
                r(None, "!", self.sentence_failed()),
            ),
            flat(
                r("ledger", "stopped at", "nothing noted yet", d),
                r(None, "!", UNTESTED_1),
            ),
            flat(
                r("notes", "now", "- talk outline tidied", d),
            ),
            flat(
                r("blog", "now", "- database chosen, migration next", d),
            ),
            flat(
                r("shop", "now", "- delivery fee added to the total", d),
                r(None, "tests", self.sentence_passed()),
            ),
        ]
        groups += [list(group) for group in extra]
        top = head(
            [
                "Tabstop",
                "overview",
                day_word(date.today()),
                f"{count} projects",
                "3 need you",
            ],
            width,
        )
        top[0] = top[0].replace("Tabstop · overview", "Tabstop · overview", 1)
        closing = wrap("Next, run tabstop status web.", width)
        return blocks(top, *groups, closing)

    def test_main_screen_matches_the_mockup(self):
        self.build()
        got = self.out()
        self.assertEqual(got, self.overview())

    def test_terminal_adds_only_bold_and_dim(self):
        self.build()
        got = self.run_tty(columns=100)
        self.assertEqual(plain(got), self.overview())
        self.assertTrue(got.startswith(f"{BOLD}Tabstop{RESET}"), repr(got[:40]))
        self.assertIn("\x1b[2m", got)
        self.assertIn(f"{BOLD}web", got)
        self.assertIsNone(COLOUR.search(got))

    def test_empty_store_is_one_sentence(self):
        self.assertEqual(
            self.out(),
            "Nothing recorded yet. To turn Tabstop on in a folder, run tabstop install <folder>.\n",
        )

    def test_quiet_projects_fold_into_and_n_more(self):
        self.build()
        self.make("quiet", cwd="/work/quiet", at=self.at(70)).typed("hello")
        self.run_tabstop("read")
        got = self.out()
        self.assertEqual(got, self.overview(count=7, extra=[["and 1 more in tabstop --all"]]))

    def test_no_color_and_dumb_terminal_have_no_escapes(self):
        self.build()
        for env in ({"NO_COLOR": "1"}, {"TERM": "dumb"}):
            got = self.run_tty(columns=100, **env)
            self.assertNotIn("\x1b", got, env)
            self.assertEqual(got, self.overview(), env)

    def test_wide_terminal_is_capped_at_96(self):
        self.build()
        got = plain(self.run_tty(columns=200))
        self.assertEqual(got, self.overview())
        self.assertLessEqual(max(len(x) for x in got.splitlines()), 96)

    def test_every_supported_width_matches_the_layout(self):
        self.build()
        for width in (40, 50, 60, 70, 79, 80, 100, 200):
            got = plain(self.run_tty(columns=width))
            shown = max(min(width, 96), 40)
            self.assertEqual(got, self.overview(width=width), width)
            self.assertLessEqual(max(len(x) for x in got.splitlines()), shown, width)
            self.assertEqual(TODAY in got, shown >= 80, width)

    def test_below_the_minimum_width_uses_forty(self):
        self.build()
        self.assertEqual(plain(self.run_tty(columns=30)), self.overview(width=40))

    def test_a_problem_is_a_plain_row_and_does_not_need_you(self):
        self.make("alpha", cwd="/work/alpha").ai(
            "tabstop state: here\ntabstop decided broken format"
        )
        self.run_tabstop("read")
        want = blocks(
            [header("overview", day_word(date.today()), "1 project")],
            [
                *row("alpha", "now", "- here", date_=TODAY),
            ],
            ["Next, run tabstop status alpha."],
        )
        self.assertEqual(self.out(), want)
        self.assertNotIn("!", want.split("\n\n", 1)[1])

    def test_long_project_name_widens_the_name_column(self):
        self.build()
        store = self.make("storefront", cwd="/work/storefront", at=self.at(60))
        store.typed("start")
        store.ai("tabstop state: new theme live")
        self.run_tabstop("read")
        got = self.out()
        want = self.overview(
            name_width=12,
            count=7,
            extra=[[line("storefront", "now", "- new theme live", date_=TODAY, name_width=12)]],
        )
        self.assertIn(
            line("web", "now", "- layout helpers renamed", date_=TODAY, name_width=12), got
        )
        self.assertIn(
            line("storefront", "now", "- new theme live", date_=TODAY, name_width=12), got
        )
        self.assertEqual(got.count("\n\n"), want.count("\n\n"))

    def test_json_keeps_its_keys(self):
        self.build()
        data = json.loads(self.out("--json"))
        self.assertEqual(set(data), {"version", "projects", "older_not_shown", "no_notes_yet"})
        keys = {
            "from_init",
            "last_active",
            "problem_count",
            "project",
            "proof",
            "last_commit",
            "state",
        }
        self.assertTrue(all(set(project) == keys for project in data["projects"]))
        api = next(p for p in data["projects"] if p["project"] == "api")
        self.assertEqual(set(api["proof"]), PROOF_KEYS)
        self.assertEqual(api["proof"]["failed"], ["test_limit"])


class Status(World):
    def status_api(self, width=96):
        width = max(min(width, 96), 40)

        def r(label, text, ident="", date_=""):
            return row(None, label, text, ident, date_, width=width, named=False)

        stopped = [
            *r("now", "- rate limiting half done, tests failing", date_=TODAY),
            *r("", "nothing new since this note"),
        ]
        proof = [
            *r("!", self.sentence_failed()),
            *r("", "1 run, 1 with a result"),
            *r("", "pytest -q", "failed", TODAY),
        ]
        top = head(["Tabstop", "status", "api", "needs you"], width)
        return blocks(top, stopped, proof)

    def test_failing_project_matches_the_mockup(self):
        self.build()
        self.assertEqual(clocked(self.out("status", "api", "--all")), clocked(self.status_api()))

    def test_untested_project_matches_the_mockup(self):
        self.build()
        groups = [
            [
                line(None, "now", "- layout helpers renamed", date_=TODAY, named=False),
                line(None, "", "nothing new since this note", named=False),
            ],
            [line(None, "!", UNTESTED_10, named=False)],
        ]
        self.assertEqual(
            self.out("status", "web", "--all"),
            blocks([header("status", "web", "needs you")], *groups),
        )

    def test_history_rows_show_without_edits_but_the_sentence_does_not(self):
        from test_runs import PYTEST_OK, call, result

        s = self.make("hist", cwd="/work/hist", at=self.at(5))
        s.typed("go")
        s.ai(self.note("state", "history only"))
        call(s, "pytest -q", "h1")
        result(s, "h1", PYTEST_OK)
        self.run_tabstop("read")
        groups = [
            [
                line(None, "now", "- history only", date_=TODAY, named=False),
                line(None, "", "nothing new since this note", named=False),
            ],
            [
                line(None, "tests", "1 run, 1 with a result", named=False),
                line(None, "", "pytest -q", "passed", TODAY, named=False),
            ],
        ]
        self.assertEqual(
            clocked(self.out("status", "hist", "--all")),
            blocks([header("status", "hist")], *groups),
        )

    def test_empty_project_is_one_sentence(self):
        self.build()
        self.make("empty", cwd="/work/empty", at=self.at(5)).typed("hi")
        self.run_tabstop("read")
        self.assertEqual(
            self.out("status", "empty", "--all"),
            "Nothing recorded for empty yet. To see your projects, run tabstop.\n",
        )

    def test_long_test_command_wraps_whole_under_the_command_column(self):
        s = self.make("wide", cwd="/work/wide", at=self.at(5))
        s.typed("go")
        s.ai(self.note("state", "wide project"))
        s.tool_edit("Edit", "/work/wide/w.py")
        command = "pytest -q --maxfail=1 " + " ".join(
            f"tests/test_module_{n}.py::TestClass" for n in range(12)
        )
        from test_runs import PYTEST_OK, result
        from test_runs import call as run_call

        run_call(s, command, "wide1")
        result(s, "wide1", PYTEST_OK)
        self.run_tabstop("read")
        got = self.out("status", "wide", "--tests")
        want = line(None, "", command, "passed", TODAY, named=False)
        self.assertIn(want, got)
        self.assertGreater(len(want.splitlines()), 1)
        self.assertNotIn("…", got)
        self.assertLessEqual(max(len(x) for x in got.splitlines()), 96)

    def test_folder_and_store_lines_are_gone_from_text(self):
        self.build()
        got = self.out("status", "api", "--all")
        self.assertNotIn(str(self.db_path), got)
        self.assertNotIn("/work/api", got)
        self.assertNotRegex(got, r"(?m)^(Folder|Store)\b")

    def test_narrow_terminal_keeps_ids_and_drops_dates(self):
        self.build()
        for width in (40, 60, 80, 100):
            got = plain(self.run_tty("status", "api", "--all", columns=width))
            self.assertEqual(clocked(got), clocked(self.status_api(width)), width)
            self.assertLessEqual(max(len(x) for x in got.splitlines()), width, width)
            self.assertEqual(
                TODAY in got.replace("run today", "").replace("runs today", ""), width >= 80, width
            )
            self.assertIn(self.sentence_failed(), " ".join(got.split()), width)

    def test_commits_sit_in_the_id_column(self):
        folder = self.git_repo("shop2", commits=3)
        s = self.make("g", cwd=str(folder), at=self.at(5))
        s.typed("go")
        s.ai(self.note("state", "git project"))
        self.run_tabstop("read")
        got = self.out("status", "shop2", "--all").splitlines()
        commits = [x for x in got if re.match(r"(commits|\s{12})\s*- commit number", x)]
        self.assertEqual(len(commits), 3, got)
        for found in commits:
            self.assertRegex(
                found,
                r"^(commits {5}| {12})- commit number \d {2,}[0-9a-f]{7} {4,}"
                r"(today|yesterday|\d+ \w{3})$",
            )
            self.assertEqual(len(found), 96)

    def test_commits_past_ten_say_how_many_more_and_the_flag_lists_them(self):
        folder = self.git_repo("shop3", commits=12)
        s = self.make("g3", cwd=str(folder), at=self.at(5))
        s.typed("go")
        s.ai(self.note("state", "git project"))
        self.run_tabstop("read")
        got = self.out("status", "shop3", "--commits")
        self.assertEqual(len(re.findall(r"commit number", got)), 5)
        self.assertIn("and 7 more in tabstop status shop3 --commits", got)
        every = self.out("status", "shop3", "--commits", "--all")
        self.assertEqual(len(re.findall(r"commit number", every)), 12)
        self.assertNotIn("more:", every)

    def test_runs_past_three_say_how_many_more_and_the_flag_lists_them(self):
        from test_runs import PYTEST_OK, call, result

        s = self.make("twice", cwd="/work/twice", at=self.at(5))
        s.typed("go")
        s.ai(self.note("state", "two runs"))
        for name in ("t1", "t2", "t3", "t4"):
            call(s, "pytest -q", name)
            result(s, name, PYTEST_OK)
        self.run_tabstop("read")
        got = self.out("status", "twice", "--all")
        self.assertRegex(got, r"(?m)^tests {7}4 runs, 4 with a result$")
        every = self.out("status", "twice", "--tests")
        self.assertEqual(every.count("pytest -q"), 4)
        self.assertNotIn("more:", every)

    def test_rules_follow_decided_and_precede_changed(self):
        s = self.make("ordr", cwd="/work/ordr", at=self.at(5))
        s.typed("go")
        s.ai("tabstop state: s\ntabstop decided: t\ntabstop decided: d\ntabstop rule: r")
        self.run_tabstop("read")
        labels = [
            x[:12].strip()
            for x in self.out("status", "ordr", "--all").splitlines()[2:]
            if x[:12].strip()
        ]
        self.assertEqual(labels, ["now", "decided", "rule"])


class Todo(World):
    def lists(self, sources=False):
        d = TODAY if sources else ""

        def item(label, text):
            ref = self.ref(text) if sources else ""
            return line(None, label, "- " + text, ref, d)

        api = [line("api", "!", self.sentence_failed())] + [
            item("to do" if n == 0 else "", t) for n, t in enumerate(reversed(self.API_TODO))
        ]  # newest first
        return [
            api,
            [line("ledger", "!", UNTESTED_1), item("to do", "handle quoted commas")],
            [line("web", "!", UNTESTED_10)],  # nothing to do, but its tests need you
            [
                line(
                    "notes",
                    "to do",
                    "- pick the demo",
                    self.ref("pick the demo") if sources else "",
                    d,
                )
            ],
            [
                line(
                    "blog",
                    "to do",
                    "- " + self.BLOG_TODO[1],
                    self.ref(self.BLOG_TODO[1]) if sources else "",
                    d,
                ),
                item("", self.BLOG_TODO[0]),
            ],
            [
                line("shop", "tests", self.sentence_passed()),
                line(
                    None,
                    "to do",
                    "- add a PDF export",
                    self.ref("add a PDF export") if sources else "",
                    d,
                ),
            ],
        ]


class Check(World):
    def test_untested_edits_need_you(self):
        self.build()
        result = self.run_tabstop("check", "web")
        self.assertEqual(
            result.stdout,
            blocks(
                [header("check", "web", "needs you")], [line(None, "!", UNTESTED_10, named=False)]
            ),
        )
        self.assertEqual(result.returncode, 1)

    def test_failed_tests_need_you(self):
        self.build()
        result = self.run_tabstop("check", "api")
        want = blocks(
            [header("check", "api", "needs you")],
            [line(None, "!", self.sentence_failed(), named=False)],
        )
        self.assertEqual((result.stdout, result.returncode), (want, 1))

    def test_passed_is_ok(self):
        self.build()
        result = self.run_tabstop("check", "shop")
        want = blocks(
            [header("check", "shop", "ok")],
            [line(None, "tests", self.sentence_passed(), named=False)],
        )
        self.assertEqual((result.stdout, result.returncode), (want, 0))

    def test_no_edits_is_one_sentence(self):
        self.build()
        result = self.run_tabstop("check", "notes")
        self.assertEqual(
            result.stdout,
            "No edits recorded for notes, so no test run is needed. "
            "To see it, run tabstop status notes.\n",
        )
        self.assertEqual(result.returncode, 0)

    def test_json_keeps_its_keys(self):
        self.build()
        data = self.data("check", "api")
        self.assertEqual(set(data), PROOF_KEYS | {"version", "project"})


class Fix(World):
    def test_forget_names_the_note_type(self):
        self.build()
        ref = self.ref("no comments in v1, to keep moderation out")
        want = f"Forgot decision {ref}.\nTo undo it, run tabstop unforget {ref}.\n"
        self.assertEqual(self.out("forget", ref, "--yes"), want)

    def test_unforget_has_one_colon_less(self):
        self.build()
        ref = self.ref("no comments in v1, to keep moderation out")
        self.out("forget", ref, "--yes")
        want = f"Brought back decision {ref}.\n"
        self.assertEqual(self.out("unforget", ref, "--yes"), want)

    def test_erase_asks_for_good(self):
        self.build()
        ref = self.ref("no comments in v1, to keep moderation out")
        got = self.out("erase", ref, stdin="n\n", tty=True)
        want = (
            "It also removes message blog-2 and the 5 notes written in it.\n"
            f"Erase decision {ref}, no comments in v1, to keep moderation out, for good? [y/N] "
            "Nothing was changed.\n"
        )
        self.assertEqual(got, want)

    def test_unknown_id_is_an_error_line(self):
        """Guard: already holds on the old code; protects compatibility."""
        self.build()
        result = self.run_tabstop("done", "onosuchid")
        text = result.stderr + result.stdout
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(text[:1].isupper(), repr(text))


class Search(World):
    def message(self):
        """What search shows of the reply: the sentence on the line holding the first match, with
        an ellipsis since the reply goes on."""
        return (
            next(row for row in self.blog_reply if "sqlite" in row.lower()).strip()[:-1] + "\u2026"
        )

    def hit(self, marker=BOLD, width=96, plain_text=False):
        note = line(
            "blog",
            "decided",
            "- use SQLite, not Postgres, because it is one file",
            self.ref("use SQLite, not Postgres, because it is one file"),
            TODAY,
            mark="SQLite",
            marker=marker,
            width=width,
        )
        said = line(
            "blog",
            "answered",
            self.message(),
            "blog-2",
            TODAY,
            mark="SQLite",
            marker=marker,
            width=width,
        )
        top = header("search", '"SQLite"', "all projects", "1 note, 1 message")
        first = self.ref("use SQLite, not Postgres, because it is one file")
        text = blocks([top], [note, said], [f"To read a whole turn, run tabstop show {first}."])
        return plain(text) if plain_text else text

    def test_hit_matches_the_mockup(self):
        self.build()
        got = self.out("search", "SQLite")
        self.assertNotIn("\x1b", got)
        self.assertEqual(got, self.hit(plain_text=True))

    def test_terminal_match_is_yellow_and_bold(self):
        self.build()
        got = self.run_tty("search", "SQLite", columns=120)
        self.assertEqual(plain(got), plain(self.hit()))
        self.assertEqual(got.count(f"{YELLOW}SQLite{RESET}"), 2)
        self.assertIsNone(COLOUR.search(got.replace(YELLOW, "")))

    def test_no_color_match_is_bold_only(self):
        self.build()
        for env in ({"NO_COLOR": "1"}, {"TERM": "dumb"}):
            got = self.run_tty("search", "SQLite", columns=120, **env)
            self.assertEqual(got, self.hit(), env)
            self.assertEqual(set(ESCAPE.findall(got)), {BOLD, RESET})

    def test_empty_no_color_counts_as_unset(self):
        self.build()
        got = self.run_tty("search", "SQLite", columns=120, NO_COLOR="")
        self.assertEqual(got.count(f"{YELLOW}SQLite{RESET}"), 2)

    def test_piped_search_has_no_escape_even_with_no_color_unset(self):
        self.build()
        self.env.pop("NO_COLOR", None)
        self.assertNotIn("\x1b", self.out("search", "SQLite"))
        self.assertEqual(self.out("search", "SQLite"), self.hit(plain_text=True))

    def test_message_overflow_has_its_own_count(self):
        s = self.make("chat", cwd="/work/chat", at=self.at(5))
        for n in range(5):
            s.ai(f"widget talk number {n}")
        self.run_tabstop("read")
        got = plain(self.out("search", "widget")).splitlines()
        self.assertEqual(got[0], header("search", '"widget"', "all projects", "5 messages"))
        self.assertEqual(len([x for x in got if "answered" in x]), 3)
        self.assertIn(" " * 21 + "and 2 more in tabstop search widget --full", got)

    def test_no_hit_is_one_sentence(self):
        self.build()
        self.assertEqual(
            self.out("search", "zzzz"),
            'Nothing matches "zzzz". Try other words with tabstop search <words>.\n',
        )

    def test_overflow_names_the_command(self):
        s = self.make("many", cwd="/work/many", at=self.at(5))
        s.typed("go")
        s.ai("\n".join(f"tabstop decided: gadget number {n}" for n in range(5)))
        self.run_tabstop("read")
        got = plain(self.out("search", "gadget")).splitlines()
        self.assertEqual(got[0], header("search", '"gadget"', "all projects", "5 notes, 1 message"))
        notes = [x for x in got if x[9:21].strip() == "decided"]
        self.assertEqual(len(notes), 3)
        self.assertIn(" " * 21 + "and 2 more in tabstop search gadget --full", got)

    def test_a_long_message_wraps_whole_under_its_column(self):
        self.build()
        out = plain(self.out("search", "SQLite"))
        row = self.find(out.splitlines(), "answered")
        self.assertRegex(row, r"\S {2,}blog-2 {2,}today$")
        self.assertEqual(len(row), 96)

    def test_json_is_unchanged(self):
        """Guard: already holds on the old code; protects compatibility."""
        self.build()
        data = self.data("search", "SQLite")
        self.assertEqual(
            set(data),
            {"version", "query", "range", "more", "results", "words", "dropped", "mode", "notes"},
        )
        self.assertNotIn("\x1b", json.dumps(data))


class Show(World):
    def test_turn_matches_the_mockup(self):
        self.build()
        at = self.local(self.data("show", "blog-1")["at"])
        lines = [line(None, "asked", "which database should the blog use?", named=False)]
        lines += [
            line(None, "answered" if n == 0 else "", t, named=False)
            for n, t in enumerate(self.blog_reply)
        ]
        want = blocks(
            [header("show", "blog", f"today {at:%H:%M}")],
            lines,
            ["To resume it, run this command.", "  claude --resume blog"],
        )
        self.assertEqual(self.out("show", "blog-1"), want)

    def test_unknown_id_is_an_error_line(self):
        """Guard: already holds on the old code; protects compatibility."""
        self.build()
        result = self.run_tabstop("show", "nosuch-9")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((result.stderr + result.stdout)[:1].isupper())

    def test_new_tags_show_as_stored(self):
        s = self.make("n", cwd="/work/newtags", at=self.at(5))
        s.typed("go")
        s.ai("Done.\ntabstop stopped: wrote it\ntabstop decided: test it")
        self.run_tabstop("read")
        got = self.out("show", "n-1")
        self.assertIn(line(None, "", "tabstop stopped: wrote it", named=False), got.splitlines())
        self.assertIn(line(None, "", "tabstop decided: test it", named=False), got.splitlines())


class Report(World):
    def day(self):
        return day_word(date.today())


class Review(World):
    def quiet(self):
        s = self.make("notes", cwd="/work/notes", at=RECENT - timedelta(days=30))
        s.typed("start")
        s.ai(self.note("todo", "pick the demo"))
        self.make("notes2", cwd="/work/notes", at=RECENT).typed("still working")
        self.run_tabstop("read")
        return (RECENT - timedelta(days=30, minutes=-2)).astimezone().date()


class InstallKit(World):
    def folder(self, name="notes", parent="proj"):
        path = self.dir / parent / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def no_global(self):
        """The fixture seeds the every-project scope, which `folders` now reports. These tests
        are about the folders alone."""
        import sqlite3

        db = sqlite3.connect(self.env["TABSTOP_DB"])
        db.execute("DELETE FROM read_scope WHERE path = '*'")
        db.commit()
        db.close()

    def under_home(self, path) -> str:
        """The path as the command under test writes it, its home folder being this test's own."""
        return "~" + str(path)[len(str(self.dir)) :]


class Install(InstallKit):
    def test_folder_matches_the_mockup(self):
        folder = self.folder()
        lines = [
            line(None, "changed", "hooks in ~/proj/notes/.claude/settings.local.json", named=False),
            line(None, "", "your record in ~", named=False),
            *rows(
                None,
                "reads",
                "~/proj/notes, its subfolders and its git worktrees, including ones added later. "
                "Add another with tabstop install <folder>",
                named=False,
            ),
            line(
                None, "stores", "the text of your conversations, on this computer only", named=False
            ),
            line(None, "", "no model runs when you read it", named=False),
            line(
                None,
                "next",
                "restart Claude Code, because open sessions are not affected",
                named=False,
            ),
        ]
        want = blocks(
            [header("install", "~/proj/notes", "on")],
            lines,
            ["To turn it off, run tabstop uninstall ~/proj/notes."],
        )
        self.assertEqual(self.out("install", str(folder), tty=True), want)

    def test_missing_command_says_how_to_run_it(self):
        folder = self.folder()
        self.pin_path(False)
        got = self.out("install", str(folder), tty=True).splitlines()
        full = textclean.home(
            f"{shlex.quote(sys.executable)} {shlex.quote(str(ROOT / 'tabstop.py'))}"
        )
        self.assertEqual(got[-1], "To turn it off, run tabstop uninstall ~/proj/notes.")
        self.assertEqual(got[-2], "")
        self.assertEqual(
            got[-3], f"tabstop is not a command in this terminal yet, so run it as {full}"
        )
        self.assertEqual(sum(full in x for x in got), 1)


class SpacedFolder(InstallKit):
    """A folder with a space shows ~ in every command hint, quoted so the command still runs."""

    def test_install_and_uninstall_hints_keep_the_home_rule(self):
        folder = self.folder("My Project")
        shown = self.out("install", str(folder), tty=True)
        self.assertIn("tabstop uninstall ~/'proj/My Project'", shown)
        self.assertNotIn(str(self.dir), shown)
        self.assertNotIn(str(self.dir), self.out("uninstall", str(folder), tty=True))

    def test_the_every_project_guidance_and_a_retry_keep_the_home_rule(self):
        from globalkit import old_global_install

        folder = self.folder("My Project")
        old_global_install(self.env, self.dir)
        gone = " ".join(self.out("uninstall", str(folder), tty=True).split())
        self.assertIn("tabstop ignore ~/'proj/My Project'.", gone)
        self.assertNotIn(str(self.dir), gone)
        other = folder / ".claude"
        other.mkdir()
        (other / "settings.local.json").write_text('{"outputStyle": "Explanatory"}')
        refused = self.run_tabstop("install", str(folder), "--status-style", tty=True)
        said = refused.stdout + refused.stderr
        self.assertIn("tabstop install ~/'proj/My Project'", " ".join(said.split()))
        self.assertNotIn(str(self.dir), said)


class CommandPath(unittest.TestCase):
    """The folder in a printed command is ~ plus a quoted rest, never the home path itself."""

    def test_a_spaced_folder_is_quoted_below_a_tilde(self):
        from unittest import mock

        from tabstop.cli.commands.install import command_path

        home = "/home/" + "alice"
        with mock.patch.dict("os.environ", {"HOME": home}):
            self.assertEqual(command_path(home + "/My Project"), "~/'My Project'")
            self.assertEqual(command_path(home + "/a/My Project"), "~/'a/My Project'")
            self.assertEqual(command_path(home + "/shop"), "~/shop")
            self.assertEqual(command_path(home), "~")
            self.assertEqual(command_path("/srv/My Project"), "'/srv/My Project'")
            self.assertNotIn(home, command_path(home + "/it's here"))

    def test_another_accounts_folder_is_a_placeholder_not_this_homes_tilde(self):
        from unittest import mock

        from tabstop.cli.commands.install import command_path

        home = "/home/" + "alice"
        other = "/home/" + "bob" + "/shared"
        with mock.patch.dict("os.environ", {"HOME": home}):
            self.assertEqual(command_path(other), "<folder>")
            self.assertEqual(command_path("/Us" + "ers/" + "Ann Lee/x"), "<folder>")
            self.assertEqual(command_path(home + "/shared"), "~/shared")
            self.assertEqual(command_path("/srv/shared"), "/srv/shared")


class Uninstall(InstallKit):
    def uninstalled(self, folder):
        """What uninstall prints, with the every-project notice checked and taken out."""
        paragraphs = self.out("uninstall", str(folder), tty=True).strip("\n").split("\n\n")
        notice = [part for part in paragraphs if "still reads all folders" in part]
        self.assertEqual(
            " ".join(" ".join(notice).split()),
            "Tabstop still reads all folders. To keep this one out, "
            f"run tabstop ignore {self.under_home(folder)}.",
        )
        return "\n\n".join(part for part in paragraphs if part not in notice) + "\n"

    def five(self):
        for name in ("api", "blog", "ledger", "notes", "shop", "web"):
            self.run_tabstop("install", str(self.folder(name)), tty=True)

    def test_other_folders_show_three_then_folders(self):
        self.five()
        lines = [
            line(None, "kept", "your notes stay in ~", named=False),
            line(None, "still on", "~/proj/api", named=False),
            line(None, "", "~/proj/blog", named=False),
            line(None, "", "~/proj/ledger", named=False),
            line(None, "", "and 2 more in tabstop folders", named=False),
        ]
        want = blocks(
            [header("uninstall", "~/proj/notes", "turned off")],
            lines,
            ["To turn it back on, run tabstop install ~/proj/notes."],
        )
        self.assertEqual(self.uninstalled(self.dir / "proj" / "notes"), want)

    def test_the_closing_helper_names_the_real_folder_not_a_placeholder(self):
        self.five()
        out = self.out("uninstall", str(self.folder("shop")), tty=True)
        self.assertEqual(
            out.splitlines()[-1], "To turn it back on, run tabstop install ~/proj/shop."
        )
        self.assertNotIn("<folder>", out)

    def test_every_project_scope_still_on_is_said_before_the_closing_helper(self):
        old_global_install(self.env, self.dir)
        self.five()
        folder = self.folder("shop")
        flat = " ".join(self.out("uninstall", str(folder), tty=True).split())
        say = (
            "Tabstop still reads all folders. To keep this one out, "
            f"run tabstop ignore {self.under_home(folder)}."
        )
        self.assertTrue(
            flat.endswith(f"{say} To turn it back on, run tabstop install ~/proj/shop."), flat
        )

    def test_every_project_scope_still_on_is_said_with_no_other_folder(self):
        old_global_install(self.env, self.dir)
        folder = self.folder()
        self.run_tabstop("install", str(folder), tty=True)
        out = self.out("uninstall", str(folder), tty=True)
        say = (
            "Tabstop still reads all folders. To keep this one out, "
            f"run tabstop ignore {self.under_home(folder)}."
        )
        self.assertTrue(" ".join(out.split()).endswith(say), out)

    def test_no_other_folders_is_one_sentence(self):
        folder = self.folder()
        self.run_tabstop("install", str(folder), tty=True)
        self.assertEqual(
            self.uninstalled(folder), "Turned off for ~/proj/notes. Your notes stay in ~\n"
        )


class Folders(InstallKit):
    def test_lists_installed_folders(self):
        self.no_global()
        for name in ("api", "blog", "ledger", "notes", "shop"):
            self.run_tabstop("install", str(self.folder(name)), tty=True)
        lines = [
            line(n, "hooks", f"~/proj/{n}/.claude/settings.local.json")
            for n in ("api", "blog", "ledger", "notes", "shop")
        ]
        want = blocks(
            [header("folders", "5 installed")],
            lines,
            ["To turn it off, run tabstop uninstall <folder>."],
        )
        self.assertEqual(self.out("folders"), want)

    def test_nothing_installed_is_one_sentence(self):
        self.no_global()
        self.assertEqual(
            self.out("folders"),
            "No folders are on. To turn one on, run tabstop install <folder>.\n",
        )

    def test_json_shape(self):
        folder = self.folder("api")
        self.run_tabstop("install", str(folder), tty=True)
        data = self.data("folders")
        self.assertEqual(data["version"], 1)
        self.assertEqual(
            data["folders"],
            [
                {
                    "project": "api",
                    "folder": self.under_home(folder),
                    "settings": self.under_home(folder / ".claude" / "settings.local.json"),
                    "settings_more": [],
                    "worktrees": [],
                }
            ],
        )

    def test_exit_codes(self):
        self.assertEqual(self.run_tabstop("folders").returncode, 0)
        self.assertEqual(self.run_tabstop("folders", "--nope").returncode, 2)


class Ignore(InstallKit):
    def test_matches_the_mockup(self):
        folder = self.folder("empty")
        lines = [
            line(None, "kept out", "for good, and nothing new from it is stored", named=False),
            *rows(
                None,
                "stored",
                "what was stored stops showing, to delete it run tabstop erase <id> first",
                named=False,
            ),
            line(None, "undo", "none", named=False),
        ]
        self.assertEqual(
            self.out("ignore", str(folder)), blocks([header("ignore", "~/proj/empty")], lines)
        )


class Init(World, Fake):
    REPLY = (
        "tabstop decided: use SQLite, not Postgres, because it is one file\n"
        "tabstop decided: no comments in v1, to keep moderation out\n"
        "tabstop todo: add an RSS feed"
    )

    def project(self):
        s = self.make("alpha", cwd="/work/alpha")
        s.typed("we should use sqlite")
        s.ai("Agreed.")
        self.run_tabstop("read")


class Codex(InstallKit):
    def test_install_matches_the_mockup(self):
        lines = [
            line(None, "home", "~/.codex", named=False),
            *rows(
                None,
                "reads",
                "Codex's session list and, from your chosen projects, their sessions",
                named=False,
            ),
            line(
                None,
                "hooks",
                "none, so sessions are read when you run a tabstop command",
                named=False,
            ),
            line(
                None,
                "not read",
                "tests and file changes, which come from Claude Code sessions only",
                named=False,
            ),
            line(None, "next", "choose projects with tabstop install <folder>", named=False),
        ]
        want = blocks(
            [header("codex", "reading is on")],
            lines,
            ["To turn it off, run tabstop uninstall --codex."],
        )
        self.assertEqual(self.out("install", "--codex", tty=True), want)

    def test_a_folder_and_codex_together_offer_neither_again(self):
        # Found in the 0.3.0 hand test. install --here --codex offered tabstop install --codex
        # and asked to choose projects, both done by that same command.
        folder = self.folder()
        out = self.out("install", str(folder), "--codex", tty=True)
        self.assertIn("reading is on", out)
        # Found in the 0.3.0 hand test. The two screens were printed with no line between them.
        self.assertRegex(out, r"\n\nTabstop · codex · reading is on")
        off = self.out("uninstall", str(folder), "--codex", tty=True)
        self.assertRegex(off, r"\n\nTabstop · codex · reading stopped")
        self.assertNotIn("Read it with tabstop install --codex", out)
        self.assertNotIn("choose projects with", out)

    def test_an_ignored_folder_is_not_turned_on(self):
        # Found in the 0.3.0 hand test. Install said it reads a folder that ignore keeps out.
        folder = self.folder("kept")
        self.assertEqual(self.run_tabstop("ignore", str(folder)).returncode, 0)
        out = self.run_tabstop("install", str(folder), tty=True)
        self.assertEqual(out.returncode, 2)
        self.assertEqual(
            " ".join(out.stderr.split()),
            f"Tabstop keeps {self.under_home(folder)} out, because you ignored it. Ignoring has "
            "no undo, so turn Tabstop on for another folder.",
        )
        self.assertFalse((folder / ".claude" / "settings.local.json").exists())

    def test_a_worktree_of_an_ignored_repository_is_not_turned_on(self):
        # The batch review found that a linked worktree of an ignored repository was turned on,
        # though its project, the repository, is kept out.
        import subprocess

        repo = self.folder("main", parent="repos")
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git[:3], "init", "-q"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "first"], check=True)
        worktree = self.dir / "repos" / "side"
        subprocess.run([*git, "worktree", "add", "-q", str(worktree)], check=True)
        self.assertEqual(self.run_tabstop("ignore", str(repo)).returncode, 0)
        out = self.run_tabstop("install", str(worktree), tty=True)
        self.assertEqual(out.returncode, 2, out.stdout)
        self.assertIn(f"Tabstop keeps {self.under_home(repo)} out", " ".join(out.stderr.split()))
        self.assertFalse((worktree / ".claude" / "settings.local.json").exists())

    def test_uninstall_matches_the_mockup(self):
        self.run_tabstop("install", "--codex", tty=True)
        lines = [
            line(None, "home", "~/.codex", named=False),
            line(None, "kept", "your notes stay in ~", named=False),
        ]
        self.assertEqual(
            self.out("uninstall", "--codex", tty=True),
            blocks([header("codex", "reading stopped")], lines),
        )


class Help(World):
    GROUPS = help.GUIDE

    def expected(self, width=96):
        width = max(min(width, 96), 40)
        intro = help.PITCH
        run = "Run tabstop alone to see every project and where it stands, or tabstop <command>."
        groups = [["Press Tab, see where you stopped.", *wrap(intro, width)], wrap(run, width)]
        for title, entries in self.GROUPS:
            groups.append(
                [*wrap(title, width)]
                + [
                    x
                    for a, b in entries
                    for x in (
                        ([f"{a}  {b}"] if len(a) + 2 + len(b) <= width else [a, *wrap(b, width)])
                        if len(a) > 10
                        else rows(None, a, b, width=width, named=False)
                    )
                ]
            )
        return blocks(head(["Tabstop", "help", "every command"], width), *groups)

    def test_top_level_matches_the_mockup(self):
        self.assertEqual(self.out("--help"), self.expected())

    def test_headings_are_sentence_case_and_nothing_is_indented(self):
        got = self.out("--help").splitlines()
        self.assertFalse([x for x in got if x.startswith(" ")])
        self.assertFalse(
            [
                x
                for x in got
                if re.fullmatch(r"[A-Z][A-Z ,]{4,}.*", x)
                and "_" not in x.split()[0]  # not a variable
            ]
        )

    def test_intro_wraps_at_the_cap(self):
        for width in (40, 60, 70, 80, 100, 200):
            got = plain(self.run_tty("--help", columns=width))
            self.assertEqual(got, self.expected(width), width)
            self.assertLessEqual(max(len(x) for x in got.splitlines()), max(min(width, 96), 40))


class Hooks(World):
    def card(self, cwd="/work/api", on_path=True, **env):
        self.pin_path(on_path)
        self.env.update(env)
        result = self.run_tabstop("hook", stdin=json.dumps({"cwd": cwd}))
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]

    def test_helper_lines_say_tabstop_when_it_is_a_command(self):
        self.build()
        got = self.card()
        self.assertNotIn("tabstop.py", got)
        self.assertNotIn(sys.executable, got)
        self.assertIn("To look something up, run `tabstop search <words>`.", got)

    def test_hook_text_names_the_real_program_when_tabstop_is_not_a_command(self):
        self.build()
        got = self.card(on_path=False)
        real = textclean.home(f"{sys.executable} {ROOT / 'tabstop.py'}")
        self.assertIn(f"To look something up, run `{real} search <words>", got)
        self.assertIn(f"See one with {real} status <name>", got)


class Tags(World):
    def status(self, reply, name="t"):
        s = self.make(name, cwd="/work/tagged", at=self.at(5))
        s.typed("go")
        s.ai(reply)
        self.run_tabstop("read")
        return self.data("status", "tagged")


class Cross(World):
    SCREENS = (
        (),
        ("status", "api", "--all"),
        ("status", "blog", "--all"),
        ("status", "web", "--all"),
        ("todo",),
        ("todo", "--sources"),
        ("check", "web"),
        ("check", "shop"),
        ("search", "SQLite"),
        ("show", "blog-1"),
        ("report", "--no-model"),
        ("--help",),
    )

    def screens(self):
        self.build()
        shown = {args: self.out(*args) for args in self.SCREENS}
        for args, text in shown.items():
            self.assertTrue(text.strip(), f"tabstop {' '.join(args)} printed nothing")
        return shown


class ProofStates(World):
    """Every proof state maps to exactly one sentence, the same on every screen (spec 16.5)."""

    def project(self, name):
        s = self.make(name, cwd=f"/work/{name}", at=self.at(5))
        s.typed("go")
        s.ai("tabstop open: do it")
        return s

    def edit_in(self, s, name, file="f.py"):
        s.tool_edit("Edit", f"/work/{name}/{file}")

    def states(self):
        from test_runs import PYTEST_OK, call, result

        out = {}
        s = self.project("okp")
        self.edit_in(s, "okp")
        out["okp"] = (f"passed after the last edit at {self.run_tests(s)[0]}", "tests")
        s = self.project("stale")
        self.edit_in(s, "stale")
        self.run_tests(s)
        self.edit_in(s, "stale", "g.py")
        out["stale"] = ("tests not run since 1 file changed (g.py)", "!")
        s = self.project("failed")
        self.edit_in(s, "failed")
        out["failed"] = (
            f"tests failed at {self.run_tests(s, ok=False, text=FAILED)[0]} in test_limit",
            "!",
        )
        s = self.project("unrun")
        self.edit_in(s, "unrun")
        out["unrun"] = ("tests not run since 1 file changed (f.py)", "!")
        s = self.project("unclear")
        self.edit_in(s, "unclear")
        call(s, "pytest", "u1")
        result(s, "u1", "no flag, no summary", error=None)
        out["unclear"] = ("tests not run since 1 file changed (f.py)", "!")
        s = self.project("fedit")
        self.run_tests(s, ok=False, text=FAILED)
        self.edit_in(s, "fedit")
        out["fedit"] = ("tests not run since 1 file changed (f.py)", "!")
        self.project("noedit")
        del PYTEST_OK
        self.run_tabstop("read")
        return out

    def test_check_prints_the_one_sentence_for_every_state(self):
        for name, (sentence, label) in self.states().items():
            result = self.run_tabstop("check", name)
            state = "ok" if label == "tests" else "needs you"
            want = blocks(
                [header("check", name, state)], [line(None, label, sentence, named=False)]
            )
            self.assertEqual((result.stdout, result.returncode), (want, int(label == "!")), name)
        self.assertEqual(
            self.out("check", "noedit"),
            "No edits recorded for noedit, so no test run is needed. "
            "To see it, run tabstop status noedit.\n",
        )

    @staticmethod
    def block(text, name):
        for part in text.split("\n\n"):
            if part.splitlines()[0].startswith(name + " "):
                return part.splitlines()
        return []

    def test_the_card_has_a_line_only_for_stale_failed_and_failure_then_edit(self):
        states = self.states()
        advice = {"stale": "", "fedit": "", "failed": " again"}
        for name in states:
            card = self.run_tabstop("hook", stdin=json.dumps({"cwd": f"/work/{name}"}))
            lines = json.loads(card.stdout)["hookSpecificOutput"]["additionalContext"].splitlines()
            bangs = [x for x in lines if x.startswith("! ")]
            if name in advice:
                want = f"! {states[name][0]}. Run the tests{advice[name]} before saying it is done."
                self.assertEqual(bangs, [want], name)
            else:
                self.assertEqual(bangs, [], name)


class FailedNames(World):
    def failing(self, text, command="pytest -q"):
        from tabstop.core.testruns import clock as at_time
        from test_runs import result

        s = self.make("alpha", cwd="/work/alpha")
        s.typed("go")
        self.edit(s)
        uuid = "alpha-run"
        block = {"type": "tool_use", "id": "f1", "name": "Bash", "input": {"command": command}}
        content = [{"type": "text", "text": "running the tests"}, block]
        s._append({"type": "assistant", "message": {"role": "assistant", "content": content}}, uuid)
        shown = at_time(iso_z(s.at))
        result(s, "f1", text, error=True)
        self.run_tabstop("read")
        return shown, uuid

    def failed(self):
        data = self.data("check", "alpha")
        self.assertIn("failed", data)
        return data["failed"]

    def test_multiple_pytest_names_in_order_without_duplicates(self):
        text = (
            "FAILED tests/a.py::test_a\nFAILED tests/a.py::test_b[x-1]\n"
            "FAILED tests/b.py::test_c\nFAILED tests/a.py::test_a\n=== 3 failed in 1s ===\n"
        )
        shown, _ = self.failing(text)
        self.assertEqual(self.failed(), ["test_a", "test_b", "test_c"])
        want = f"tests failed at {shown} in test_a and 2 more"
        self.assertEqual(self.out("check", "alpha").splitlines()[2].split(None, 1)[1], want)

    def test_unittest_names(self):
        text = (
            "FAIL: test_x (m.C.test_x)\nERROR: test_y (m.C.test_y)\n\n"
            "FAILED (failures=1, errors=1)\n"
        )
        self.failing(text, "python3 -m unittest")
        self.assertEqual(self.failed(), ["test_x", "test_y"])

    def test_go_test_names(self):
        self.failing("--- FAIL: TestCart (0.00s)\nFAIL\nFAIL\tshop\t0.01s\n", "go test ./...")
        self.assertEqual(self.failed(), ["TestCart"])

    def test_unknown_names_give_the_sentence_without_names(self):
        shown, _ = self.failing("=== 1 failed, 2 passed in 0.12s ===\n")
        self.assertEqual(self.failed(), [])
        out = self.out("check", "alpha")
        self.assertIn(f"!{' ' * 11}tests failed at {shown}\n", out)

    def test_reading_again_changes_nothing(self):
        self.failing(FAILED)
        before = self.data("check", "alpha")
        self.run_tabstop("read")
        self.run_tabstop("read")
        self.assertEqual(self.data("check", "alpha"), before)
        self.assertEqual(self.failed(), ["test_limit"])
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM test_runs").fetchone()[0], 1)

    def stored(self):
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        self.assertIn("failed_tests", {r[1] for r in db.execute("PRAGMA table_info(test_runs)")})
        return db.execute(
            "SELECT COUNT(*), COALESCE(MAX(failed_tests), '') FROM test_runs"
        ).fetchone()

    def test_erasing_the_run_removes_the_names(self):
        _, uuid = self.failing(FAILED)
        count, names = self.stored()
        self.assertEqual(count, 1)
        self.assertIn("test_limit", names)
        self.assertEqual(self.run_tabstop("erase", uuid, "--yes").returncode, 0)
        self.assertEqual(self.failed(), [])
        self.assertEqual(tuple(self.stored()), (0, ""))


class Migration(World):
    def test_a_fresh_store_is_schema_13_with_failed_tests(self):
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 14)
        self.assertIn("failed_tests", {r[1] for r in db.execute("PRAGMA table_info(test_runs)")})

    def test_a_populated_schema_12_store_keeps_everything_and_backfills_on_reread(self):
        from tabstop.store import reader

        self.build()
        db = connection.connect(self.db_path)
        if "failed_tests" in {r[1] for r in db.execute("PRAGMA table_info(test_runs)")}:
            db.execute("ALTER TABLE test_runs DROP COLUMN failed_tests")
        db.execute("PRAGMA user_version = 12")
        db.commit()
        runs = db.execute("SELECT ref, project, result FROM test_runs ORDER BY ref").fetchall()
        agent_tables = {
            r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE name LIKE '%agent%'")
        }
        notes = db.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
        db.close()
        self.assertGreaterEqual(len(runs), 2)
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 14)
        self.assertIn("failed_tests", {r[1] for r in db.execute("PRAGMA table_info(test_runs)")})
        after = db.execute("SELECT ref, project, result FROM test_runs ORDER BY ref").fetchall()
        self.assertEqual([tuple(r) for r in after], [tuple(r) for r in runs])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM notes").fetchone()[0], notes)
        self.assertEqual(
            {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE name LIKE '%agent%'")},
            agent_tables,
        )
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM test_runs WHERE failed_tests IS NOT NULL").fetchone()[
                0
            ],
            0,
        )
        self.assertEqual(self.data("check", "api")["failed"], [])
        reader.rebuild(db, self.root, force=True)
        db.commit()
        self.assertEqual(self.data("check", "api")["failed"], ["test_limit"])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM test_runs").fetchone()[0], len(runs))


class FoldersMore(InstallKit):
    def install(self, folder):
        self.run_tabstop("install", str(folder), tty=True)

    def test_order_is_install_order_and_duplicates_stay_separate(self):
        self.no_global()
        first, second, third = self.folder("api", "b"), self.folder("api", "a"), self.folder("web")
        for folder in (first, second, third):
            self.install(folder)
        lines = [
            line("api", "hooks", "~/b/api/.claude/settings.local.json"),
            line("api", "hooks", "~/a/api/.claude/settings.local.json"),
            line("web", "hooks", "~/proj/web/.claude/settings.local.json"),
        ]
        want = blocks(
            [header("folders", "3 installed")],
            lines,
            ["To turn it off, run tabstop uninstall <folder>."],
        )
        self.assertEqual(self.out("folders"), want)

    def test_it_reads_only_and_runs_no_model(self):
        import hashlib

        self.install(self.folder("api"))
        bin_dir = self.dir / "sentinel"
        bin_dir.mkdir()
        marker = self.dir / "model-ran"
        script = bin_dir / "claude"
        script.write_text(f"#!/bin/sh\necho ran > '{marker}'\nexit 9\n")
        script.chmod(0o755)
        self.env["PATH"] = f"{bin_dir}:{self.env['PATH']}"
        digest = hashlib.sha256(self.db_path.read_bytes()).hexdigest()
        result = self.run_tabstop("folders")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("Tabstop · folders · 1 installed"), result.stdout)
        self.assertFalse(marker.exists(), "folders invoked the model")
        self.assertEqual(hashlib.sha256(self.db_path.read_bytes()).hexdigest(), digest)

    def test_json_on_an_empty_store(self):
        self.no_global()
        self.assertEqual(self.data("folders"), {"version": 1, "everything": False, "folders": []})

    def test_a_long_path_is_never_wrapped(self):
        folder = self.folder("a-project-folder-with-a-rather-long-name-for-sixty-columns")
        self.install(folder)
        out = plain(self.run_tty("folders", columns=60))
        settings = "settings.local.json"
        line_ = next(x for x in out.splitlines() if settings in x)
        self.assertIn("a-project-folder-with-a-rather-long-name-for-sixty-columns/.claude/", line_)


class TagsMore(World, Fake):
    def project(self, replies):
        for number, text in enumerate(replies):
            self.make(f"t{number}", cwd="/work/tagged", at=self.at(30 - number * 5)).ai(text)
            self.run_tabstop("read")

    def open_texts(self):
        return [n["text"] for n in self.data("status", "tagged")["open"]]

    def test_a_stopped_note_replaces_a_state_note_as_the_current_one(self):
        self.make("t0", cwd="/work/tagged", at=self.at(30)).ai("tabstop state: first")
        self.make("t1", cwd="/work/tagged", at=self.at(20)).ai("tabstop stopped: second")
        self.run_tabstop("read")
        self.assertEqual([n["text"] for n in self.data("status", "tagged")["state"]][-1], "second")

    def test_readme_and_docs_teach_only_the_new_tags(self):
        root = Path(__file__).resolve().parent.parent
        for path in [root / "README.md", *sorted((root / "docs").glob("*.md"))]:
            text = path.read_text()
            self.assertNotIn("tabstop open:", text, path.name)
            self.assertNotIn("tabstop state:", text, path.name)


class NarrowEverywhere(InstallKit):
    def run_tty_both(self, *arguments, columns):
        """The command's stdout and stderr together, on a terminal of a known width."""
        leader, follower = pty.openpty()
        environment = {**self.env, "COLUMNS": str(columns), "TERM": "xterm"}
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "tabstop.py"), *arguments],
            stdin=follower,
            stdout=follower,
            stderr=follower,
            env=environment,
            cwd=self.dir,
            text=True,
        )
        raw = drain_terminal(leader, follower, process)
        os.close(leader)
        process.wait(timeout=60)
        return raw.decode().replace("\r\n", "\n")


class SearchFooter(World, Fake):
    def test_the_footer_names_the_first_displayed_result_a_note(self):
        self.build()
        first = self.ref("use SQLite, not Postgres, because it is one file")
        lines = plain(self.out("search", "SQLite")).splitlines()
        self.assertEqual(lines[-1], f"To read a whole turn, run tabstop show {first}.")
        self.assertNotIn("blog-2", lines[-1])

    def test_the_footer_names_a_message_when_only_messages_match(self):
        self.build()
        lines = plain(self.out("search", "blog")).splitlines()
        self.assertEqual(lines[0], header("search", '"blog"', "all projects", "1 message"))
        self.assertEqual(lines[-1], "To read a whole turn, run tabstop show blog-1.")


class TagLifecycle(World):
    def write(self, name, minutes, text):
        self.make(name, cwd="/work/tagged", at=self.at(minutes)).ai(text)
        self.run_tabstop("read")

    def test_was_replaces_in_both_directions_for_decisions_and_rules(self):
        """Guard: already holds on the old code; protects compatibility."""
        self.write("a", 40, "tabstop decided: use A\ntabstop rule: ask first")
        self.write(
            "b",
            30,
            f"tabstop decided: use B, was: {self.ref('use A')}\n"
            f"tabstop rule: ask always, was: {self.ref('ask first')}",
        )
        data = self.data("status", "tagged")
        self.assertEqual([n["text"] for n in data["decisions"]], ["use B"])
        self.assertEqual([n["text"] for n in data["rules"]], ["ask always"])

    def test_every_producer_names_the_new_tags(self):
        root = Path(__file__).resolve().parent.parent
        readme = (root / "README.md").read_text()
        self.assertIn("tabstop decided:", readme)
        self.assertIn("tabstop now:", readme)
        self.build()
        card = self.run_tabstop("hook", stdin=json.dumps({"cwd": "/work/api"})).stdout
        self.assertIn("tabstop now:", card)
        self.assertIn("tabstop decided:", card)


class WorstCaseWidths(World):
    LONG = "averylongprojectname"

    def build_worst(self):
        long = self.make(self.LONG, cwd=f"/work/{self.LONG}", at=self.at(10))
        long.typed("go")
        long.ai(f"tabstop state: {'x' * 80}\ntabstop open: {'y' * 70}")
        web = self.make("web", cwd="/work/web", at=self.at(0))
        web.typed("go")
        web.ai("tabstop state: fine\ntabstop open: small")
        self.run_tabstop("read")

    def names(self, shown):
        nw = min(len(self.LONG) + 2, 18, max(shown // 3, 9))
        return nw, self.LONG  # a name wider than its column goes on a line of its own


class MigrationAgents(World):
    """Real agent records survive both upgrade paths (schema 11 and schema 12 into 13)."""

    def borrow(self):
        import test_agents as ta

        self.agents_kit = ta.Agents
        self.schema_kit = ta.Schema

    def main(self, *a, **k):
        return self.agents_kit.main(self, *a, **k)

    @staticmethod
    def folder_of(session):
        import test_agents

        return test_agents.Agents.folder_of(session)

    def agent(self, *a, **k):
        return self.agents_kit.agent(self, *a, **k)

    def old_store(self):
        return self.schema_kit.old_store(self)

    def db(self):
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        return db

    def columns(self, db, table):
        return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}

    def agent_rows(self, db):
        return {
            table: sorted(tuple(r) for r in db.execute(f"SELECT * FROM {table}"))
            for table in ("agent_runs", "agent_edits", "agent_commits")
        }

    def make_agent(self):
        self.borrow()
        self.OLD = self.schema_kit.OLD
        steps = [("edit", "a.py"), ("test", False), ("commit", "abc1234")]
        return self.agent(self.main(), "historic work", steps)

    def agents_json(self):
        out = self.run_tabstop("agents", "--since", "2020-01-01", "--json")
        return json.loads(out.stdout)["agents"]

    def test_a_populated_schema_11_store_reaches_13_and_replays_its_agents(self):
        run = self.make_agent()
        self.old_store()
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 14)
        self.assertIn("failed_tests", self.columns(db, "test_runs"))
        self.assertIn("agent", self.columns(db, "test_runs"))
        named = "SELECT COUNT(*) FROM test_runs WHERE failed_tests IS NOT NULL"
        self.assertEqual(db.execute(named).fetchone()[0], 0)
        found = [a for a in self.agents_json() if a["id"] == run.id]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["edits"]["files"], ["a.py"])
        self.assertTrue(found[0]["recorded_commits"])
        self.assertEqual([r[0] for r in db.execute("SELECT agent FROM test_runs")], [run.agent])
        self.assertEqual(db.execute(named).fetchone()[0], 1)

    def status_notes(self, name):
        data = self.data("status", name)
        keys = ("state", "open", "decisions", "rules", "done", "problems")
        return {key: data[key] for key in keys}

    def test_a_schema_12_store_with_agent_records_reaches_13_intact(self):
        run = self.make_agent()
        self.run_tabstop("agents", "--since", "2020-01-01")
        db = connection.connect(self.db_path)
        if "failed_tests" in self.columns(db, "test_runs"):
            db.execute("ALTER TABLE test_runs DROP COLUMN failed_tests")
        db.execute("PRAGMA user_version = 12")
        db.commit()
        before = self.agent_rows(db)
        self.assertTrue(before["agent_runs"] and before["agent_edits"] and before["agent_commits"])
        runs = [
            tuple(r) for r in db.execute("SELECT ref, agent, result FROM test_runs ORDER BY ref")
        ]
        db.close()
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 14)
        self.assertIn("failed_tests", self.columns(db, "test_runs"))
        self.assertEqual(self.agent_rows(db), before)
        after = [
            tuple(r) for r in db.execute("SELECT ref, agent, result FROM test_runs ORDER BY ref")
        ]
        self.assertEqual(after, runs)
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM test_runs WHERE failed_tests IS NOT NULL").fetchone()[
                0
            ],
            0,
        )
        found = [a for a in self.agents_json() if a["id"] == run.id]
        self.assertEqual(found[0]["edits"]["files"], ["a.py"])


class CrossSetup(InstallKit):
    def screens(self):
        self.build()
        api = self.folder("api")
        self.run_tabstop("install", str(api), tty=True)
        other = self.folder("web")
        shown = {
            "install": self.out("install", str(other), tty=True),
            "folders": self.out("folders"),
            "ignore": self.out("ignore", str(self.folder("empty"))),
            "uninstall": self.out("uninstall", str(other), tty=True),
            "codex": self.out("install", "--codex", tty=True),
            "review": self.out("review"),
        }
        for name, text in shown.items():
            self.assertTrue(text.strip(), f"tabstop {name} printed nothing")
        return shown

    def test_errors_start_with_the_prefix_and_fit_the_width(self):
        self.build()
        for args in (
            ("status", "nosuch", "--all"),
            ("show", "nosuch-9"),
            ("done", "onosuch"),
            ("ignore", "/no/such/folder"),
        ):
            result = self.run_tabstop(*args)
            text = result.stderr + result.stdout
            self.assertNotEqual(result.returncode, 0, args)
            self.assertTrue(text[:1].isupper(), (args, text))
            self.assertNotIn("!", text.split(":", 1)[0])
            self.assertNotIn("\x1b", text)
            self.assertLessEqual(max(len(x) for x in text.splitlines()), 96, args)

    def test_a_confirmation_never_prints_the_note_text(self):
        self.build()
        ref = self.ref("no comments in v1, to keep moderation out")
        for command in ("forget", "unforget"):
            got = self.out(command, ref, "--yes")
            self.assertNotIn("comments", got)
            self.assertNotIn("moderation", got)

    def test_a_confirmation_has_no_header_and_no_blank_line(self):
        self.build()
        ref = self.ref("no comments in v1, to keep moderation out")
        got = self.out("forget", ref, "--yes").splitlines()
        self.assertEqual(len(got), 2)
        self.assertTrue(got[0].startswith("Forgot decision "))
        self.assertTrue(got[1].startswith("To undo it, run tabstop unforget "))

    def prompt(self, *arguments, answer="n\n"):
        return self.run_tabstop(*arguments, stdin=answer, tty=True)

    def test_a_real_forget_prompt_has_no_header_and_a_decline_changes_nothing(self):
        self.build()
        ref = self.ref("no comments in v1, to keep moderation out")
        result = self.prompt("forget", ref)
        want = f"Forget decision {ref}, no comments in v1, to keep moderation out? [y/N] "
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, want + "Nothing was changed.\n")
        self.assertIn("no comments in v1", self.out("status", "blog", "--all"))

    def test_a_note_ending_in_a_full_stop_asks_without_a_doubled_mark(self):
        # Found in the 0.3.0 hand test. A rule ending in a full stop was asked as "only.?".
        self.build()
        talk = self.make("dots", cwd="/work/blog", at=self.at(50), step=timedelta(seconds=5))
        talk.typed("set the rule")
        talk.ai(self.note("rule", "status answers are short lines only."))
        self.out("status", "blog", "--all")  # a command reads the new session
        ref = self.ref("status answers are short lines only.")
        asked = self.prompt("forget", ref).stdout
        self.assertIn(
            f"{ref}, status answers are short lines only? [y/N] Nothing was changed.", asked
        )
        asked = self.prompt("erase", ref).stdout
        self.assertIn(f"{ref}, status answers are short lines only, for good? [y/N] ", asked)
        self.assertNotIn(".?", asked)

    def test_a_real_erase_prompt_shows_the_warning_then_the_question(self):
        self.build()
        ref = self.ref("no comments in v1, to keep moderation out")
        result = self.prompt("erase", ref)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], "It also removes message blog-2 and the 5 notes written in it.")
        self.assertEqual(
            lines[1],
            f"Erase decision {ref}, no comments in v1, to keep moderation out, for good? [y/N] "
            "Nothing was changed.",
        )
        self.assertEqual(len(lines), 2)
        self.assertIn("no comments in v1", self.out("status", "blog", "--all"))

    def test_accepting_the_prompt_forgets_the_note(self):
        self.build()
        ref = self.ref("no comments in v1, to keep moderation out")
        result = self.prompt("forget", ref, answer="y\n")
        self.assertTrue(result.stdout.startswith(f"Forget decision {ref}, "), result.stdout)
        self.assertIn(f"To undo it, run tabstop unforget {ref}.", result.stdout)
        self.assertNotIn(
            "no comments in v1", self.out("status", "blog", "--all").split("Undo", 1)[0]
        )

    def test_a_confirmation_error_path_is_the_prefixed_line(self):
        self.build()
        result = self.prompt("forget", "onosuchid")
        self.assertNotEqual(result.returncode, 0)
        text = result.stderr + result.stdout
        self.assertTrue(text[:1].isupper(), text)
        self.assertEqual(len(text.splitlines()), 1)

    def test_continuation_rows_align_under_their_column(self):
        self.build()
        got = plain(self.run_tty("status", "api", columns=40)).splitlines()
        wrapped = [x for x in got if x.startswith(" ") and x.strip()]
        self.assertTrue(wrapped)
        self.assertTrue(all(len(x) - len(x.lstrip()) in (12, 14) for x in wrapped), wrapped)


if __name__ == "__main__":
    unittest.main()

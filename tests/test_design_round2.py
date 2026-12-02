"""Fixes after review: what install says it reads, the status lists, the search overflow command and
the order of `tabstop --all`."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import re
import shlex
import sqlite3
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from tabstop.cli import main
from tabstop.cli.commands.search import full_command
from tabstop.render.status import _Screen
from test_cli import tool_path
from test_runs import PYTEST_OK, call, result
from v2kit import World, plain


class InstallScope(World):
    def folder(self, name):
        path = self.dir / "proj" / name
        path.mkdir(parents=True)
        return path

    def test_install_names_subfolders_and_worktrees_added_later(self):
        out = self.out("install", "--here", cwd=self.folder("scoped"))
        flat = " ".join(out.replace(str(self.dir), "~").split())
        self.assertIn(
            "reads ~/proj/scoped, its subfolders and its git worktrees, including ones added later",
            flat,
        )
        self.assertNotIn("reads only", flat)


class StatusLists(World):
    def project(self, name, runs):
        s = self.make(name, cwd=f"/work/{name}", at=self.at(5))
        s.typed("go")
        s.ai(self.note("state", "running tests"))
        for number in range(runs):
            call(s, "pytest -q", f"t{number}")
            result(s, f"t{number}", PYTEST_OK)
        self.run_tabstop("read")

    def test_two_pytest_runs_show_two_rows(self):
        self.project("twice", 2)
        got = self.out("status", "twice", "--all")
        self.assertIn("2 runs, 2 with a result", got)
        self.assertEqual(self.out("status", "twice", "--tests").count("pytest -q"), 2)
        self.assertNotIn("more:", got)

    def test_the_three_latest_runs_show_and_the_flag_lists_all(self):
        self.project("five", 5)
        got = self.out("status", "five", "--all")
        self.assertIn("5 runs, 5 with a result", got)
        every = self.out("status", "five", "--tests")
        self.assertEqual(every.count("pytest -q"), 5)
        self.assertNotIn("more:", every)

    def test_a_project_name_with_a_leading_dash_gives_commands_that_parse(self):
        self.project("-dash", 5)
        got = self.out("status", "--all", "--", "-dash")
        self.assertIn("5 runs, 5 with a result", got)
        command = _Screen.command(SimpleNamespace(name="-dash"), "--tests")
        parser, subs = main.build_parser()
        options = main.parse_options(parser, subs, shlex.split(command)[1:])
        self.assertEqual(options.project, "-dash")
        self.assertEqual(options.sections, ["tests"])


class SearchOverflow(World):
    def messages(self, count):
        s = self.make("chat", cwd="/work/chat", at=self.at(5))
        for number in range(count):
            s.ai(f"widget talk number {number}")
        self.run_tabstop("read")

    def test_the_overflow_line_is_a_command_that_lists_the_rest(self):
        self.messages(5)
        got = plain(self.out("search", "widget"))
        command = re.search(r"2 more messages with (tabstop search .+)\.$", got, re.M).group(1)
        self.assertNotIn("<", command)
        self.assertEqual(shlex.split(command), ["tabstop", "search", "widget", "--full"])
        every = plain(self.out(*shlex.split(command)[1:]))
        self.assertEqual(len([x for x in every.splitlines() if "Claude · widget" in x]), 5)
        self.assertNotIn("more:", every)

    def test_a_home_path_search_hint_never_claims_a_narrower_search(self):
        account = "al" + "ice"
        path = "/" + "home" + "/" + account
        s = self.make("chat", cwd="/work/chat", at=self.at(5))
        for number in range(5):
            s.ai(f"edited {path}/shop part {number}")
        self.run_tabstop("read")
        got = plain(self.out("search", f"{path}/shop"))
        self.assertNotIn(account, got)
        command = re.search(r"2 more messages with (tabstop search .+)\.$", got, re.M).group(1)
        self.assertIn("<your words>", command)
        self.assertNotIn("~", command)
        self.assertEqual(full_command("shop", False, False), "tabstop search shop --full")

    def test_a_partial_match_shows_when_the_only_exact_match_is_an_init_message(self):
        s = self.make("chat", cwd="/work/chat", at=self.at(5))
        s.ai("gadget sprocket ready")
        s.ai("gadget alone here")
        self.run_tabstop("read")
        db = sqlite3.connect(self.db_path)
        db.execute("UPDATE event_rows SET ref = 'init-chat' WHERE text LIKE '%sprocket%'")
        db.commit()
        db.close()
        got = plain(self.out("search", "gadget", "sprocket"))
        self.assertNotIn("Nothing matches", got)
        self.assertIn("alone here", got)
        self.assertNotIn("sprocket ready", got)

    def test_the_notes_overflow_lists_every_note_with_the_flag(self):
        s = self.make("many", cwd="/work/many", at=self.at(5))
        s.typed("go")
        s.ai("\n".join(f"tabstop decided: gadget number {n}" for n in range(5)))
        self.run_tabstop("read")
        every = plain(self.out("search", "gadget", "--full"))
        self.assertEqual(len(re.findall(r"^\d\. gadget number \d\.", every, re.M)), 5)
        self.assertNotIn("more:", every)

    def test_words_are_quoted_for_the_shell_and_range_is_kept(self):
        self.assertEqual(
            shlex.split(full_command("a&b $HOME it's", True, True)),
            ["tabstop", "search", "a&b", "$HOME", "it's", "--all", "--scripts", "--full"],
        )

    def test_a_word_starting_with_a_dash_goes_after_the_separator(self):
        self.assertEqual(
            shlex.split(full_command("-v widget", False, False)),
            ["tabstop", "search", "--full", "--", "-v", "widget"],
        )

    def test_a_dash_word_that_needs_quotes_still_parses_as_a_word(self):
        words = shlex.split(full_command("-x*y ok", True, True))
        parser, subs = main.build_parser()
        options = main.parse_options(parser, subs, words[1:])
        self.assertEqual(options.words, ["-x*y", "ok"])
        self.assertTrue(options.full)
        self.assertTrue(options.everywhere)
        self.assertTrue(options.scripts)


class EverythingOrder(World):
    def test_all_puts_projects_that_need_you_first(self):
        self.build(read=False)
        fresh = self.make("fresh", cwd="/work/fresh", at=self.at(-3))
        fresh.typed("go")
        fresh.ai(self.note("state", "just started"))
        self.run_tabstop("read")
        got = self.out("--all")
        listed, _, needs = got.partition("\nNeeds you\n")
        self.assertRegex(listed, r"(?m)^1\. fresh  today$")  # projects run most recent first
        names = re.findall(r"^\d\. (web|api|ledger|fresh)$", needs, re.M)
        self.assertEqual(names, ["web", "api", "ledger"], got)  # what needs you, in its own section


class JsonInit(World):
    def test_json_returns_an_init_message_with_its_flag(self):
        s = self.make("chat", cwd="/work/chat", at=self.at(5))
        s.ai("gadget sprocket ready")
        self.run_tabstop("read")
        db = sqlite3.connect(self.db_path)
        db.execute("UPDATE event_rows SET ref = 'init-chat' WHERE text LIKE '%sprocket%'")
        db.commit()
        db.close()
        data = json.loads(self.out("search", "sprocket", "--json", "--rich"))
        self.assertEqual([row["text"] for row in data["results"]], ["gadget sprocket ready"])
        self.assertEqual(data["mode"]["messages"], "all")
        self.assertIn("Nothing matches", plain(self.out("search", "sprocket")))


class HookCommands(World):
    def context_with(self, on_path):
        self.env["PATH"] = tool_path(self.dir / "bin", on_path)
        self.build()
        return json.loads(self.run_tabstop("hook", stdin=json.dumps({"cwd": "/work/web"})).stdout)[
            "hookSpecificOutput"
        ]["additionalContext"]

    def test_hook_text_says_tabstop_when_it_is_on_the_path(self):
        got = self.context_with(True)
        self.assertIn("run `tabstop search <words>`.", got)
        self.assertIn("with tabstop status <name>", got)

    def test_hook_text_names_the_real_program_when_it_is_not(self):
        got = self.context_with(False)
        from tabstop.render.text import tilde

        # an interpreter under the home folder is shown from ~, as every path is
        self.assertIn(f"run `{tilde(sys.executable)} ", got)
        self.assertRegex(got, r"tabstop\.py\S* search <words>")
        self.assertRegex(got, r"with \S*python\S* \S*tabstop\.py\S* status <name>")


if __name__ == "__main__":
    unittest.main()


class CodexHint(unittest.TestCase):
    def test_the_codex_offer_is_two_sentences(self):
        import os
        import tempfile
        from types import SimpleNamespace
        from unittest import mock

        from tabstop.cli.commands import install

        found = SimpleNamespace(found_hint=lambda: True, default_home=lambda: "/nowhere/.codex")
        with tempfile.TemporaryDirectory() as folder:
            env = {"TABSTOP_DB": os.path.join(folder, "store.db"), "TABSTOP_NO_HINTS": ""}
            with mock.patch.dict(os.environ, env):
                items = install.codex_items(found)
        self.assertEqual(
            items, [("codex", "found at /nowhere/.codex. Read it with tabstop install --codex")]
        )

"""Search, show and pending: all words must match, the range is this project or all, snippets centre
on the match, script sessions stay
out, a whole turn can be read by ID, and the old "later" is "pending"."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tabstop.cli import help
from tabstop.cli.commands import search
from tabstop.store import connection, refs, scope
from test_cli import ROOT, Polish
from test_output import Screen
from v2kit import RESET, YELLOW, header

ROW = (
    r"(?m)^(?:\w+ +)?(?:asked|answered|script) +.*  +(\S+) +"
    r"(?:today|yesterday|\d+ \w{3}(?: \d{4})?)$"
)


def refs_of(output):
    """The IDs in the rows of a search screen, in the order shown."""
    return re.findall(ROW, output)


class Search(Screen):
    def test_rows_left_out_do_not_widen_the_project_column(self):
        # Found in the 0.3.0 hand test. A long project name among the hidden matches widened the
        # name column for the three rows shown.
        from datetime import timedelta

        from fake import FakeSession
        from test_cli import RECENT

        old = FakeSession(
            self.root, "s0", cwd="/work/averyverylongprojectname", at=RECENT - timedelta(days=1)
        )
        old.typed("kiwi long")
        for number in range(3):
            self.session(f"s{number + 1}").typed(f"kiwi short {number}")
        lines = self.run_tabstop("search", "kiwi", "--all").stdout.splitlines()
        rows = [line for line in lines if line.startswith("alpha")]
        self.assertEqual(len(rows), 3, lines)
        self.assertTrue(all(line.startswith("alpha    asked") for line in rows), rows)

    on_terminals = Polish.on_terminals

    def folder(self, name="shop"):
        path = self.dir / name
        (path / ".git").mkdir(parents=True, exist_ok=True)
        return path

    def test_every_word_must_match(self):
        s = self.session()
        s.typed("launch the readme today")
        s.typed("launch only")
        s.typed("readme only")
        out = self.run_tabstop("search", "launch", "readme").stdout
        self.assertIn("launch the readme today", out)
        self.assertNotIn("launch only", out)
        self.assertNotIn("readme only", out)
        self.assertEqual(
            out.splitlines()[0], header("search", '"launch readme"', "all projects", "1 message")
        )

    def test_newest_first(self):
        s = self.session()
        s.typed("pineapple old")
        s.typed("pineapple new")
        lines = [
            line
            for line in self.run_tabstop("search", "pineapple").stdout.splitlines()
            if "pineapple" in line and not line.startswith(("Tabstop ·", "⇥"))
        ]
        self.assertIn("pineapple new", lines[0])

    def test_partial_matches_are_counted_with_the_right_plural(self):
        s = self.session()
        s.typed("apple one")
        s.typed("cherry two")
        first = self.run_tabstop("search", "apple", "cherry").stdout.splitlines()[0]
        self.assertIn("2 word matches", first)
        self.session("s2", cwd="/work/beta").typed("plum only")
        one = self.run_tabstop("search", "plum", "kiwi").stdout.splitlines()[0]
        self.assertIn("1 word match", one)
        self.assertNotIn("1 word matches", one)

    def test_partial_matches_stop_at_three_and_say_how_many_more(self):
        s = self.session()
        for number in range(4):
            s.typed(f"apple message {number}")
        out = self.run_tabstop("search", "apple", "cherry").stdout
        self.assertEqual(sum("apple message" in line for line in out.splitlines()), 3)
        self.assertIn("and 1 more in tabstop search apple cherry --full", out)

    def test_outside_a_project_it_says_all_projects(self):
        self.session().typed("pineapple one")
        self.session("s2", cwd="/work/beta").typed("pineapple two")
        out = self.run_tabstop("search", "pineapple").stdout
        self.assertEqual(
            out.splitlines()[0], header("search", '"pineapple"', "all projects", "2 messages")
        )
        self.assertIn("alpha", out)
        self.assertIn("beta", out)

    def test_inside_a_project_it_searches_only_that_project(self):
        shop = self.folder()
        self.session("s1", cwd=str(shop)).typed("pineapple here")
        self.session("s2", cwd="/work/beta").typed("pineapple elsewhere")
        out = self.run_tabstop("search", "pineapple", cwd=shop).stdout
        self.assertEqual(out.splitlines()[0], header("search", '"pineapple"', "shop", "1 message"))
        self.assertIn("pineapple here", out)
        self.assertNotIn("elsewhere", out)

    def test_all_searches_every_project_from_inside_one(self):
        shop = self.folder()
        self.session("s1", cwd=str(shop)).typed("pineapple here")
        self.session("s2", cwd="/work/beta").typed("pineapple elsewhere")
        out = self.run_tabstop("search", "pineapple", "--all", cwd=shop).stdout
        self.assertEqual(
            out.splitlines()[0], header("search", '"pineapple"', "all projects", "2 messages")
        )
        self.assertIn("elsewhere", out)

    def test_the_project_column_is_left_out_for_one_project(self):
        shop = self.folder()
        self.session("s1", cwd=str(shop)).typed("pineapple here")
        row = self.run_tabstop("search", "pineapple", cwd=shop).stdout.splitlines()[2]
        self.assertRegex(row, r"^asked {7}pineapple here {2,}\S+ {2,}today$")  # no project column
        self.assertEqual(len(row), 96)

    def test_columns_are_id_date_project_who_text(self):
        self.session().typed("pineapple one")
        row = self.run_tabstop("search", "pineapple").stdout.splitlines()[2]
        self.assertRegex(row, r"^alpha {4}asked {7}pineapple one {2,}\S+ {2,}today$")
        self.assertEqual(len(row), 96)

    def test_ids_show_without_sources_and_sources_is_accepted(self):
        self.session().typed("pineapple one")
        plain_out = self.run_tabstop("search", "pineapple").stdout
        with_sources = self.run_tabstop("search", "pineapple", "--sources")
        self.assertEqual(with_sources.returncode, 0)
        self.assertEqual(plain_out, with_sources.stdout)
        self.assertNotIn("--sources", plain_out)
        self.assertNotIn("Add --sources", plain_out)

    def test_the_snippet_starts_at_the_match_not_the_message(self):
        self.session().typed("filler " * 60 + "the zebra crossing " + "more " * 60)
        out = self.run_tabstop("search", "zebra").stdout
        row = out.splitlines()[2]
        self.assertIn("…", row)
        self.assertRegex(row, r"\S {2,}\S+ {2,}today$")  # the ID and day stay on the first line
        self.assertIn("zebra", " ".join(out.split()))  # the window wraps under the text column
        self.assertTrue(all(len(line) <= 96 for line in out.splitlines()))

    def test_a_cut_start_gets_a_leading_ellipsis(self):
        self.session().typed("filler " * 60 + "the zebra crossing " + "more " * 60)
        row = self.run_tabstop("search", "zebra").stdout.splitlines()[2]
        found = re.match(r"^alpha {4}asked {7}(\S.*?) {2,}\S+ {2,}today$", row)
        self.assertTrue(found and found.group(1).startswith("…"), row)

    def test_matches_are_highlighted_only_on_a_terminal(self):
        self.session().typed("the zebra crossing")
        shown = self.on_terminals("search", "zebra")["stdout"]
        self.assertIn(f"{YELLOW}zebra{RESET}", shown)  # yellow plus bold on a terminal
        self.assertNotIn("\033", self.run_tabstop("search", "zebra").stdout)

    def test_a_script_prompt_is_labelled_script(self):
        s = self.session()
        s.typed("pineapple typed")
        s.typed("pineapple scripted", origin="sdk")
        out = self.run_tabstop("search", "pineapple", "--scripts").stdout
        self.assertRegex(out, r"(?m)^alpha +script +pineapple scripted")
        self.assertRegex(out, r"(?m)^alpha +asked +pineapple typed")

    def test_script_sessions_are_left_out_unless_asked(self):
        bench = self.session("bench")
        bench.typed("benchmark pineapple", origin="sdk")
        bench.ai("pineapple answer")
        real = self.session("real", cwd="/work/beta")
        real.typed("pineapple typed")
        real.typed("pineapple sdk inside a real session", origin="sdk")
        out = self.run_tabstop("search", "pineapple").stdout
        self.assertNotIn("benchmark pineapple", out)
        self.assertNotIn("pineapple answer", out)
        self.assertIn("pineapple typed", out)
        self.assertIn("pineapple sdk inside a real session", out)
        both = self.run_tabstop("search", "pineapple", "--scripts").stdout
        self.assertIn("benchmark pineapple", both)
        self.assertIn("pineapple answer", both)

    def test_the_script_session_test_is_one_function(self):
        bench = self.session("bench")
        bench.typed("run it", origin="sdk")
        bench.ai("done")
        real = self.session("real", cwd="/work/beta")
        real.typed("hello")
        real.ai("hi")
        quiet = self.session("quiet", cwd="/work/gamma")
        quiet.ai("only the AI")
        self.run_tabstop()
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        self.assertEqual(refs.script_sessions(db), {"bench"})

    def test_the_footer_counts_and_points_at_show(self):
        s = self.session()
        for number in range(search.MAX_SEARCH_RESULTS + 2):
            s.typed(f"pineapple {number}")
        data = json.loads(self.run_tabstop("search", "pineapple", "--json", "--rich").stdout)
        self.assertEqual(len(data["results"]), search.MAX_SEARCH_RESULTS)  # the JSON cap stays
        self.assertEqual(data["more"], 2)
        out = self.run_tabstop("search", "pineapple").stdout
        lines = out.splitlines()
        shown = [x for x in lines if x.startswith("alpha")]
        self.assertEqual(len(shown), 3)  # the screen shows 3 per group, not the JSON cap
        self.assertIn(" " * 21 + "and 19 more in tabstop search pineapple --full", lines)
        self.assertEqual(lines[-2], "")
        first = data["results"][0]["short_id"]
        self.assertEqual(lines[-1], f"To read a whole turn, run tabstop show {first}.")
        self.assertEqual(refs_of(out)[0], first)

    def test_a_short_result_has_only_the_show_line(self):
        self.session().typed("pineapple one")
        lines = self.run_tabstop("search", "pineapple").stdout.splitlines()
        self.assertEqual(lines[-2], "")
        self.assertRegex(lines[-1], r"^To read a whole turn, run tabstop show \S+\.$")
        self.assertNotIn("more:", "\n".join(lines))

    def test_json_keeps_its_keys_and_labels_scripts(self):
        s = self.session()
        s.typed("pineapple typed")
        s.typed("pineapple scripted", origin="sdk")
        data = json.loads(self.run_tabstop("search", "pineapple", "--json", "--rich").stdout)
        self.assertEqual(
            {"id", "short_id", "project", "at", "who", "text", "excerpt", "from_init"},
            set(data["results"][0]),
        )
        self.assertEqual(data["range"], "all projects")
        self.assertEqual(sorted(row["who"] for row in data["results"]), ["script", "you"])

    def test_out_of_scope_projects_stay_hidden_in_search(self):
        self.run_tabstop("--help")
        s = self.session()
        s.typed("pineapple in scope")
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        scope.ignore(db, "/work/alpha")
        self.assertNotIn("pineapple in scope", self.run_tabstop("search", "pineapple").stdout)


class Show(Screen):
    on_terminals = Polish.on_terminals

    def first_id(self, *words):
        data = json.loads(self.run_tabstop("search", *words, "--json", "--rich").stdout)
        return data["results"][0]["short_id"]

    def test_show_prints_the_whole_turn(self):
        s = self.session("sess1")
        s.typed("first question about pineapple")
        s.ai("the first answer")
        s.tool("ls")
        s.ai("the second answer")
        s.typed("another turn entirely")
        s.ai("an answer to another turn")
        out = self.run_tabstop("show", self.first_id("pineapple")).stdout
        lines = out.splitlines()
        self.assertRegex(
            lines[0],
            r"^Tabstop · show · alpha · (today|yesterday|\d{1,2} \w{3}( \d{4})?) \d\d:\d\d$",
        )
        self.assertEqual(lines[1], "")
        self.assertEqual(lines[2], "asked       first question about pineapple")
        self.assertIn("first question about pineapple", out)
        self.assertIn("the first answer", out)
        self.assertIn("the second answer", out)
        self.assertNotIn("secret tool output", out)
        self.assertNotIn("another turn entirely", out)
        self.assertEqual(
            lines[-3:], ["", "To resume it, run this command.", "  claude --resume sess1"]
        )
        self.assertIn("answered    the first answer", lines)

    def test_show_works_from_a_reply_id_and_labels_a_script_prompt(self):
        s = self.session("sess1")
        s.typed("run the job", origin="sdk")
        s.ai("job finished with zebra")
        out = self.run_tabstop("show", self.first_id("zebra", "--scripts")).stdout
        self.assertRegex(out, r"(?m)^script {6}run the job$")
        self.assertIn("run the job", out)
        self.assertIn("job finished with zebra", out)

    def test_a_matched_sentence_loses_its_marks_and_says_more_follows(self):
        s = self.session()
        s.typed("- Find [needle](https://example.com) here. More words after it.")
        out = self.run_tabstop("search", "needle").stdout
        self.assertIn("Find needle here\u2026", out)
        self.assertNotIn("](https", out)

    def test_a_hit_inside_a_paste_shows_the_marker(self):
        """A search excerpt is an excerpt, so a paste shows as its marker, as on every screen."""
        s = self.session()
        s.typed("First sentence here. <pasted_content>private pasted words</pasted_content>")
        out = self.run_tabstop("search", "private").stdout
        self.assertIn("[pasted text]", out)
        self.assertNotIn("private pasted words", out)

    def test_show_keeps_the_stored_paste_whole(self):
        """show prints the stored lines, paste tags included, so nothing it holds is lost."""
        s = self.session()
        s.typed('look <pasted_content id="7">at this pineapple</pasted_content id="7"> please')
        out = self.run_tabstop("show", self.first_id("pineapple")).stdout
        self.assertIn(
            'look <pasted_content id="7">at this pineapple</pasted_content id="7"> please', out
        )

    def test_show_json(self):
        s = self.session("sess1")
        s.typed("pineapple question")
        s.ai("pineapple answer")
        data = json.loads(
            self.run_tabstop("show", self.first_id("pineapple"), "--json", "--rich").stdout
        )
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["session"], "sess1")
        self.assertEqual(data["project"], "alpha")
        self.assertEqual(data["resume"], "claude --resume sess1")
        self.assertEqual([m["who"] for m in data["messages"]], ["you", "ai"])

    def test_unknown_id_is_the_usual_error_with_a_next_step(self):
        self.session().typed("hello")
        result = self.run_tabstop("show", "d00000000")
        self.assertEqual(result.returncode, 2)
        self.assertRegex(
            result.stderr.strip().splitlines()[-1],
            r"^No message has the ID d00000000\. .*search",
        )

    def test_an_out_of_scope_id_is_unknown(self):
        self.session().typed("pineapple secret")
        ref = self.first_id("pineapple")
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        scope.ignore(db, "/work/alpha")
        result = self.run_tabstop("show", ref)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("pineapple", result.stdout + result.stderr)

    def test_an_erased_id_is_refused_and_its_words_are_gone(self):
        s = self.session()
        s.typed("pineapple secret")
        s.ai("a reply")
        ref = self.first_id("pineapple")
        self.assertEqual(self.run_tabstop("erase", ref, "--yes").returncode, 0)
        result = self.run_tabstop("show", ref)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("pineapple", result.stdout)

    def test_show_is_in_help_and_the_readme(self):
        self.assertIn("show", help.COMMANDS)
        self.assertIn("tabstop show", (ROOT / "docs" / "reference.md").read_text())
        self.assertIn("show", self.run_tabstop("--help").stdout)


class Footers(Screen):
    """A blank line comes before every footer or hint block."""

    def assert_blank_before(self, output, start):
        lines = output.splitlines()
        at = next(n for n, line in enumerate(lines) if line.startswith(start))
        self.assertEqual(lines[at - 1], "", output)

    def test_overview_has_no_routine_footer(self):
        self.session().ai("tabstop state: here\ntabstop decided: write the docs")
        self.assertNotIn("Next, run", self.run_tabstop().stdout)

    def test_empty_status_hint(self):
        self.session().typed("only words")
        out = self.run_tabstop("status", "alpha").stdout
        self.assertEqual(
            out, "Nothing recorded for alpha yet. To see your projects, run tabstop.\n"
        )

    def test_search_without_hits_is_one_line(self):
        self.session().typed("hello")
        out = self.run_tabstop("search", "zebra").stdout
        self.assertEqual(len(out.strip().splitlines()), 1)
        self.assertEqual(
            out, 'Nothing matches "zebra". Try other words with tabstop search <words>.\n'
        )


class Overview(Screen):
    def test_a_project_run_only_by_scripts_goes_to_the_more_line(self):
        bench = self.session("bench", cwd="/work/bench")
        bench.typed("run it", origin="sdk")
        bench.ai("tabstop state: benchmark ran")
        self.session("real").ai("tabstop state: building")
        out = self.run_tabstop().stdout
        self.assertNotIn("bench", out)
        self.assertRegex(out, r"(?m)^and 1 more in tabstop --all$")
        self.assertIn("bench", self.run_tabstop("--all").stdout)

    def test_a_project_with_a_typed_session_still_shows(self):
        mixed = self.session("a", cwd="/work/mixed")
        mixed.typed("hello")
        mixed.ai("tabstop state: real work")
        scripted = self.session("b", cwd="/work/mixed")
        scripted.typed("run it", origin="sdk")
        self.assertIn("mixed", self.run_tabstop().stdout)

    def test_nothing_printed_comes_from_the_raw_query(self):
        """A query mixing a credential and two home paths leaks nowhere, in text or JSON."""
        account, other = "al" + "ice", "bo" + "bby"
        linux = "/" + "home" + "/" + account
        mac = "/" + "Users" + "/" + other
        hidden = ("to", "be", "or", "not", account, other, "home", "Users")
        s = self.session()
        s.typed("launch the shop notes today")
        s.typed("zebra cart only")
        query = f'password="to be or not to be" {linux}/shop {mac}/cart launch zebra'
        for args in (("--json", "--rich"), ("--json", "--rich", "--all"), (), ("--all",)):
            out = self.run_tabstop("search", *args, "--", query).stdout
            for raw in (account, other, "to be or not"):
                self.assertNotIn(raw, out, (args, raw))
            if "--json" in args:
                data = json.loads(out)
                for key in ("words", "dropped"):
                    for word in hidden:
                        self.assertNotIn(word, data[key], (key, word))
                self.assertNotIn("redacted", data["words"])
                for word in ("launch", "shop", "cart", "zebra"):
                    self.assertIn(word, data["words"])
                for message in data["results"]:
                    for word in hidden:
                        self.assertNotIn(word, message.get("terms", []), word)

    def test_a_home_path_query_needs_every_word_of_the_path(self):
        account = "al" + "ice"
        path = "/" + "home" + "/" + account
        s = self.session()
        s.typed("ship the shop release")
        s.typed(f"edited {path}/shop today")
        data = json.loads(
            self.run_tabstop("search", "--json", "--rich", "--", f"{path}/shop").stdout
        )
        self.assertEqual(data["mode"]["messages"], "all")
        self.assertEqual(len(data["results"]), 1)
        self.assertIn("today", data["results"][0]["text"])
        self.assertEqual(data["words"], ["shop"])
        self.assertNotIn(account, json.dumps(data["query"]))

    def test_a_bare_home_path_still_finds_the_text_that_holds_it(self):
        account = "al" + "ice"
        path = "/" + "home" + "/" + account
        s = self.session()
        s.typed(f"cloned into {path} yesterday")
        s.typed("home sweet home")
        for args in (("--json", "--rich"), ()):
            out = self.run_tabstop("search", *args, "--", path).stdout
            self.assertNotIn(account, out)
            if args:
                data = json.loads(out)
                self.assertEqual(data["mode"]["messages"], "all")
                self.assertEqual(len(data["results"]), 1)
                self.assertEqual(data["words"], [])
            else:
                self.assertNotIn("Nothing matches", out)
                self.assertIn("yesterday", out)

    def test_partial_labels_never_name_a_hidden_word(self):
        account = "al" + "ice"
        path = "/" + "home" + "/" + account
        self.session().typed("only shop here")
        out = self.run_tabstop("search", "--json", "--rich", "--", f"{path}/shop ledger").stdout
        data = json.loads(out)
        self.assertEqual(data["mode"]["messages"], "partial")
        self.assertEqual(data["results"][0]["of"], 4)
        self.assertEqual(data["results"][0]["terms"], ["shop*"])
        self.assertNotIn(account, out)

    def test_masked_credential_marker_is_not_a_searched_word(self):
        self.session().typed("the password was rotated before launch")
        query = 'password="to be or not to be" launch'
        data = json.loads(self.run_tabstop("search", "--json", "--rich", "--", query).stdout)
        self.assertEqual(data["mode"]["messages"], "all")
        self.assertEqual(data["words"], ["password", "launch"])

    def test_typed_marker_stays_a_searched_word(self):
        self.session().typed("redacted launch completed")
        self.session().typed("launch completed")
        data = json.loads(
            self.run_tabstop("search", "--json", "--rich", "--", "[redacted] launch").stdout
        )
        self.assertEqual(data["words"], ["redacted", "launch"])
        self.assertEqual(len(data["results"]), 1)

    def test_typed_marker_after_a_credential_key_stays_a_searched_word(self):
        from tabstop.cli.commands.search import query_texts

        mark = "[redacted]"
        key = "pass" + "word"
        for query, expect in (
            (f"{key}={mark}", f"{key}={mark}"),
            (f"{key}={mark} launch", f"{key}={mark} launch"),
            (f"a {mark} {key}={mark} z", f"a {mark} {key}={mark} z"),
            (f"{key}={mark} {key}={mark}", f"{key}={mark} {key}={mark}"),
        ):
            with self.subTest(query=query):
                self.assertEqual(query_texts(query), (expect, expect, expect))
        value = "hunter" + "2extra"
        matched, shown, _searched = query_texts(f"{key}={mark}{value} launch")
        self.assertEqual((matched, shown), (f"{key}={mark} launch", f"{key}={mark} launch"))
        for text in query_texts(f"{key}={value} {mark}"):
            self.assertNotIn(value, text)
        self.assertEqual(query_texts(f"{key}={value}")[0], f"{key}= ")


if __name__ == "__main__":
    unittest.main()

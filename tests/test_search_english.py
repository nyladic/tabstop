"""English search without a model: fixed stop words, an exact path that is today's search, a
word-match fallback that is labelled as no
answer, standing notes first, and the same authorization everywhere."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import re
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tabstop.cli import main
from tabstop.store import connection, scope
from tabstop.store import search as store_search
from test_output import Screen

STOP_WORDS = (
    "a an and any are as at be been but by can could did do does for from had has have here how i "
    "if in into is it its may me might my of on or "
    "our shall should so some than that the their then there these this those to us was we were "
    "what when where which who whom why will with "
    "would you your about also just please"
).split()
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def squash(text):
    return re.sub(r"\b\d+ [A-Z][a-z]{2}\b", "DAY", text)


class English(Screen):
    def search(self, *words, **kw):
        result = self.run_tabstop("search", *words, **kw)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def data(self, *words):
        result = self.run_tabstop("search", *words, "--json", "--rich")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_stop_words_exact(self):
        self.assertEqual(sorted(store_search.STOP_WORDS), sorted(STOP_WORDS))
        for word in ("not", "no", "show", "find", "tell"):
            self.assertNotIn(word, store_search.STOP_WORDS)
        _, kept, dropped = store_search.query_plan("what did we decide about sqlite")
        self.assertEqual((kept, dropped), (["decide", "sqlite"], ["what", "did", "we", "about"]))
        helped = " ".join(self.run_tabstop("search", "--help").stdout.split())
        self.assertNotIn("whom", helped)  # the full list lives in the reference, not the help
        reference = (Path(__file__).resolve().parent.parent / "docs" / "reference.md").read_text()
        listed = reference.split("The ignored words are fixed and not guessed. They are ")[1]
        listed = listed.split("`", 2)[1].split()
        self.assertEqual(sorted(listed), sorted(STOP_WORDS))

    def test_exact_path_identical_to_today(self):
        s = self.session()
        s.typed("launch the readme today")
        s.ai("the readme is ready to launch")
        out = self.search("launch", "readme")
        lines = out.splitlines()
        self.assertEqual(
            lines[:5],
            [
                'Search "launch readme"',
                "project   all projects",
                "found     2 messages",
                "",
                "Messages",
            ],
        )
        self.assertRegex(lines[5], r"^1\. .* the readme is ready to launch +today · s1-2$")
        self.assertEqual(lines[6], "   project   alpha")
        self.assertRegex(lines[7], r"^2\. .* launch the readme today +today · s1-1$")
        self.assertEqual(
            lines[8:], ["   project   alpha", "", "To read a whole turn, run tabstop show s1-2."]
        )

    def test_decided_only_shows_fallback_where_today_printed_nothing(self):
        self.session().typed("we decided to use sqlite")
        out = self.search("decide")
        self.assertNotIn("Nothing matches", out)
        self.assertIn("Word matches", out.splitlines())
        self.assertIn("No message matches every word exactly.", out)
        self.assertIn("matched 1 of 1 (decide*)", " ".join(out.split()))
        self.assertIn("we decided to use sqlite", out)

    def test_all_terms_kept_no_cap(self):
        words = [f"term{n}" for n in range(1, 11)]
        s = self.session()
        s.typed(" ".join(words))
        s.typed(" ".join(words[:9]))
        data = self.data(*words)
        self.assertEqual(len(data["results"]), 1)
        self.assertEqual(data["words"], words)
        self.assertEqual(data["mode"]["messages"], "all")

    def test_all_stop_words_as_typed(self):
        self.session().typed("what is the plan")
        self.session("s2").typed("something else")
        data = self.data("what", "is", "the")
        self.assertEqual(len(data["results"]), 1)
        self.assertEqual(data["dropped"], [])
        self.assertEqual(data["words"], ["what", "is", "the"])

    def test_one_word(self):
        self.session().typed("pineapple here")
        data = self.data("pineapple")
        self.assertEqual((len(data["results"]), data["mode"]["messages"]), (1, "all"))

    def fruit(self):
        s = self.session()
        s.typed("apple")  # older and shorter
        s.typed("apple " + "filler " * 30)  # newer, longer: worse bm25
        s.typed("apple banana")
        s.typed("cherry only")
        s.typed("cherry only")
        return s

    def test_fallback_scores_and_order(self):
        self.fruit()
        out = self.search("apple", "banana", "cherry")
        lines = out.splitlines()
        headers = [" ".join(line.split()) for line in lines if line.strip().startswith("matched ")]
        self.assertEqual(headers[0], "matched 2 of 3 (apple*, banana*)", out)
        self.assertEqual(
            set(headers[1:]), {"matched 1 of 3 (cherry*)"}, out
        )  # each row names its own match, and only three rows are shown
        self.assertRegex(out, r"2 more .*with tabstop search apple banana cherry --full\.")
        texts = [row["text"] for row in self.data("apple", "banana", "cherry")["results"]]
        self.assertLess(
            next(i for i, t in enumerate(texts) if t.startswith("apple filler")),
            texts.index("apple"),
        )  # equal score orders by at desc (newer first), not by corpus-dependent bm25
        body = [
            line
            for line in lines
            if re.search(r"\bs1-\d\b", line) and not line.startswith("To read")
        ]
        self.assertIn("s1-3", body[0])  # two of three first
        self.assertTrue(
            all(re.search(r"(today|\d+ [A-Z][a-z]{2}) · \S+$", line) for line in body),
            "the day sits at the end of each row",
        )
        self.assertFalse(
            any(re.match(r"^  \d+ [A-Z][a-z]{2} ", line) for line in lines),
            "no day grouping in a fallback list",
        )
        cherry = [line for line in body if "cherry only" in line]
        self.assertEqual(
            [re.findall(r"s1-\d", line)[0] for line in cherry], ["s1-5", "s1-4"]
        )  # equal score and bm25: newest first, under one header

    def test_full_hit_suppresses_fallback(self):
        s = self.session()
        s.typed("apple banana cherry")
        s.typed("apple only")
        out = self.search("apple", "banana", "cherry")
        self.assertNotIn("Word matches", out)
        self.assertEqual(self.data("apple", "banana", "cherry")["mode"]["messages"], "all")

    def test_hidden_script_excluded_full_hit_does_not_suppress(self):
        self.session("script1").typed("apple banana cherry", origin="sdk")
        self.session("s2").typed("apple on its own")
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        self.search("apple")  # reads
        self.session("s3", cwd="/work/secret").typed("banana cherry apple secret")
        self.search("apple")
        scope.ignore(db, "/work/secret")
        out = self.search("apple", "banana", "cherry")
        self.assertIn("Word matches", out.splitlines())
        self.assertIn("apple on its own", out)
        self.assertNotIn("secret", out)
        self.assertNotIn("matched 3 of 3", out)

    def test_prefix_rules(self):
        self.session().typed("we decided to use sqlite and we deployed it")
        exact = self.data("decided")
        self.assertEqual(exact["mode"]["messages"], "all")
        partial = self.data("decide")
        self.assertEqual(partial["mode"]["messages"], "partial")
        self.assertEqual(partial["results"][0]["terms"], ["decide*"])
        short = self.search("use", "sql")  # three letters: no star, so sql does not match sqlite
        self.assertIn("matched 1 of 2 (use", " ".join(short.split()))
        self.assertNotIn("use*", short)
        overlap = self.data("deploy", "deployed")
        self.assertEqual((overlap["results"][0]["matched"], overlap["results"][0]["of"]), (2, 2))
        self.assertIn("No message matches every word exactly.", self.search("decide"))

    def test_special_characters_and_quotes(self):
        self.session().typed("say hello world")
        for words in (
            ['say "hello" (world)*'],
            ["it's", 'a "b'],
            ["NEAR/3", "OR", "AND"],
            ["foo*bar", "x:y"],
            ["--", "-x"],
        ):
            result = self.run_tabstop("search", *words)
            self.assertIn(result.returncode, (0, 2), result.stderr)
            self.assertNotIn("Traceback", result.stderr)
        data = self.data('say "hello" (world)*')
        self.assertEqual(
            data["words"],
            store_search.search_terms('say "hello" (world)*')
            and [
                w
                for w in store_search.search_terms('say "hello" (world)*')
                if w not in store_search.STOP_WORDS
            ],
        )

    def notes_session(self):
        s = self.session()
        s.typed("what shall we store it in")
        s.ai("Decided.\n\ntabstop decided: Use SQLite for the store, because it is local")
        s.ai("Noted.\n\ntabstop open: check the sqlite lock on Windows")
        return s

    def test_notes_first_and_modes(self):
        self.notes_session()
        out = self.search("sqlite")
        notes = re.search(r"(?m)^(?:Decided|To do)$", out)
        messages = re.search(r"(?m)^Messages$", out)
        self.assertLess(notes.start(), messages.start())  # the notes sit above the messages
        self.assertIn("Use SQLite for the store", out)
        data = self.data("sqlite")
        self.assertEqual(data["mode"], {"messages": "all", "notes": "all"})
        self.assertEqual(
            sorted(data["notes"][0]),
            sorted(
                ["id", "type", "text", "project", "day", "replacement_version", "matched", "of"]
            ),
        )
        partial = self.data("sqlite", "windows", "postgres")
        self.assertEqual(partial["mode"]["notes"], "partial")
        self.assertEqual(partial["mode"]["messages"], "partial" if partial["results"] else "none")
        none = self.data("zebra")
        self.assertEqual(none["mode"], {"messages": "none", "notes": "none"})

    def test_notes_only_when_the_message_is_excluded(self):
        s = self.session("script1")
        s.typed("run", origin="sdk")
        s.ai("Done.\n\ntabstop decided: Use postgres for the cache")
        data = self.data("postgres")
        self.assertEqual(data["mode"], {"messages": "none", "notes": "all"})
        out = self.search("postgres")
        note = data["notes"][0]["id"]
        self.assertRegex(out, r"(?m)^1\. Use postgres for the cache\. +today · \S+$")
        self.assertEqual(out.splitlines()[-1], f"To read a whole turn, run tabstop show {note}.")

    def test_messages_authorization_unchanged_in_fallback(self):
        self.session().typed("apple on its own")
        self.search("apple")
        self.session("s2", cwd="/work/secret").typed("banana apple secret words")
        self.search("apple")
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        scope.ignore(db, "/work/secret")
        out = self.search("apple", "banana", "cherry")
        self.assertIn("apple on its own", out)
        self.assertNotIn("secret words", out)
        self.assertNotIn("secret words", json.dumps(self.data("apple", "banana", "cherry")))

    def test_normalization_fixtures(self):
        fixtures = {
            "Café": ["cafe"],
            "foo_bar": ["foo", "bar"],
            "Привет": ["привет"],
            "漢字かな": ["漢字かな"],
            "v2": ["v2"],
            "ß": ["ß"],
            "İstanbul": None,
            "école": None,
            "snake_case_name": ["snake", "case", "name"],
            "Straße": None,
            "Ünïcode": None,
        }
        db = sqlite3.connect(":memory:")
        db.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        db.execute("CREATE VIRTUAL TABLE v USING fts5vocab(t, 'row')")
        for text, expected in fixtures.items():
            if expected is not None:
                self.assertEqual(store_search.note_tokens(text), expected, text)
            db.execute("DELETE FROM t")
            db.execute("INSERT INTO t (x) VALUES (?)", (text,))
            db.execute("INSERT INTO t (t) VALUES ('rebuild')")
            index = sorted(row[0] for row in db.execute("SELECT term FROM v"))
            self.assertEqual(
                sorted(set(store_search.note_tokens(text))),
                index,
                f"{text!r}: Python and FTS5 disagree",
            )

    def test_json_compat(self):
        s = self.session()
        s.typed("pineapple one")
        data = self.data("pineapple")
        self.assertEqual(
            list(data),
            ["version", "query", "range", "more", "results", "words", "dropped", "mode", "notes"],
        )
        self.assertEqual(
            list(data["results"][0]),
            ["id", "short_id", "project", "at", "who", "from_init", "text", "excerpt"],
        )
        self.assertEqual(data["mode"], {"messages": "all", "notes": "none"})
        self.assertEqual(data["notes"], [])
        s.typed("apple banana")
        partial = self.data("apple", "cherry")
        self.assertEqual(partial["mode"]["messages"], "partial")
        self.assertEqual(
            list(partial["results"][0])[:7],
            ["id", "short_id", "project", "at", "who", "from_init", "text"],
        )
        self.assertEqual({"matched", "of", "terms"} - set(partial["results"][0]), set())

    def test_codex_label_in_fallback_rows_and_json(self):
        self.session().typed("apple on its own")
        self.search("apple")
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        from tabstop.core.projects import project_id

        db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, text, "
            "byte) VALUES "
            "('cx-1','codex:h1:abcd',?,'/work/alpha','/work/alpha',1,"
            "'2026-11-11T10:00:00Z','you','typed','apple "
            "and banana from codex',0)",
            (project_id("/work/alpha"),),
        )
        db.execute(
            "INSERT INTO events_search (rowid, text) SELECT id, text FROM event_rows WHERE ref = "
            "'cx-1'"
        )
        exact = self.search("banana")
        self.assertRegex(exact, r"banana from codex .*codex")
        fallback = self.search("banana", "cherry")
        self.assertIn("Word matches", fallback)
        self.assertRegex(fallback, r"apple and banana from codex.* codex")
        rows = {row["id"]: row for row in self.data("banana")["results"]}
        self.assertIs(rows["cx-1"]["codex"], True)
        self.assertNotIn(
            "codex", next(row for row in self.data("apple")["results"] if row["id"] != "cx-1")
        )  # a Claude row has no such key
        partial = self.data("banana", "cherry")["results"][0]
        self.assertIs(partial["codex"], True)

    def test_no_subprocess_full_cli(self):
        self.session().typed("pineapple one")
        refuse = mock.Mock(side_effect=AssertionError("search must not start a process"))
        with (
            mock.patch.dict("os.environ", self.env),
            mock.patch("subprocess.run", refuse),
            mock.patch("subprocess.Popen", refuse),
            mock.patch("sys.argv", ["tabstop", "search", "what", "pineapple"]),
            mock.patch("sys.stdout.write"),
        ):
            main.run()
        refuse.assert_not_called()

    def test_narrow_and_escapes(self):
        s = self.session()
        s.typed("red \x1b[31mALARM\x1b[0m apple and a very long line " + "word " * 30)
        for columns in (40, 100):
            for words in (["apple"], ["apple", "banana"]):
                out = self.run_tty("search", *words, columns=columns)
                self.assertNotIn("\x1b[31mALARM", out)
                if columns == 100 and words == ["apple"]:
                    self.assertIn("ALARM", ANSI.sub("", out))
                for line in out.splitlines()[1:]:  # the heading line is not wrapped by any command
                    self.assertLessEqual(len(ANSI.sub("", line)), columns, line)


if __name__ == "__main__":
    unittest.main()


class NoteVersionMark(Screen):
    """Search shows a replaced note's newest text with no version mark, as status does."""

    def test_no_version_shows_a_mark(self):
        s = self.session()
        s.ai("x.\n\ntabstop decided: use sqlite for the store")
        s.ai("y.\n\ntabstop decided: keep the pitch short")
        self.run_tabstop("status", "alpha")
        old = self.note_id("keep the pitch short")
        s.ai(f"z.\n\ntabstop decided: keep the pitch very short, was: {old}")
        first = self.run_tabstop("search", "sqlite").stdout
        self.assertNotIn("v1", first)
        self.assertNotRegex(first, r"\(v\d\)")
        later = self.run_tabstop("search", "pitch").stdout
        self.assertRegex(later, r"(?m)^1\. keep the pitch very short\. +today · \S+$")

"""Fixes from the pre-launch sweep of every command: each test failed on the code before the fix."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import io
from unittest import mock

from fake import FakeSession
from tabstop.cli.commands import edit
from tabstop.store import connection, reader, refs
from test_cli import CliTest
from test_output import Screen
from test_scope3 import Spy


class RepeatedActions(CliTest):
    def setUp(self):
        super().setUp()
        self.session().ai("tabstop decided: hide me\ntabstop open: fix it")
        self.run_tabstop("status", "alpha", "--all")
        self.decided = self.note_id("hide me")

    def test_forgetting_a_forgotten_note_says_so_and_asks_nothing(self):
        self.run_tabstop("forget", self.decided, "--yes")
        again = self.run_tabstop("forget", self.decided, stdin="n\n")
        self.assertEqual(again.returncode, 0)
        self.assertIn("is already forgotten. Nothing was changed.", again.stdout)
        self.assertNotIn("[y/N]", again.stdout + again.stderr)

    def test_unforgetting_a_note_that_is_not_forgotten_says_so(self):
        again = self.run_tabstop("unforget", self.decided, stdin="n\n")
        self.assertEqual(again.returncode, 0)
        self.assertIn("is not forgotten. Nothing was changed.", again.stdout)
        self.assertNotIn("Brought back", again.stdout)


class EraseAsks(CliTest):
    def setUp(self):
        super().setUp()
        self.session().ai("tabstop decided: zebraword is the plan")
        self.run_tabstop("status", "alpha", "--all")
        self.ref = self.note_id("zebraword is the plan")

    def still_there(self):
        return "zebraword" in self.run_tabstop("status", "alpha", "--all").stdout

    def test_n_erases_nothing_and_the_question_shows_what_goes(self):
        result = self.run_tabstop("erase", self.ref, stdin="n\n")
        self.assertEqual(result.returncode, 0)
        self.assertRegex(
            result.stdout,
            r"It also removes message \S+ and the 1 note written in it\.\n"
            r"Erase decision \w{15}, zebraword is the plan, for good\? ",
        )
        self.assertIn("[y/N]", result.stdout)
        self.assertIn("Nothing was changed.", result.stdout)
        self.assertTrue(self.still_there())

    def test_y_erases(self):
        result = self.run_tabstop("erase", self.ref, stdin="y\n")
        self.assertIn("Erased", result.stdout)
        self.assertFalse(self.still_there())

    def test_yes_skips_the_question(self):
        result = self.run_tabstop("erase", self.ref, "--yes")
        self.assertNotIn("[y/N]", result.stdout)
        self.assertIn("Erased", result.stdout)
        self.assertFalse(self.still_there())

    def test_piped_without_a_terminal_refuses(self):
        result = self.run_tabstop("erase", self.ref, "--yes", tty=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("only when its input is a terminal", result.stderr)
        self.assertTrue(self.still_there())


class SinceLine(unittest.TestCase):
    def test_one_wording_with_zero_counts_left_out(self):
        from tabstop.render.since import since_note

        self.assertEqual(since_note(commits=2), "2 commits since this note")
        self.assertEqual(
            since_note(messages=1, commits=3), "1 message from you, 3 commits since this note"
        )
        self.assertEqual(since_note(), "nothing new since this note")
        # uncommitted files are a count of now, so they are never said to come after the note
        self.assertEqual(
            since_note(files=1, unknown="no commits yet"), "1 uncommitted file (no commits yet)"
        )
        self.assertEqual(
            since_note(messages=1, files=2),
            "1 message from you since this note, 2 uncommitted files",
        )
        self.assertEqual(
            since_note(turns=1, anchor="the newest note"), "1 turn used file tools with no note"
        )
        self.assertEqual(since_note(anchor="the newest note"), "nothing new since the newest note")


class DidYouMean(Screen):
    def test_a_near_miss_command_is_suggested_and_the_exit_code_stays_2(self):
        result = self.run_tabstop("statsu")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Did you mean tabstop status?", result.stderr)

    def test_a_far_miss_command_adds_no_line(self):
        result = self.run_tabstop("zzzzzz")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Did you mean", result.stderr)

    def test_a_far_miss_flag_adds_no_line(self):
        result = self.run_tabstop("status", "--bogus", "--all")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Did you mean", result.stderr)


class IgnoreTwice(CliTest):
    def test_a_second_ignore_says_so(self):
        folder = self.dir / "private"
        folder.mkdir()
        first = self.run_tabstop("ignore", str(folder))
        self.assertIn("kept out    for good, and nothing new from it is stored", first.stdout)
        again = self.run_tabstop("ignore", str(folder))
        self.assertEqual(again.returncode, 0)
        self.assertIn("is already ignored. Nothing was changed.", again.stdout)
        self.assertNotIn("kept out", again.stdout)


class ErasePreview(Spy):
    """What the erase question shows is authorized like `show`, and says everything the erase will
    delete."""

    def erase(self, ref, answer="n\n", yes=False):
        out = io.StringIO()
        with (
            mock.patch("sys.stdout", out),
            mock.patch("builtins.input", lambda prompt="": (out.write(prompt), answer)[1]),
        ):
            edit.correct(self.db, "erase", ref, yes)
        return out.getvalue()

    def hidden_note(self):
        fake = self.talk(self.shop, "a1", "alpha")
        fake.ai("intro line PROSE-OK\ntabstop[beta] decided: SENTINEL-NOTE")
        reader.read_all(self.db, self.root)
        return self.db.execute(
            "SELECT ref FROM note_rows WHERE text LIKE 'SENTINEL-NOTE%'"
        ).fetchone()[0]

    def check_hidden(self, out, asked=True):
        self.assertNotIn("SENTINEL", out)
        if asked:  # the question names the record without its text
            self.assertIn("Erase record that is not shown, for good? ", out)

    def test_a_note_addressed_to_an_excluded_project_never_prints_its_message(self):
        ref = self.hidden_note()
        self.assertTrue(refs.eligible_ref(self.db, ref))
        self.check_hidden(self.erase(ref, "n\n"))
        self.check_hidden(self.erase(ref, "y\n"), asked=True)

    def test_a_message_that_is_only_a_hidden_note_does_not_quote_it(self):
        fake = self.talk(self.shop, "a1", "alpha")
        fake.ai("tabstop[beta] decided: SENTINEL-NOTE")
        reader.read_all(self.db, self.root)
        ref = self.db.execute(
            "SELECT ref FROM note_rows WHERE text LIKE 'SENTINEL-NOTE%'"
        ).fetchone()[0]
        self.check_hidden(self.erase(ref))

    def test_the_same_with_yes(self):
        self.check_hidden(self.erase(self.hidden_note(), "", True), asked=False)

    def test_the_preview_names_the_whole_message_and_how_many_notes_go_with_it(self):
        fake = self.talk(self.shop, "a1", "alpha")
        fake.ai("the plan paragraph\ntabstop decided: use sqlite\ntabstop open: write docs")
        reader.read_all(self.db, self.root)
        ref = self.db.execute("SELECT ref FROM note_rows WHERE text = 'use sqlite'").fetchone()[0]
        out = self.erase(ref)
        self.assertRegex(out, r"^It also removes message \S+ and the 2 notes written in it\.\n")
        self.assertRegex(out, r"Erase decision \w{15}, use sqlite, for good\? ")

    def test_the_allowed_message_prose_shows_but_never_the_hidden_note(self):
        ref = self.hidden_note()
        out = self.erase(ref)
        self.assertRegex(out, r"^It also removes message \S+ and the 1 note written in it\.\n")
        self.assertNotIn("SENTINEL", out)


class ForgetPreview(Spy):
    def forget(self, ref, answer, command="forget"):
        out = io.StringIO()
        with (
            mock.patch("sys.stdout", out),
            mock.patch("builtins.input", lambda prompt="": (out.write(prompt), answer)[1]),
        ):
            edit.correct(self.db, command, ref, False)
        return out.getvalue()

    def test_an_unauthorized_note_is_never_quoted_by_the_forget_question(self):
        fake = self.talk(self.shop, "a1", "alpha")
        fake.ai("tabstop[unknown] decided: SENTINEL-F")
        reader.read_all(self.db, self.root)
        ref = self.db.execute("SELECT ref FROM note_rows WHERE text LIKE 'SENTINEL-F%'").fetchone()[
            0
        ]
        for answer in ("n\n", "y\n"):
            self.assertNotIn("SENTINEL", self.forget(ref, answer), answer)


class UnforgetKeepsItsChecks(CliTest):
    def test_unforget_of_a_message_still_refuses_and_suggests_erase(self):
        full = "12345678-aaaa-bbbb-cccc-1234567890ab"
        FakeSession(self.root, "s1", cwd="/work/alpha").typed("a message", uuid=full)
        self.run_tabstop("status", "alpha", "--all")
        result = self.run_tabstop("unforget", "12345678", "--yes")
        self.assertEqual(result.returncode, 2)
        self.assertIn("only erase can act on a message", result.stderr)

    def test_a_ref_two_records_share_is_refused_even_for_a_no_op(self):
        full = "12345678-aaaa-bbbb-cccc-1234567890ab"
        FakeSession(self.root, "s1", cwd="/work/alpha").typed("a message", uuid=full)
        self.run_tabstop("status", "alpha", "--all")
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, text, "
            "byte) "
            "SELECT ref, 'other', project, root, cwd, 9, at, who, how, 'a different message', 1 "
            "FROM event_rows WHERE ref = ?",
            (full,),
        )
        db.commit()
        for command in ("forget", "unforget"):
            result = self.run_tabstop(command, full, "--yes")
            self.assertEqual(result.returncode, 2, command)
            self.assertIn("belongs to two different records", result.stderr)


class HelpText(CliTest):
    def test_show_help_says_a_note_id_works_too(self):
        text = self.run_tabstop("show", "--help").stdout
        self.assertIn("search or status", text)


if __name__ == "__main__":
    unittest.main()

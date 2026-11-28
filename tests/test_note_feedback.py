"""A note that has no effect, a note line that could not count, and a note that breaks the note
style reach their writer on the very next prompt, with the reason and the fix, and only once."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from tabstop.core import textclean
from tabstop.core.notes import note_ref
from test_hook_path import HookBase

INTRO = "IDs of the notes you just wrote"


class Feedback(HookBase):
    def turn(self, fake, db, reply):
        fake.ai(reply)
        self.stop(fake)
        fake.typed("next")
        return self.prompt(db, fake)

    def started(self):
        fake = self.fake("s1")
        fake.typed("go")
        made = fake.ai("Ok.\ntabstop decided: use sqlite, because it is local.")
        db = self.store()
        self.prompt(db, fake)
        fake.typed("next")
        return fake, db, note_ref("decided", made, 0)


    def test_a_note_for_an_unknown_project_is_explained(self):
        fake, db, _ = self.started()
        text = self.turn(fake, db, "Ok.\ntabstop[nobody] decided: keep it short.")
        self.assertIn("had no effect", text)
        self.assertIn("names nobody, which is not one known project", text)
        self.assertIn("Name a project Tabstop knows", text)


    def test_the_prompt_never_teaches_a_retired_tag(self):
        fake, db, _ = self.started()
        text = self.turn(fake, db, "Ok.\ntabstop decided: Keep it small, because it is simple.")
        self.assertIn("was:", text)
        for word in ("done:", "todo", "idea", "dropped"):
            self.assertNotIn(word, text)

    def test_a_note_aimed_at_a_retired_one_is_not_said_to_replace_it(self):
        fake, db, _ = self.started()
        old = self.turn(fake, db, "tabstop todo: Wire the zebra exporter.")
        ref = [r[0] for r in db.execute("SELECT ref FROM note_rows WHERE text LIKE 'Wire%'")][0]
        text = self.turn(fake, db, f"tabstop decided: Ship it, was: {ref}")
        self.assertNotIn(ref, text)
        self.assertNotIn("replaces", text)

    def test_a_retired_line_is_never_a_problem(self):
        fake, db, _ = self.started()
        text = self.turn(
            fake, db, "tabstop todo: Wire the zebra exporter.\nThen words after it.\ntabstop idea:"
        )
        for word in ("zebra", "todo", "idea", "did not count"):
            self.assertNotIn(word, text)

    def test_clock_times_code_and_file_lines_are_not_style_breaks(self):
        for text in (
            "Tests passed at 17:08 on 2026-11-26T10:00",
            "Run `tabstop done: o1` to close it",
            "Docs live at https://example.com/a",
        ):
            with self.subTest(text=text):
                self.assertEqual(textclean.flags(text, "decided"), [])


    def test_a_reply_whose_note_you_forgot_never_sends_its_bad_line_back(self):
        from tabstop.store import actions

        fake, db, _ = self.started()
        kept = "tabstop decided: keep sqlite, because it is local."
        for reply in (
            f"Ok.\ntabstop open SENTINEL words\n{kept}",
            f"tabstop todo: SENTINEL early\nMore prose.\n{kept}",
        ):
            with self.subTest(reply=reply):
                made = fake.ai(reply)
                self.stop(fake)
                (ref,) = db.execute(
                    "SELECT ref FROM note_rows WHERE event_ref = ? AND type = 'decided'", (made,)
                ).fetchone()
                actions.forget(db, ref)
                db.commit()
                fake.typed("next")
                text = self.prompt(db, fake)
                self.assertNotIn("SENTINEL", text)

    def test_a_refused_line_never_echoes_a_credential(self):
        fake, db, _ = self.started()
        token = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
        for reply in (f"Ok.\ntabstop open {token}", f"tabstop todo: {token}\nMore prose."):
            with self.subTest(reply=reply[:12]):
                self.assertNotIn(token, self.turn(fake, db, reply))

    def test_a_refused_line_hides_a_short_secret_named_by_its_key(self):
        fake, db, _ = self.started()
        for secret in (
            "password=hunter2",
            "token: zqv",
            "api_key=xq1",
            "Authorization: Bearer zqvwk",
        ):
            for reply in (f"Ok.\ntabstop open {secret}", f"tabstop todo: {secret}\nMore prose."):
                with self.subTest(reply=reply):
                    text = self.turn(fake, db, reply)
                    self.assertNotIn(secret.split("=")[-1].split(": ")[-1], text)

    def test_a_good_note_gives_no_feedback(self):
        fake, db, decided = self.started()
        text = self.turn(fake, db, f"Ok.\ntabstop decided: use postgres, was: {decided}")
        self.assertIn(INTRO, text)
        self.assertNotIn("had no effect", text)
        self.assertNotIn("note style", text)
        self.assertNotIn("did not count", text)

    def test_style_breaks_are_flagged_and_the_note_stays_as_written(self):
        fake, db, _ = self.started()
        text = self.turn(
            fake,
            db,
            "Ok.\ntabstop decided: You may want this: a thing; with a semicolon\n"
            "tabstop decided: " + " ".join(["word"] * 22),
        )
        self.assertIn(INTRO, text)
        breaks = "a colon inside the sentence, a semicolon and the opening words You may"
        self.assertIn(breaks, text)
        self.assertIn("22 words, more than 20", text)
        self.assertEqual(
            db.execute("SELECT text FROM note_rows WHERE text LIKE 'You may%'").fetchone()[0],
            "You may want this: a thing; with a semicolon",
        )
    def test_a_line_that_could_not_count_is_explained(self):
        fake, db, _ = self.started()
        text = self.turn(fake, db, "Ok.\ntabstop decided:\ntabstop decided: write the docs")
        self.assertIn("could not read your note line `tabstop decided:`", text)
        self.assertIn("now, decided or rule", text)
        text = self.turn(fake, db, "tabstop decided: early line\nThen more prose after it.")
        self.assertIn("was not at the end of the reply", text)


class ProblemScreens(unittest.TestCase):
    """Every screen that shows a problem's line uses the same secret filter."""

    def test_status_review_and_card_hide_a_short_secret(self):
        from tabstop.core.viewtypes import Finding
        from tabstop.render import card, facts

        for secret in (
            "password=hunter2",
            "token: zqv",
            "api_key=xq1",
            "Authorization: Bearer zqvwk",
        ):
            finding = Finding("p", "bad-line", f"tabstop open {secret}")
            value = secret.split("=")[-1].split(": ")[-1]
            with self.subTest(secret=secret):
                self.assertNotIn(value, facts.problem_text(finding))
                self.assertNotIn(value, "\n".join(card._problem_block([finding], 1, "p")))


if __name__ == "__main__":
    unittest.main()

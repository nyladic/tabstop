"""A forgotten note's line stays out of every message excerpt, in text and in JSON.

docs/privacy.md promises a forgotten item does not appear. A note is written as a line at the end
of an AI reply, so the reply's own text holds it too. Each reader of message text is run here.
"""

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
from fake import FakeSession
from test_contract_json import RECENT, Contract

GONE = "launch on Friday with quokka"
KEPT = "ship the kept thing"
LOOKALIKE = "we should launch on Friday if the plan holds"


class ForgottenNotesInMessages(Contract):
    def setUp(self):
        super().setUp()
        self.talk(
            "forgetsession",
            "/work/shop",
            "Here is the zebra plan.",
            LOOKALIKE,
            "tabstop decided: " + GONE,
            "tabstop decided: " + KEPT,
        )
        self.run_tabstop()
        self.stored = self.store("SELECT ref FROM event_rows WHERE how = 'reply'")[0][0]
        self.reply = re.sub(r"[^a-z0-9]", "", self.stored)  # the contract prints it this way
        self.note = self.ref_of("shop", "decided", GONE)

    def outputs(self):
        run = self.run_tabstop
        found = {}
        for label, args in {
            "show": ("show", "--", self.stored),
            "show json": ("show", "--json", "--", self.reply),
            "show rich": ("show", "--json", "--rich", "--", self.stored),
            "search": ("search", "--", "zebra"),
            "search json": ("search", "--json", "--", "zebra"),
            "search rich": ("search", "--json", "--rich", "--", "zebra"),
            "search note word": ("search", "--", "quokka"),
            "search note word json": ("search", "--json", "--", "quokka"),
            "search note word rich": ("search", "--json", "--rich", "--", "quokka"),
        }.items():
            found[label] = run(*args).stdout
        return found

    def test_a_forgotten_note_line_is_in_no_message_text_and_the_rest_stays(self):
        before = self.outputs()
        self.assertIn(GONE, before["show json"])  # the note is visible until it is forgotten
        self.run_tabstop("forget", self.note, "--yes")
        after = self.outputs()
        for label, out in after.items():
            with self.subTest(label):
                self.assertNotIn("tabstop decided: " + GONE, out)
                self.assertNotIn("decided: " + GONE, out)
                if "note word" not in label:  # those echo the query
                    self.assertNotIn("quokka", out)
        for label in ("show", "show json", "show rich"):
            with self.subTest(label):
                self.assertIn(KEPT, after[label])  # the other note line stays
                self.assertIn("zebra plan", after[label])
                self.assertIn(LOOKALIKE, after[label])  # an ordinary sentence is not a note line
        doc = json.loads(after["show json"])
        self.assertTrue(doc["truncated"])
        for label in ("search note word json", "search note word rich"):
            self.assertEqual(json.loads(after[label]).get("total", 0), 0, label)
            self.assertEqual(json.loads(after[label]).get("results", []), [], label)
        self.assertNotIn("1 message", after["search note word"])
        # forgetting is undone, the line is back
        self.run_tabstop("unforget", self.note, "--yes")
        self.assertIn(GONE, self.outputs()["show json"])

    def test_two_forgotten_notes_and_a_note_that_is_the_whole_reply(self):
        s = FakeSession(self.root, "secondsession", cwd="/work/shop", at=RECENT)
        s.typed("another question")
        s.ai("tabstop decided: only line quokka")
        self.run_tabstop()
        for text in ("only line quokka", GONE, KEPT):
            self.run_tabstop("forget", self.ref_of("shop", "decided", text), "--yes")
        for args in (
            ("show", "--json", "--", "secondsession2"),
            ("search", "--json", "--", "zebra"),
        ):
            out = self.run_tabstop(*args).stdout
            for gone in ("quokka", GONE, KEPT):
                self.assertNotIn(gone, out)
        shown = json.loads(self.run_tabstop("show", "--json", "--", "secondsession2").stdout)
        self.assertEqual([t["who"] for t in shown["turn"]], ["you"])
        self.assertTrue(shown["truncated"])

    def test_nothing_is_cut_when_no_note_is_forgotten(self):
        doc = json.loads(self.outputs()["show json"])
        self.assertFalse(doc["truncated"])
        self.assertIn(GONE, json.dumps(doc))


if __name__ == "__main__":
    unittest.main()

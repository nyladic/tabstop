"""A forgotten or erased note stays out of every history a note's `show` prints.

docs/privacy.md promises a forgotten item does not appear. A newer note's history lists the notes
it replaced, so each reader of that history is run here, with a chain of three and a lookalike.
"""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_contract_json import Contract

OLD = "fee is 30 quokka"
MID = "fee is 40 quokka"
NEW = "fee is 50 zebra"
LOOK = "fee is 300 quokka"  # shares a prefix with the first, is not in the chain


class ForgottenInHistory(Contract):
    def setUp(self):
        super().setUp()
        self.talk(
            "firstsession", "/work/shop", f"tabstop decided: {OLD}", f"tabstop decided: {LOOK}"
        )
        self.run_tabstop()
        self.old = self.ref_of("shop", "decided", OLD)
        self.look = self.ref_of("shop", "decided", LOOK)
        self.talk("secondsession", "/work/shop", f"tabstop decided: {MID}, was: {self.old}")
        self.run_tabstop()
        self.mid = self.ref_of("shop", "decided", MID)
        self.talk("thirdsession", "/work/shop", f"tabstop decided: {NEW}, was: {self.mid}")
        self.run_tabstop()
        self.new = self.ref_of("shop", "decided", NEW)

    def outputs(self, ref):
        run = self.run_tabstop
        return {
            "text": run("show", "--", ref).stdout,
            "json": run("show", "--json", "--", ref).stdout,
            "rich": run("show", "--json", "--rich", "--", ref).stdout,
            "whats-new": run("whats-new", "--json").stdout,
        }

    def test_both_are_in_the_history_until_one_is_forgotten(self):
        for label, out in self.outputs(self.new).items():
            if label in ("whats-new", "json"):
                continue
            with self.subTest(label):
                self.assertIn("quokka", out)

    def test_a_forgotten_predecessor_is_in_no_history_and_the_rest_stays(self):
        self.run_tabstop("forget", self.old, "--yes")
        for label, out in self.outputs(self.new).items():
            with self.subTest(label):
                self.assertNotIn(OLD, out)
        for label in ("text", "rich"):
            with self.subTest(label):
                self.assertIn(MID, self.outputs(self.new)[label])
        rows = json.loads(self.outputs(self.new)["rich"])["history"]
        self.assertNotIn(self.old, json.dumps(rows))  # not as a row and not as a link
        self.assertEqual(sorted(row["id"] for row in rows), sorted([self.mid, self.new]))
        self.assertEqual([row["replaces"] for row in rows if row["id"] == self.mid], [[]])

    def test_a_forgotten_middle_note_cuts_the_chain_and_marks_it_truncated(self):
        self.run_tabstop("forget", self.mid, "--yes")
        for label, out in self.outputs(self.new).items():
            with self.subTest(label):
                self.assertNotIn("fee is 40", out)  # the new note's own line still names its target
        rows = json.loads(self.outputs(self.new)["rich"])["history"]
        self.assertEqual([row["id"] for row in rows], [self.new])
        self.assertTrue(
            json.loads(self.run_tabstop("show", "--json", "--", self.new).stdout)["truncated"]
        )

    def test_a_forgotten_newer_note_marks_its_predecessors_history_truncated(self):
        self.run_tabstop("forget", self.new, "--yes")
        doc = json.loads(self.run_tabstop("show", "--json", "--", self.mid).stdout)
        self.assertTrue(doc["truncated"])
        self.assertNotIn("fee is 50", json.dumps(doc))
        self.run_tabstop("unforget", self.new, "--yes")
        doc = json.loads(self.run_tabstop("show", "--json", "--", self.mid).stdout)
        self.assertFalse(doc["truncated"])

    def test_an_erased_predecessor_is_in_no_history(self):
        self.run_tabstop("erase", self.old, "--yes")
        for label, out in self.outputs(self.new).items():
            with self.subTest(label):
                self.assertNotIn(OLD, out)
                self.assertNotIn(self.old, out)

    def test_a_forgotten_lookalike_changes_nothing_and_brought_back_returns(self):
        self.run_tabstop("forget", self.look, "--yes")
        self.assertIn(OLD, self.outputs(self.new)["text"])
        self.run_tabstop("forget", self.old, "--yes")
        self.run_tabstop("unforget", self.old, "--yes")
        self.assertIn(OLD, self.outputs(self.new)["text"])

    def test_a_direct_show_of_a_forgotten_note_says_it_is_forgotten(self):
        self.run_tabstop("forget", self.old, "--yes")
        for args in (
            ("show", "--", self.old),
            ("show", "--json", "--", self.old),
            ("show", "--json", "--rich", "--", self.old),
        ):
            with self.subTest(args):
                run = self.run_tabstop(*args)
                out = run.stdout + run.stderr
                self.assertNotIn(OLD, out)
                self.assertIn(
                    "unknown_id"
                    if args[:2] == ("show", "--json") and "--rich" not in args
                    else "forgotten",
                    out,
                )

    def test_a_forgotten_note_of_an_ignored_folder_is_refused_as_unknown(self):
        folder = self.real("elsewhere")
        (Path(folder) / ".git").mkdir(exist_ok=True)
        self.talk("ignoredsession", folder, "tabstop decided: zed rule")
        self.run_tabstop()
        ref = self.ref_of("elsewhere", "decided", "zed rule")
        self.run_tabstop("forget", ref, "--yes")
        shown = self.run_tabstop("show", "--", ref)
        self.assertIn("forgotten", shown.stdout + shown.stderr)  # in scope, so it says so
        self.run_tabstop("ignore", folder)
        out = self.run_tabstop("show", "--", ref)
        self.assertNotIn("forgotten", out.stdout + out.stderr)


if __name__ == "__main__":
    unittest.main()

"""Every home folder shape in one corpus. Linux, macOS, WSL and Windows paths and named shell
homes sit together on mixed lines, repeated on one line, inside quotes and JSON, beside
lookalikes that must stay as they are. Names and paths are built from parts at run time."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tabstop.core import textclean

ANN = "an" + "n"
LEE = "Le" + "e"
ANN_LEE = f"{ANN} {LEE}"
ALICE = "ali" + "ce"
BOB = "bo" + "b"
NAMES = (ANN, LEE, ALICE, BOB)
BS = chr(92)
USERS = "Us" + "ers"
LOW = "us" + "ers"
HOME = "ho" + "me"


def win(drive: str, users: str, name: str, *rest: str) -> str:
    return drive + chr(58) + BS + users + BS + name + "".join(BS + part for part in rest)


class HomeCorpus(unittest.TestCase):
    def assertHidden(self, text: str, want: str):
        got = textclean.home(text)
        self.assertEqual(got, want)
        for name in NAMES:
            self.assertNotIn(name, got)
        self.assertEqual(textclean.home(got), got)  # a second pass changes nothing

    def test_named_shell_home(self):
        self.assertHidden(f"cd ~{ALICE}/project now", "cd ~/project now")
        self.assertHidden(f"cp ~{ALICE}/a ~{BOB}/b", "cp ~/a ~/b")
        self.assertHidden(f"'~{ALICE}/x' and \"~{BOB}/y\"", "'~/x' and \"~/y\"")
        self.assertHidden(f"~{ALICE}.x-y/z", "~/z")

    def test_windows_case_and_spaces(self):
        self.assertHidden(win("C", LOW, ALICE, "repo"), "~" + BS + "repo")
        self.assertHidden(win("C", USERS, ANN_LEE), "~")
        self.assertHidden("open " + win("C", USERS, ANN_LEE), "open ~")
        self.assertHidden("in " + win("C", USERS, ANN_LEE) + ".", "in ~.")
        self.assertHidden("see '" + win("C", USERS, ANN_LEE) + "'", "see '~'")
        self.assertHidden(win("d", USERS.upper(), ANN_LEE, "x"), "~" + BS + "x")
        self.assertHidden(f"/mnt/c/{LOW}/{ANN_LEE}/x", "~/x")

    def test_mixed_lines(self):
        lines = {
            f"/{HOME}/{ALICE}/a and /{USERS}/{BOB}/b and ~{ALICE}/c": "~/a and ~/b and ~/c",
            f"/mnt/c/{USERS}/{ANN_LEE}/a then " + win("C", LOW, BOB, "b"): "~/a then ~" + BS + "b",
            win("C", USERS, ANN_LEE, "a") + " " + win("C", USERS, ANN_LEE, "a"): "~"
            + BS
            + "a ~"
            + BS
            + "a",
            f"/{HOME}/{ALICE}/x /{HOME}/{ALICE}/x": "~/x ~/x",
        }
        for text, want in lines.items():
            with self.subTest(text):
                self.assertHidden(text, want)

    def test_json_and_quotes(self):
        doc = {
            "a": f"~{ALICE}/p",
            "b": [win("C", LOW, ALICE, "r").replace(BS, "/"), f"/{HOME}/{BOB}/q"],
        }
        shown = textclean.home(json.dumps(doc))
        for name in NAMES:
            self.assertNotIn(name, shown)
        self.assertEqual(json.loads(shown), {"a": "~/p", "b": ["~/r", "~/q"]})
        more = textclean.home(json.dumps({"p": win("C", USERS, ANN_LEE), "s": "ok"}))
        self.assertEqual(json.loads(more), {"p": "~", "s": "ok"})
        escaped = textclean.home(json.dumps({"p": win("C", USERS, ANN_LEE, "x")}))
        for name in NAMES:
            self.assertNotIn(name, escaped)

    def test_a_name_with_a_space_ends_at_a_closing_mark(self):
        self.assertHidden("(" + win("C", USERS, ANN_LEE) + ") ok", "(~) ok")
        self.assertHidden("a [" + win("C", USERS, ANN_LEE) + "], b", "a [~], b")

    def test_marks_inside_a_name(self):
        surname = "O" + chr(39) + "Brien"
        self.assertHidden(win("C", USERS, f"{ANN} {surname}", "f"), "~" + BS + "f")
        self.assertHidden(win("C", USERS, f"{ANN} ({LEE}) {BOB}", "f"), "~" + BS + "f")
        self.assertHidden("at " + win("C", USERS, f"{ANN} ({LEE})") + ".", "at ~.")
        self.assertHidden(f"cd ~{ALICE}\u00e9/p", "cd ~/p")
        self.assertHidden("cd ~\u00e9" + f"{ALICE}/p", "cd ~/p")

    def test_a_closing_bracket_inside_a_windows_name(self):
        name = f"{ANN} [Work] {LEE}"
        self.assertHidden(win("C", USERS, name, "f"), "~" + BS + "f")
        self.assertHidden("at " + win("C", USERS, f"{ANN} [Work]"), "at ~")
        self.assertHidden(
            win("C", USERS, name, "a") + " and " + win("D", USERS, f"{BOB} [x]", "b"),
            "~" + BS + "a and ~" + BS + "b",
        )

    def test_a_spaced_name_before_a_mark_and_an_apostrophe_name(self):
        surname = "O" + chr(39) + "Brien"
        for root in (USERS, HOME):
            with self.subTest(root):
                self.assertHidden(f"/{root}/{ANN} {LEE}, thanks", "~, thanks")
                self.assertHidden(f"/{root}/{ANN} {LEE}! ok", "~! ok")
                self.assertHidden(f"/{root}/{ANN} {LEE}; ok", "~; ok")
                self.assertHidden(f"/{root}/{surname}/x", "~/x")
                self.assertHidden(f"/{root}/{surname}", "~")
                self.assertHidden(f"/{root}/{surname}, ok", "~, ok")
                self.assertHidden(f"/{root}/{ANN} {surname}, ok", "~, ok")
        self.assertHidden(
            f"/{USERS}/{ANN} {LEE}, and /{HOME}/{surname}/x and ~{ALICE}{chr(39)}b/y",
            "~, and ~/x and ~/y",
        )

    def test_lookalikes_stay(self):
        same = (
            "plain ~/project and ~ alone and ~+ and ~- here",
            "approx ~5 minutes and ~/x",
            "ish ~ok and ~word but no path",
            f"a/~{ALICE}/x and x~{ALICE}/y",
            "~5/x",
            f"{USERS}" + BS + "x and D" + chr(58) + BS + "data" + BS + USERS + BS + "x",
            "C" + chr(58) + BS + "Program Files" + BS + "x",
            f"/mnt/data/{USERS}",
            f"/{HOME}work/x and /{HOME}",
            "it" + chr(39) + "s fine and 5" + chr(39) + "s",
        )
        for text in same:
            with self.subTest(text):
                self.assertEqual(textclean.home(text), text)


if __name__ == "__main__":
    unittest.main()

"""How reports, status and IDs read on a screen: the report's layout, short message IDs, and no
(from init) noise."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import io
import json
import sys
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tabstop.render import card
from tabstop.render import text as render_text
from tabstop.store import connection
from test_cli import RECENT
from test_output import Screen, plain

TODAY = date(2026, 11, 11)
NOW = datetime(2026, 11, 11, 12, 0, tzinfo=timezone.utc)
COVERAGE = {
    "messages": 0,
    "sent_messages": 0,
    "replies": 0,
    "sent_replies": 0,
    "notes": 0,
    "sent_notes": 0,
    "shortened": 0,
    "dropped": 0,
}
UUID = "3f2b8c1e-9a47-4d0e-8b55-1c2d3e4f5a6b"

RECENT_ISO = RECENT.isoformat().replace("+00:00", "Z")


def note(kind, text, status="standing", ref=None, day=4):
    return {
        "ref": ref or f"{kind[0]}{abs(hash(text)) % 10**8:08d}",
        "type": kind,
        "text": text,
        "status": status,
        "at": datetime(2026, 11, day, 10, 0, tzinfo=timezone.utc).isoformat(),
        # an imported note comes from the session named after its init file
        "session": "init-alpha" if text.startswith("(from init)") else "s1",
    }


def entry(
    notes=(), points=None, commits=0, tests=None, day=date(2026, 11, 4), name="alpha", sessions=2
):
    return {
        "project": name,
        "name": name,
        "day": day,
        "points": points,
        "coverage": dict(COVERAGE),
        "frozen": False,
        "newer": 0,
        "made_at": "",
        "facts": {
            "sessions": sessions,
            "session_ids": [f"s{n}" for n in range(sessions)],
            "messages": 4,
            "edits": 1,
            "notes": list(notes),
        },
        "commits": [
            {"sha": f"abc{n:04d}", "subject": f"Commit subject {n}"} for n in range(commits)
        ],
        "tests": tests
        or {"passed": 0, "failed": 0, "unclear": 0, "ended_failing": [], "failed_runs": []},
    }









class ShortIds(Screen):
    def hit(self, uuid=UUID, text="the secret word is pineapple"):
        fake = self.session()
        fake.typed(text, uuid=uuid)
        fake.ai("ok")

    def test_search_shows_the_first_eight_characters_of_a_message_id(self):
        self.hit()
        row = self.run_tabstop("search", "pineapple").stdout.splitlines()[2]
        self.assertRegex(row, r"^alpha +asked +.* +3f2b8c1e +(today|yesterday|\d+ \w{3})$")
        self.assertNotIn(UUID, row)

    def test_the_show_hint_is_short(self):
        self.hit()
        self.assertIn(
            "To read a whole turn, run tabstop show 3f2b8c1e.\n",
            self.run_tabstop("search", "pineapple").stdout + "\n",
        )

    def test_json_keeps_the_full_id_and_adds_a_short_one(self):
        self.hit()
        found = json.loads(self.run_tabstop("search", "pineapple", "--json", "--rich").stdout)[
            "results"
        ][0]
        self.assertEqual((found["id"], found["short_id"]), (UUID, "3f2b8c1e"))

    def test_show_accepts_a_prefix_of_six_or_more(self):
        self.hit()
        for prefix in ("3f2b8c", "3f2b8c1e", UUID):
            self.assertIn("pineapple", self.run_tabstop("show", prefix).stdout, prefix)

    def test_five_characters_are_not_enough(self):
        self.hit()
        self.assertNotEqual(self.run_tabstop("show", "3f2b8").returncode, 0)

    def test_an_ambiguous_prefix_lists_the_matches_and_a_next_step(self):
        self.hit()
        self.hit(uuid="3f2b8c1e-0000-4d0e-8b55-aaaaaaaaaaaa", text="pineapple again")
        done = self.run_tabstop("show", "3f2b8c")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("starts 2 IDs", done.stderr)
        self.assertIn("3f2b8c1e-0", done.stderr)
        self.assertIn("more characters", " ".join(done.stderr.split()))

    def test_erase_takes_a_prefix(self):
        self.hit()
        self.assertEqual(self.run_tabstop("erase", "3f2b8c1e", "--yes").returncode, 0)
        self.assertIn("Nothing matches", self.run_tabstop("search", "pineapple").stdout)



class FromInit(Screen):
    def setUp(self):
        super().setUp()
        self.session().typed("go")
        # a real init import, as `tabstop init` writes it, in a file named after the project
        lines = (
            "tabstop state: (from init) building the reader\ntabstop open: (from init) write the "
            "docs\ntabstop rule: (from init) never stash"
        )
        entry = {
            "type": "assistant",
            "uuid": "init-alpha",
            "timestamp": RECENT_ISO,
            "cwd": "/work/alpha",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "Kept by the user from tabstop init.\n\n" + lines}
                ],
            },
        }
        path = self.db_path.parent / "imports" / "alpha" / "init-alpha.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(entry) + "\n")


    def test_the_card_does_not_show_it(self):
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        self.run_tabstop("status", "alpha")
        self.assertNotIn("from init", card.card(db, "alpha"))



    def test_the_stored_text_keeps_it(self):
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        self.run_tabstop("status", "alpha")
        self.assertEqual(
            db.execute("SELECT text FROM notes WHERE type = 'open'").fetchone()["text"],
            "(from init) write the docs",
        )


class StatusLook(Screen):
    def test_a_long_state_hangs_under_its_first_line(self):
        self.session().ai("tabstop state: " + "word " * 40)
        lines = plain(self.run_tty("status", "alpha", columns=60)).splitlines()
        starts = [n for n, line in enumerate(lines) if line.startswith("now         - word")]
        self.assertTrue(starts, lines)
        start = starts[0]
        rows = lines[start : start + 3]
        self.assertTrue(all(row.startswith(" " * 14 + "w") for row in rows[1:]), rows)


if __name__ == "__main__":
    unittest.main()

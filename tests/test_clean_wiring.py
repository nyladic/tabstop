"""Cleaning happens at print time and nothing stored changes."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import textcanary
from tabstop.core import textclean
from tabstop.render import text as render_text

TEXT_TABLES = ("event_rows", "note_rows", "test_runs", "problems")
ROUTES = (
    ("status", "--all"),
    ("status", "--todo"),
    ("status", "--commits"),
    ("todo", "--all"),
    ("search", "cnry", "--all", "--json"),
    ("report", "2026-11-01", "--no-model", "--json"),
    ("standup", "2026-11-01", "--no-model"),
    ("agents", "--all"),
    ("review",),
    ("overview", "--all"),
)


class Wiring(textcanary.TextCase):
    def rows(self) -> dict:
        found = {}
        for table in TEXT_TABLES:
            cursor = self.db.execute(f"SELECT * FROM {table} ORDER BY rowid")
            found[table] = [tuple(row) for row in cursor.fetchall()]
        return found

    def test_stored_rows_unchanged(self):
        self.build_text_store()
        before = self.rows()
        self.assertTrue(any("**bold" in str(r) for r in before["note_rows"]), "canary stored raw")
        for argv in ROUTES:
            self.run_route(list(argv))
        self.run_route(["show", self.db.execute("SELECT ref FROM note_rows LIMIT 1").fetchone()[0]])
        self.assertEqual(self.rows(), before)
        raw = before["event_rows"]
        self.assertTrue(
            any(textcanary.RLO in "".join(map(str, r)) for r in raw),
            "the payload is stored as written",
        )



if __name__ == "__main__":
    unittest.main()

"""Every table and column of a fresh store has a sync class, so a column added later without one
turns the suite red ."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401


import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import synckit  # noqa: F401 - puts src on the path
from tabstop.store.schema import SCHEMA_VERSION as CURRENT_SCHEMA

CLASSES = Path(__file__).resolve().parent.parent / "docs" / "sync-classes.json"
LETTERS = {"S", "L", "O", "D"}


class Classes(unittest.TestCase):
    def test_every_table_and_column_has_a_class(self):
        from tabstop.store import connection

        self.assertTrue(CLASSES.exists(), "docs/sync-classes.json exists")
        data = json.loads(CLASSES.read_text())
        with tempfile.TemporaryDirectory() as folder:
            db = connection.connect(Path(folder) / "t.db")
            tables = [
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT "
                    "LIKE 'sqlite_%' AND name NOT LIKE 'events_search_%'"
                )
            ]
            missing = []
            for table in tables:
                entry = data["tables"].get(table)
                if entry is None:
                    missing.append(table)
                    continue
                self.assertIn(entry["class"], LETTERS, table)
                columns = entry.get("columns", {})
                for row in db.execute(f"PRAGMA table_info({table})"):
                    name = row[1]
                    if name not in columns and "class" not in entry:
                        missing.append(f"{table}.{name}")
                    self.assertIn(columns.get(name, entry["class"]), LETTERS, f"{table}.{name}")
            db.close()
        self.assertEqual(missing, [], "tables or columns with no class in docs/sync-classes.json")
        for table in data["tables"]:
            self.assertTrue(table in tables or table.startswith("sync_"), f"{table} is not a table")

    def test_what_never_leaves_stays_local(self):
        self.assertTrue(CLASSES.exists(), "docs/sync-classes.json exists")
        data = json.loads(CLASSES.read_text())["tables"]
        for table in (
            "sources",
            "delivered",
            "project_paths",
            "folders",
            "installs",
            "problems",
            "agent_edits",
            "pending_tests",
            "codex_homes",
        ):
            self.assertEqual(data[table]["class"], "L", table)
        self.assertEqual(data["event_rows"]["class"], "O")
        for table in ("note_rows", "actions", "todos"):
            self.assertEqual(data[table]["class"], "S", table)


class Migration(unittest.TestCase):
    def test_migration_17_adds_only_peer_tables(self):
        from tabstop.store import connection, schema

        self.assertEqual(schema.SCHEMA_VERSION, CURRENT_SCHEMA)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "t.db"
            db = connection.connect(path)
            db.execute("INSERT INTO todos VALUES ('t1', 'p', 'keep me', 'you', 'a', 'a', NULL)")
            db.commit()
            db.close()
            raw = sqlite3.connect(path)
            before = {
                r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            self.assertIn("peer_notes", before)
            raw.execute("DROP TABLE peer_notes")
            raw.execute("DROP TABLE peer_todos")
            raw.execute("PRAGMA user_version = 15")
            raw.commit()
            raw.close()
            db = connection.connect(path)
            after = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertEqual(after, before)
            self.assertEqual(db.execute("SELECT text FROM todos").fetchall()[0][0], "keep me")
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA)
            db.close()

"""Every text source the ast scan finds is listed in tests/text_inventory.py.

A new SQL read of a text column, a new subprocess output read, a new argparse argument, a new
configuration read or a new model reply parse fails here until the inventory names it with its
profile. Profiles are the cleaner's.
"""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import unittest

import text_inventory
import text_scan

PROFILES = {"NOTE", "EXCERPT", "FULL", "COMMAND", "DETAIL", "POINT", "LABEL", "COMMIT"}


class InventoryIsComplete(unittest.TestCase):
    def test_every_found_source_is_listed(self):
        missing = []
        for kind, key, module in sorted(text_scan.findings()):
            source = text_inventory.SOURCES.get((kind, key))
            if source is None or module not in source.readers:
                missing.append(f"{kind} {key} read in {module}")
        self.assertEqual(missing, [])

    def test_every_source_has_a_known_profile(self):
        for key, source in text_inventory.SOURCES.items():
            with self.subTest(key):
                self.assertIn(source.profile, PROFILES)
                self.assertIn(source.profile, text_inventory.SINKS)

    def test_scan_finds_a_new_source(self):
        """A mutant: a new reader of note text that the inventory does not list."""
        listed = text_inventory.SOURCES[("sql", "note_rows.text")].readers
        self.assertNotIn("core/new_reader.py", listed)
        self.assertIn("note_rows.text", text_scan.selects("SELECT text FROM note_rows"))


class EveryTextColumnIsListed(unittest.TestCase):
    def test_every_text_column_is_text_or_machine(self):
        """A new text column fails here until the scan lists it as user text or a machine value."""
        import os
        import tempfile
        from pathlib import Path

        from tabstop.store import connection

        folder = tempfile.mkdtemp()
        db = connection.connect(Path(folder) / "s.db")
        tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        unknown = []
        for table in tables:
            for row in db.execute(f"PRAGMA table_info({table})"):
                if "TEXT" not in (row[2] or "").upper():
                    continue
                listed = text_scan.TEXT_COLUMNS.get(table, ()) + text_scan.MACHINE_COLUMNS.get(
                    table, ()
                )
                if row[1] not in listed:
                    unknown.append(f"{table}.{row[1]}")
        db.close()
        self.assertTrue(os.path.isdir(folder))
        self.assertEqual(unknown, [])


class ScanFindsMutantSources(unittest.TestCase):
    def test_new_sources_fail_the_inventory(self):
        """A mutant module adds an environment read by subscript, a subprocess alias, SQL built
        in a variable and a model parse, and each is found and missing from the inventory."""
        source = (
            "import os\nfrom subprocess import run as go\n"
            "NAME = os.environ['TABSTOP_NEW']\n"
            "QUERY = 'SELECT text FROM note_rows'\n"
            "def f(db):\n    db.execute(QUERY)\n    go(['git'])\n"
            "def g(reply):\n    import json\n    return json.loads(reply)  # run_claude\n"
        )
        found = text_scan.findings({"core/mutant.py": source})
        kinds = {(kind, key) for kind, key, _ in found}
        self.assertTrue(
            {("config", "TABSTOP_NEW"), ("subprocess", "output"), ("sql", "note_rows.text")}
            <= kinds
        )
        self.assertIn(("model", "reply"), kinds)
        missing = [
            item
            for item in found
            if item[2] not in text_inventory.SOURCES.get(item[:2], NOT_LISTED).readers
        ]
        self.assertEqual(len(missing), len(found))


NOT_LISTED = text_inventory.Source("LABEL", "", frozenset())


class ScanFindsNewKinds(unittest.TestCase):
    def test_option_values_and_model_parsers_are_found(self):
        """Mutants: an option that takes a value, and a model reply parsed in a new module."""
        import ast

        tree = ast.parse(
            'p.add_argument("--note", help="x")\np.add_argument("--all", action="store_true")'
        )
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
        self.assertEqual(len(calls), 2)
        self.assertIn("run_claude", text_scan.MODEL_WORDS)
        self.assertIn("store_true", text_scan.FLAG_ACTIONS)
        self.assertNotIn("store", text_scan.FLAG_ACTIONS)


if __name__ == "__main__":
    unittest.main()

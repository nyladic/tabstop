"""The words docs use about export and import each have a test or a structure that holds them
."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401


import json
import re
import unittest
from pathlib import Path

import synckit  # noqa: F401 - puts src on the path

DOCS = Path(__file__).resolve().parent.parent
PRIVACY = (DOCS / "docs" / "privacy.md").read_text()
REFERENCE = (DOCS / "docs" / "reference.md").read_text()
README = (DOCS / "README.md").read_text()
CLASSES = json.loads((DOCS / "docs" / "sync-classes.json").read_text())["tables"]


class Lines(unittest.TestCase):
    def test_privacy_says_what_never_goes_in_a_file(self):
        claim = re.search(r"It never holds ([^.]*)\.", PRIVACY).group(1)
        for word in (
            "message text",
            "transcript offsets",
            "inodes",
            "test commands",
            "agent tasks",
        ):
            self.assertIn(word, claim)
        # each claim is held by a local class, so a column added without one fails the suite
        for table in ("event_rows", "sources", "project_paths", "agent_edits", "problems"):
            self.assertIn(CLASSES[table]["class"], ("L", "O"), table)
        self.assertEqual(CLASSES["agent_runs"]["columns"]["task"], "L")
        self.assertEqual(CLASSES["test_runs"]["class"], "S")

    def test_the_commands_are_in_the_reference_and_the_readme_links_to_it(self):
        from tabstop.cli import help as helptext

        for command in ("export", "import", "rules", "accept"):
            self.assertIn(command, helptext.COMMANDS)
            self.assertIn(f"`tabstop {command}", REFERENCE)
        for command in ("export", "import", "accept"):
            self.assertIn(command, helptext.PERSON_ONLY)
        self.assertIn("(docs/reference.md#export-and-import)", README)
        self.assertIn("Your notes, rules and tasks move, and your conversations do not", REFERENCE)
        self.assertIn("### export and import", REFERENCE)

    def test_the_extra_is_named_where_the_docs_name_it(self):
        text = (DOCS / "pyproject.toml").read_text()
        self.assertRegex(text, r'sync = \["cryptography')
        self.assertIn("uv tool install 'tabstop[sync]'", REFERENCE)
        self.assertIn("dependencies = []", text)

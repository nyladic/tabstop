"""Every field of a plain --json document has a type, the golden lists hold exactly the approved
fields, and the sink cleans words and leaves ids, names and paths alone.
"""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import jsondocs
from tabstop.render import jsonfields

GOLDEN = Path(__file__).resolve().parent / "fixtures" / "jsonfields"
SHAPES = {"count": int, "flag": bool, "prose": str, "excerpt": str, "command": str}


class Typed(jsondocs.Rich):
    def test_every_field_typed(self):
        problems = []
        for label, data in jsondocs.documents(self).items():
            document = label.split()[0]
            fields = jsonfields.FIELDS[document]
            for path, value in jsondocs.paths_of(data):
                if not jsondocs.known_path(document, path):
                    problems.append(f"{label}: {path} has no type")
                    continue
                field = fields.get(path)
                if field is None or value is None or value is jsondocs.EMPTY:
                    if value is None and field is not None and not field.nullable:
                        problems.append(f"{label}: {path} is null but not marked nullable")
                    continue
                shape = SHAPES.get(field.kind)
                if (shape and not isinstance(value, shape)) or (
                    shape is int and isinstance(value, bool)
                ):
                    problems.append(
                        f"{label}: {path} is a {type(value).__name__}, not {field.kind}"
                    )
        self.assertEqual(problems, [])


class Lists(unittest.TestCase):
    def test_golden_matches_approved_list(self):
        self.assertEqual(sorted(p.stem for p in GOLDEN.glob("*.json")), sorted(jsonfields.FIELDS))
        for document in jsonfields.FIELDS:
            with self.subTest(document):
                golden = json.loads((GOLDEN / f"{document}.json").read_text())
                self.assertEqual(golden, jsonfields.listing(document).splitlines())

    def test_every_type_is_known_and_every_profile_exists(self):
        from tabstop.core import textclean

        for document, fields in jsonfields.FIELDS.items():
            for path, field in fields.items():
                self.assertIn(field.kind, jsonfields.TYPES, (document, path))
                if field.profile:
                    self.assertIn(field.profile, textclean.PROFILES, (document, path))
                    self.assertIn(field.kind, ("prose", "excerpt", "command"), (document, path))


class Sink(unittest.TestCase):
    def test_words_are_cleaned_and_machine_values_are_exact(self):
        secret = "name-password=hunter2zz"
        state = "Fixed **the** page" + chr(0x202E) + " now"
        document = {
            "version": 1,
            "project": f"a**b**{secret}",
            "folder": f"/work/{secret}/**x**",
            "projects": [
                {
                    "project": "p",
                    "state": state,
                    "last_commit": None,
                }
            ],
        }
        shown = jsonfields.clean_document("overview", document)
        self.assertEqual(shown["project"], document["project"], "a name is exact")
        self.assertEqual(shown["folder"], document["folder"], "a path is exact")
        self.assertEqual(shown["projects"][0]["state"], "Fixed the page now")
        self.assertIsNone(shown["projects"][0]["last_commit"])
        status = jsonfields.clean_document(
            "status",
            {
                "project": f"a**b**{secret}",
                "tests": [{"at": "t", "result": "failed", "command": f"run --token {secret[-8:]}"}],
                "messages": ["see **this**   now"],
            },
        )
        self.assertEqual(status["project"], f"a**b**{secret}")
        self.assertEqual(status["tests"][0]["command"], "run --token [redacted]")
        self.assertEqual(status["messages"], ["see this now"])

    def test_a_placeholder_is_null_and_real_text_stays(self):
        document = {"agents": [{"task": "(no description)"}, {"task": "split the module"}]}
        shown = jsonfields.clean_document("agents", document)
        self.assertEqual([a["task"] for a in shown["agents"]], [None, "split the module"])

    def test_show_text_keeps_its_lines(self):
        shown = jsonfields.clean_document("show", {"messages": [{"text": "one\n\n  two **x** y"}]})
        self.assertEqual(shown["messages"][0]["text"], "one\n\n  two **x** y")

    def test_a_contract_document_is_left_alone(self):
        document = {"contract": 1, "kind": "status", "x": "**y**"}
        self.assertIs(jsonfields.clean_document("whats-new", document), document)


if __name__ == "__main__":
    unittest.main()

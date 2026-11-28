"""A misspelt project name gets the closest project the person can see, and never a hidden one."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from tabstop.store import scope
from test_proof import Proof


class Suggest(Proof):
    def setUp(self):
        super().setUp()
        one = self.make()
        one.typed("hello")
        one.ai("tabstop state: one")
        two = self.make("t", cwd="/work/alphabet-hidden")
        two.typed("hello")
        two.ai("tabstop state: two")

    def said(self, *arguments):
        out = self.run_tabstop(*arguments)
        return out.returncode, " ".join(out.stderr.split())



    def test_a_typo_suggests(self):
        for arguments in (("status", "alpa"), ("check", "alpa")):
            code, err = self.said(*arguments)
            self.assertNotEqual(code, 0, arguments)
            self.assertIn("Did you mean alpha?", err, arguments)
            self.assertIn("To see your projects, run tabstop", err)

    def test_no_close_name_no_suggestion(self):
        for arguments in (("status", "zebra"), ("check", "zebra")):
            code, err = self.said(*arguments)
            self.assertNotEqual(code, 0)
            self.assertNotIn("Did you mean", err)
            self.assertIn("zebra", err)

    def test_a_hidden_project_is_never_suggested(self):
        self.assertIn("Did you mean alphabet-hidden?", self.said("status", "alphabet-hiden")[1])
        db = self.db()
        scope.ignore(db, "/work/alphabet-hidden")
        db.close()
        for arguments in (("status", "alphabet-hiden"), ("check", "alphabet-hiden")):
            code, err = self.said(*arguments)
            self.assertNotEqual(code, 0)
            self.assertNotIn("Did you mean alphabet", err)


if __name__ == "__main__":
    unittest.main()

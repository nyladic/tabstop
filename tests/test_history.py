"""Version counts, a note's history in show, and report --done ."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import json
from datetime import timedelta

import tabstop.core.projects as tabstop_projects
from histlib import Base, note_ref

ALPHA = tabstop_projects.project_id("/work/alpha")


class Versions(Base):
    def chain(self):
        o1 = self.write("open", "first task", days_ago=3)
        o2 = self.write("open", "second task", was=o1, days_ago=2)
        o3 = self.write("open", "third task", was=o2, days_ago=1)
        return o1, o2, o3

    def case(self, name):
        return {"cwd": f"/work/{name}", "folder": name, "project": None}


def ids_in_order(out):
    return [row["id"] for row in json.loads(out)["history"]]


class ShowHistory(Base):
    def actions_of(self, ref, history_of=None):
        _code, out, _ = self.cli("show", history_of or ref, "--json", "--rich")
        return {
            row["id"]: [action["action"] for action in row["actions"]]
            for row in json.loads(out)["history"]
        }[ref]

    def test_show_unknown_id_errors_as_today(self):
        self.write("open", "something")
        code, out, err = self.cli("show", "zzzzzzzz")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("No message has the ID zzzzzzzz", err)
        self.assertNotIn("at least 6", err)

    def test_show_says_a_short_id_is_too_short(self):
        self.write("open", "something")
        code, out, err = self.cli("show", "abc")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("No message has the ID abc. An ID needs at least 6 characters", err)


class PlainWords(Base):
    """show, status and review say what happened to a note in plain words."""

    def problems(self, kind):
        return [f.detail for f in self.seen().findings if f.kind == kind]

    def test_a_replace_across_types_is_said_plainly(self):
        r = self.write("rule", "use tabs", days_ago=2)
        d = self.write("decided", "use spaces", was=r, days_ago=1)
        said = f"A decision ({d}) tried to replace a rule ({r}). "
        said += "A note can only replace its own type."
        self.assertEqual(self.problems("wrong-type"), [said])


class FakeSessionMixed:
    """A turn whose later reply ran in another folder: that member must not show once the folder is
    out of scope."""

    def __init__(self, test):
        from fake import FakeSession

        test.count += 1
        fake = FakeSession(
            test.root,
            f"mixed{test.count}",
            cwd="/work/alpha",
            folder="mixed",
            at=test.now - timedelta(days=2, minutes=30),
        )
        fake.typed("start the mixed turn")
        fake.ai("alpha part\ntabstop decided: mixed note", uuid="u-mixed")
        fake.cwd = "/work/secret"
        fake.ai("SENT_D secret member")
        self.note = note_ref("open", "u-mixed", 0)

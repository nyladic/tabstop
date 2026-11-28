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
from unittest import mock

import tabstop.core.projects as tabstop_projects
from histlib import Base, note_ref
from tabstop.render import status
from tabstop.store import actions, connection, reader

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


class ReportDone(Base):
    def setUp(self):
        super().setUp()
        self.calls = []

    def ask(self, message, schema):
        self.calls.append(message)
        refs = json.loads(schema)["properties"]["points"]["items"]["properties"]["refs"]["items"][
            "enum"
        ]
        return {"points": [{"text": "Added the fee.", "refs": refs[:1]}]}, "claude-test"

    def report(self, db=None, first=None, last=None, **kwargs):
        today = self.now.astimezone().date()
        db = db or self.db
        kwargs.setdefault("ask", self.ask)
        with mock.patch("tabstop.core.report.commit_rows", return_value=kwargs.pop("commits", [])):
            return tabstop_report.run(
                db, first or today, last or first or today, self.now, **kwargs
            )

    def day_of_work(self, _db_path=None):
        self.turn(
            "tabstop decided: keep the fee",
            "tabstop decided: polish the page",
            "tabstop decided: ship the page",
        )
        self.read()



    def insert_test_run(self):
        day = self.now.isoformat()
        self.db.execute(
            "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, "
            "source, cwd, root) VALUES "
            "(?, 's', 'r1', 'e1', ?, 'make test', 'failed', 'x', '/work/alpha', '/work/alpha')",
            (ALPHA, day),
        )


    def build_store(self, name):
        """The same transcripts in a store of its own."""
        from fake import FakeSession

        root = self.dir / name
        root.mkdir()
        fake = FakeSession(
            root, "s-same", cwd="/work/alpha", folder="proj", at=self.now - timedelta(minutes=30)
        )
        fake.typed("add a fee")
        fake.ai("Added it.\ntabstop decided: keep the fee\ntabstop decided: polish")
        db = connection.connect(self.dir / f"{name}.db")
        self.addCleanup(db.close)
        reader.read_all(db, root, self.now)
        return db

    def normalized(self, db):
        reports = [
            tuple(row)[1:11]
            for row in db.execute(
                "SELECT id, project, name, day, start, end, fingerprint, facts, points, coverage, "
                "model, made_at FROM reports ORDER BY project, day"
            )
        ]
        reports = [row[:-1] for row in reports]
        deps = [
            tuple(row)
            for row in db.execute(
                "SELECT kind, value, session, turn, event, identity FROM report_deps ORDER BY "
                "kind, value, session, turn"
            )
        ]
        return reports, deps





"""One fact, one function: the factbook gives every count and test verdict, and every screen agrees
with it. Tags: see readlib."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import re
import unittest
from datetime import datetime, timedelta, timezone

from readlib import NOW, Case, new

ALPHA, BETA = "/work/alpha", "/work/beta"


def run_row(at, result, call_byte=None, names=(), command="python3 -m unittest", session="s"):
    """A stored run as the factbook's rule reads it, with `jd` the day number SQLite gives."""
    moment = datetime.fromisoformat(at.replace("Z", "+00:00"))
    jd = moment.timestamp() / 86400 + 2440587.5
    return {
        "jd": jd,
        "result": result,
        "failed_tests": json.dumps(list(names)) if names else None,
        "command": command,
        "session": session,
        "call_byte": call_byte,
    }


class Books(Case):
    legacy = False

    def add_run(self, project, at, result, command="python3 -m unittest", names=(), cwd=ALPHA):
        n = self.sql("SELECT count(*) FROM test_runs")[0][0]
        self.db.execute("INSERT OR IGNORE INTO folders VALUES (?)", (cwd,))
        self.allow()
        self.db.execute(
            "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, "
            "source, cwd, root, failed_tests) VALUES (?, 's', ?, ?, ?, ?, ?, 'x', ?, ?, ?)",
            (
                project,
                f"r{n}",
                f"e{n}",
                at,
                command,
                f"output says {result}" if result != "unclear" else "unclear",
                cwd,
                cwd,
                json.dumps(list(names)) if names else None,
            ),
        )

    def add_edit(self, project, at, cwd=ALPHA, path="cart.py"):
        n = self.sql("SELECT count(*) FROM work")[0][0]
        self.db.execute(
            "INSERT INTO work (session, ref, turn, project, cwd, at, byte, path) VALUES "
            "('s', ?, 1, ?, ?, ?, 1, ?)",
            (f"w{n}", project, cwd, at, path),
        )

    def project_of(self, cwd=ALPHA):
        self.session("s", cwd)
        return self.project(cwd)

    def verdict(self, project):
        """The project's verdict as the tests line reads it, from the factbook's one query."""
        from tabstop.core import factbook

        self.allow()
        found = factbook.tied_runs(self.db, project, (*factbook.PASSED, *factbook.FAILED))
        state = "none" if found is None else ("failed" if found["failed"] else "passed")
        return type("V", (), {"state": state, "failed": state == "failed"})()

    def allow(self):
        self.E.testruns.allow_folders(self.db)


class Verdicts(Books):

    def rows_between(self, project, begin, end):
        return self.db.execute(
            "SELECT at, result, command, failed_tests, session, call_byte, julianday(at) AS jd "
            "FROM test_runs WHERE project = ? AND hidden = 0 AND substr(at, 1, 19) >= ? "
            "AND substr(at, 1, 19) < ? ORDER BY at, id",
            (project, begin[:19], end[:19]),
        ).fetchall()

    def blocked(self, now=None):
        from tabstop.core import standup

        data = standup.build(self.db, now or NOW, ["today"], model=False)
        return [row["text"] for row in data["blocked"]]

    def state_of(self, project):
        from tabstop.core import proof

        self.allow()
        return proof.read(self.db, project).state

    def talk_today(self):
        self.talk("s", ALPHA, "tabstop state: working")
        self.read()
        return self.project(ALPHA)





class Counts(Books):
    def seed(self):
        """Two projects with asks, tasks, ideas, a repeated task and an idea 40 days old."""
        lines = ["tabstop state: building the reader"]
        lines += [f"tabstop ask: question number {n}" for n in range(3)]
        lines += [f"tabstop todo: task number {n}" for n in range(14)]
        lines += ["tabstop todo: task number 3"]  # said twice, listed once
        lines += ["tabstop idea: idea one", "tabstop idea: idea two"]
        self.talk("a", ALPHA, "\n".join(lines))
        self.talk(
            "b",
            BETA,
            "\n".join(["tabstop state: here"] + [f"tabstop todo: beta {n}" for n in range(5)]),
        )
        old = (NOW - timedelta(days=40)).astimezone(timezone.utc).isoformat()
        self.talk("c", ALPHA, "tabstop idea: old idea", at=datetime.fromisoformat(old))
        self.read()



if __name__ == "__main__":
    unittest.main()

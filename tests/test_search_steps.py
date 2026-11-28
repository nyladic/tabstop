"""search follow-up: a search builds only what it prints from (names, roots, note statuses), never
the full view, so a search with no
matches costs the same however much work history the store holds."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import io
import unittest
from contextlib import redirect_stdout

import readlib
from readlib import Case
from tabstop.cli.commands import search


class SearchSteps(Case):
    legacy = False

    def steps(self, work_rows: int) -> int:
        self.fresh_store(f"search-steps-{work_rows}")
        self.talk("s1", "/work/alpha", "tabstop open: a standing note")
        self.read()
        project = self.project()
        self.db.execute("BEGIN")
        self.db.executemany(
            "INSERT INTO work (session, ref, turn, project, cwd, hidden, at, byte, seq) VALUES "
            "(?,?,?,?,?,0,?,0,?)",
            [
                ("old", f"w{i}", i, project, "/work/alpha", "2026-11-01T10:00:00+00:00", 0)
                for i in range(work_rows)
            ],
        )
        self.db.execute("COMMIT")

        count = [0]
        self.db.set_progress_handler(lambda: count.__setitem__(0, count[0] + 1) or 0, 1)
        with redirect_stdout(io.StringIO()) as out:
            search.search(self.db, "zzzunmatched", everywhere=True)
        self.db.set_progress_handler(None, 0)
        self.assertIn("Nothing matches", out.getvalue())
        return count[0]

    def test_search_without_matches_does_not_grow_with_work_history(self):
        small, large = self.steps(50), self.steps(2000)
        self.assertLessEqual(
            large, small * 1.05 + 20, f"VM steps with 50 and 2000 work rows: {small}, {large}"
        )

    def test_search_is_rendered_inside_the_guarded_snapshot(
        self,
    ):  # an ignore between the snapshot and the print changes nothing printed
        R = readlib.readctx()
        self.addCleanup(setattr, R, "on_render", getattr(R, "on_render", None))
        repos = []
        for name in ("ra", "rb"):
            path = self.dir / name
            (path / ".git").mkdir(parents=True)
            repos.append(str(path.resolve()))
        self.talk("sa", repos[0], "pineapple in a")
        self.talk("sb", repos[1], "pineapple in b")
        self.read()

        outputs = []
        for hook in (False, True):
            self.E.store_scope.remove_scope(self.db, None)
            for repo in repos:
                self.E.store_scope.add_scope(self.db, repo)
            self.sql_other = self.E.store_connection.connect(self.db_path)
            self.addCleanup(self.sql_other.close)
            self.sql_other.execute("DELETE FROM ignored")
            if hook:
                done = []
                R.on_render = lambda stage: (
                    (done.append(1), self.E.store_scope.ignore(self.sql_other, repos[1]))  # noqa: B023
                    if stage == "rendered" and not done  # noqa: B023
                    else None
                )
            for as_json in (False, True):
                with redirect_stdout(io.StringIO()) as out:
                    search.search(self.db, "pineapple", as_json=as_json, everywhere=True)
                outputs.append(out.getvalue())
                done.clear() if hook else None
                if hook:
                    self.sql_other.execute("DELETE FROM ignored")
            R.on_render = None
        self.assertIn("pineapple in b", outputs[0])
        self.assertNotIn(
            "pineapple in b", outputs[2], "text: the ignored folder's message is not printed"
        )
        self.assertNotIn("pineapple in b", outputs[3], "json: nor in the JSON")
        self.assertIn("pineapple in a", outputs[2])


if __name__ == "__main__":
    unittest.main()

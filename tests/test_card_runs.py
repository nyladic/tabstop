"""The start card says the project's latest recorded test run (card S1)."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import re
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake import FakeSession
from smalllib import RUN_START, Small
from tabstop.core import projects, readctx, textclean
from tabstop.core.testparse import display_command
from tabstop.store import actions, connection, meta, scope
from test_runs import PYTEST_BAD, call, result

PARKED_LINE = "Latest test run unknown, older runs are still being checked."
UNKNOWN_LINE = "Latest test run unknown."
OWN = "pytest -q tests/zz_unique.py"


def shown(command: str) -> str:
    """The command as the line must hold it: masked whole, one line, then cut to 120."""
    text = " ".join(textclean.clean(display_command(command), "COMMAND").split())
    return text if len(text) <= 120 else text[:119] + "…"


class Latest(Small):
    def test_latest_run_is_by_instant_not_text(self):
        folder = self.repo()
        day = self.at(60)[:10]
        self.run_row(folder, "pytest a", "passed", f"{day}T00:00:10Z")
        self.run_row(folder, "pytest b", "failed", f"{day}T00:00:10.500Z")
        self.assertIn("test run failed", self.hook(folder))

    def test_equal_instants_pick_the_higher_id(self):
        cases = (
            ("codex", {"source": "codex", "session": "codex:one"}),
            ("subagent", {"session": "agent-1", "source": "p/main/subagents/agent-1.jsonl"}),
        )
        for name, given in cases:
            with self.subTest(winner=name):
                folder = self.repo(name)
                at = self.run_row(folder, "pytest older", "passed")
                self.run_row(folder, f"pytest {name}", "failed", at, **given)
                line = self.only_line(self.hook(folder, session=name), RUN_START)
                self.assertEqual(line, self.expected_run(f"pytest {name}", "failed", at))

    def test_unclear_newest_run_is_not_replaced_by_an_older_pass(self):
        folder = self.repo()
        self.run_row(folder, "pytest a", "passed", self.at(40))
        self.run_row(folder, "pytest b", "unclear", self.at(20))
        card = self.hook(folder)
        self.assertIn("test run unclear", card)
        self.assertNotIn("test run passed", card)

    def test_each_forbidden_row_alone_is_excluded(self):
        for name in ("other_project", "folder_not_allowed", "hidden"):
            with self.subTest(broken=name):
                folder = self.repo(name)
                outside = self.repo(f"outside-{name}")
                scope.ignore(self.db, str(outside))
                self.run_row(folder, "pytest own", "failed", self.at(40))
                given = {
                    "other_project": {"project": projects.project_id(str(outside))},
                    "folder_not_allowed": {"cwd": str(outside)},
                    "hidden": {"hidden": 1},
                }[name]
                command = f"pytest forbidden-{name}"
                self.run_row(folder, command, "failed", self.at(10), **given)
                card = self.hook(folder, session=name)
                self.assertIn("from `pytest own`", self.only_line(card, RUN_START))
                self.assertNotIn(command, card)

    def test_agent_claim_never_becomes_the_result(self):
        folder = self.repo()
        self.run_row(folder, "pytest a", "failed", self.at(60))
        self.turn(cwd=str(folder), reply="all tests pass", folder="alpha")
        quiet = self.repo("beta")
        self.turn(cwd=str(quiet), reply="all tests pass", folder="beta")
        self.read()
        self.assertIn("test run failed", self.hook(folder, session="one"))
        self.assertNotIn(RUN_START, self.hook(quiet, session="two"))

    def test_parked_runs_say_unknown(self):
        folder = self.repo()
        self.run_row(folder, "pytest old-pass", "passed", self.at(40))
        self.run_row(folder, "pytest parked", "passed", self.at(20), hidden=meta.PARKED)
        card = self.hook(folder)
        self.assertIn(PARKED_LINE, card)
        self.assertEqual(self.lines(card, RUN_START), [])
        new = "\n".join(self.lines(card, "Latest "))
        self.assertNotIn("pytest old-pass", new)

    def test_read_error_says_unknown_and_logs_once(self):
        folder = self.repo()
        self.note(folder)
        self.run_row(folder, "pytest a", "passed")
        # text that is not UTF-8 makes any query that reads the command raise
        self.db.execute("UPDATE test_runs SET command = CAST(x'ff' AS TEXT)")
        log = self.path.parent / "hook-errors.log"
        before = log.read_text().splitlines() if log.exists() else []
        card = self.hook(folder)
        after = log.read_text().splitlines() if log.exists() else []
        self.assertIn("From Tabstop for", card)
        self.assertIn(UNKNOWN_LINE, card)
        self.assertEqual(len(after[len(before) :]), 1)

    def test_secret_across_the_cut_is_masked(self):
        folder = self.repo()
        key = "sk-" + "ant-api03-" + "Ab3" * 14
        command = "pytest -q " + "x" * 99 + " " + key + " tail\necho done"
        self.assertEqual(command.index(key), 110)
        at = self.run_row(folder, command)
        card = self.hook(folder)
        line = self.only_line(card, RUN_START)
        self.assertEqual(line, self.expected_run(shown(command), at=at))
        self.assertNotIn(key[:8], card)

    def test_long_command_is_cut_to_120(self):
        folder = self.repo()
        command = "pytest -q " + " ".join(f"t{n}.py" for n in range(60))
        self.run_row(folder, command)
        line = self.only_line(self.hook(folder), RUN_START)
        found = re.search(r"from `(.*)`\.$", line).group(1)
        self.assertEqual(found, command[:119] + "…")
        self.assertEqual(len(found), 120)

    def test_full_card_keeps_the_run_line_after_proof(self):
        folder = self.repo()
        for number in range(40):
            self.turn(
                f"tabstop rule: rule {number} " + "padded to be long " * 5,
                cwd=str(folder),
                folder="alpha",
                days_ago=2,
            )
        for number in range(3):
            self.turn(
                cwd=str(folder),
                folder="alpha",
                days_ago=1,
                say=f"lowest-priority-message-{number} " + "long words here " * 20,
            )
        work = FakeSession(
            self.root,
            "w",
            cwd=str(folder),
            folder="alpha",
            at=self.now - timedelta(minutes=20),
        )
        work.typed("go")
        work.tool_edit("Edit", str(folder / "f.py"))
        call(work, "pytest -q", "p1")
        result(work, "p1", PYTEST_BAD, error=True)
        self.read()
        card = self.card_part(self.hook(folder))
        self.assertIn("! tests failed", card)
        self.assertIn(RUN_START, card)
        self.assertLess(card.index("! tests failed"), card.index(RUN_START))
        self.assertNotIn("lowest-priority-message-0", card)
        self.assertLessEqual(len(card), 2000)

    def test_project_with_no_notes_shows_both_lines(self):
        """S2 adds the git line to this test."""
        folder = self.messy()
        at = self.run_row(folder, "pytest a")
        card = self.hook(folder)
        self.assertIn("Tabstop has no notes yet for alpha", card)
        self.assertEqual(self.only_line(card, RUN_START), self.expected_run("pytest a", at=at))
        self.assertEqual(
            self.only_line(card, "! Git"),
            "! Git shows 1 uncommitted file, 1 commit on no remote branch and a detached HEAD.",
        )

    def test_malformed_time_keeps_the_card(self):
        folder = self.repo()
        self.note(folder)
        self.run_row(folder, "pytest a", at="not a time")
        card = self.hook(folder)
        self.assertIn("From Tabstop for", card)
        self.assertIn("at --:--", card)


class Changed(Small):
    """A run that goes away between the render and the print."""

    def other(self):
        db = connection.connect(self.path)
        self.addCleanup(db.close)
        return db

    def seeded(self, name="alpha"):
        folder = self.repo(name)
        self.note(folder, text=f"keep {name} small")
        self.run_row(folder, OWN, "passed")
        return folder

    def hooked(self, folder, seam, mutate, session):
        """Run the hook with `mutate` run once at the named seam. Returns what it printed."""
        done = []

        def once():
            if not done:
                done.append(1)
                mutate()

        if seam == "rendered":
            with mock.patch.object(
                readctx, "on_render", lambda stage: once() if stage == "rendered" else None
            ):
                out = self.hook(folder, session=session)
        else:  # after the generation check, right before the print
            real = readctx.fresh_generations

            def checked(db):
                found = real(db)
                once()
                return found

            with mock.patch.object(readctx, "fresh_generations", checked):
                out = self.hook(folder, session=session)
        self.assertEqual(done, [1], f"the {seam} seam did not run")
        return out

    def test_erase_between_render_and_print_drops_the_run(self):
        for seam in ("rendered", "print"):
            with self.subTest(seam=seam):
                folder = self.repo(seam)
                self.note(folder, text=f"keep {seam} small")
                command = f"pytest -q tests/zz_{seam}.py"
                work = FakeSession(self.root, f"w-{seam}", cwd=str(folder), folder=seam)
                work.typed("go")
                block = {
                    "type": "tool_use",
                    "id": seam,
                    "name": "Bash",
                    "input": {"command": command},
                }
                content = [{"type": "text", "text": "running it"}, block]
                work._append(
                    {"type": "assistant", "message": {"role": "assistant", "content": content}},
                    f"ev-{seam}",
                )
                result(work, seam, "3 passed in 0.12s")
                self.read()
                self.assertIn(command, self.hook(folder, session=f"{seam}-before"))
                out = self.hooked(
                    folder,
                    seam,
                    lambda seam=seam: actions.erase(self.other(), f"ev-{seam}"),
                    f"{seam}-after",
                )
                self.assertIn("From Tabstop for", out)
                self.assertNotIn(command, out)

    def test_hidden_run_between_render_and_print_is_dropped(self):
        for seam in ("rendered", "print"):
            with self.subTest(seam=seam):
                folder = self.seeded(seam)
                self.assertIn(OWN, self.hook(folder, session=f"{seam}-before"))
                out = self.hooked(
                    folder,
                    seam,
                    lambda folder=folder: self.other().execute(
                        "UPDATE test_runs SET hidden = 1 WHERE cwd = ?", (str(folder),)
                    ),
                    f"{seam}-after",
                )
                self.assertIn("From Tabstop for", out)
                self.assertNotIn(OWN, out)

    def test_reused_id_between_render_and_print_is_dropped(self):
        """SQLite hands a deleted row's ID out again, so the ID alone does not name the run."""
        folder = self.seeded()
        self.assertIn(OWN, self.hook(folder, session="before"))

        def replace():
            db = self.other()
            db.execute("UPDATE test_runs SET ref = 'another', command = 'pytest another'")

        out = self.hooked(folder, "print", replace, "after")
        self.assertIn("From Tabstop for", out)
        self.assertNotIn(OWN, out)

    def test_revoke_between_render_and_print_prints_no_run(self):
        revoke = {
            "uninstall": lambda _folder: scope.remove_scope(self.other(), None),
            "ignore": lambda folder: scope.ignore(self.other(), str(folder)),
        }
        for name, mutate in revoke.items():
            for seam in ("rendered", "print"):
                with self.subTest(revoke=name, seam=seam):
                    scope.add_scope(self.db, None)
                    folder = self.seeded(f"{name}-{seam}")
                    self.assertIn(OWN, self.hook(folder, session=f"{name}-{seam}-before"))
                    out = self.hooked(
                        folder,
                        seam,
                        lambda mutate=mutate, folder=folder: mutate(folder),
                        f"{name}-{seam}-after",
                    )
                    self.assertNotIn(OWN, out)


class Bounded(Small):
    LATEST = re.compile(r"julianday\((\w+\.)?at\)\s+DESC\s*,\s*(\w+\.)?id\s+DESC", re.I)

    def measure(self, count):
        """Fill `count` runs, run the hook, and replay its latest-run query counting steps."""
        folder = self.repo(f"p{count}")
        project = projects.project_id(str(folder))
        self.db.execute("BEGIN")
        self.db.executemany(
            "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, "
            "source, cwd, root, seq, changed_seq) VALUES (?, 's', ?, ?, ?, 'pytest -q', "
            "'passed', 't', ?, ?, 1, 1)",
            (
                (project, f"{count}-{n}", f"e{count}-{n}", self.at(100000 - n), str(folder),
                 str(folder))
                for n in range(count)
            ),
        )  # fmt: skip
        self.db.execute("INSERT OR IGNORE INTO folders VALUES (?)", (str(folder),))
        self.db.execute("COMMIT")
        statements, builds = [], []
        real_connect, real_build = connection.connect, projects.authorize_folders

        def traced(*args, **kwargs):
            db = real_connect(*args, **kwargs)
            db.set_trace_callback(statements.append)
            return db

        def build(*args, **kwargs):
            builds.append(1)
            return real_build(*args, **kwargs)

        with (
            mock.patch.object(connection, "connect", traced),
            mock.patch.object(projects, "authorize_folders", build),
        ):
            card = self.hook(folder, session=str(count))
        self.assertIn(RUN_START, card)
        self.assertEqual(len(builds), 1, "folders are authorized once per snapshot")
        found = [one for one in statements if "test_runs" in one and self.LATEST.search(one)]
        self.assertTrue(found, "no query picks the latest run by instant, then ID")
        db = real_connect(self.path)
        self.addCleanup(db.close)
        projects.authorize_folders(db, scope.scope_folders(db))
        steps = []
        db.set_progress_handler(lambda: steps.append(1) and 0, 1)
        db.execute(found[0]).fetchall()
        db.set_progress_handler(None, 0)
        plan = " ".join(str(row[-1]) for row in db.execute(f"EXPLAIN QUERY PLAN {found[0]}"))
        return len(steps), plan

    def test_latest_run_work_is_bounded(self):
        small, _ = self.measure(1_000)
        large, plan = self.measure(100_000)
        self.assertLess(large, 2 * small)
        self.assertIn("tests_time", plan)


if __name__ == "__main__":
    unittest.main()

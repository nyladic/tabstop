"""The start card says the project's latest recorded test run (card S1)."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import re
import shutil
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
from tabstop.hooks import session as hooks_session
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

    def test_latest_run_is_by_instant_not_id(self):
        folder = self.repo()
        self.run_row(folder, "pytest newer", "failed", self.at(10))
        self.run_row(folder, "pytest older", "passed", self.at(40))
        self.assertIn("from `pytest newer`", self.only_line(self.hook(folder), RUN_START))

    def test_no_run_means_no_line(self):
        ran = self.repo("ran")
        self.run_row(ran, "pytest a")
        quiet = self.repo("quiet")
        self.note(quiet)
        self.assertEqual(len(self.lines(self.hook(ran, session="ran"), RUN_START)), 1)
        card = self.hook(quiet, session="quiet")
        self.assertIn("From Tabstop for", card)
        self.assertEqual(self.lines(card, "Latest "), [])

    def test_shaping_of_the_output_is_not_part_of_the_command(self):
        folder = self.repo()
        at = self.run_row(folder, "pytest -q 2>&1 | tail -5")
        line = self.only_line(self.hook(folder), RUN_START)
        self.assertEqual(line, self.expected_run("pytest -q", at=at))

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
        self.assertGreaterEqual(card.count("\nrule "), 5, "rules that fit were dropped")
        self.assertIn(" not shown. ", card)
        self.assertLessEqual(len(card), 2000)

    def test_limit_holds_after_the_program_path_is_written_in(self):
        folder = self.messy()
        for number in range(40):
            self.turn(
                f"tabstop rule: rule {number} " + "padded to be long " * 5,
                cwd=str(folder),
                folder="alpha",
                days_ago=2,
            )
        self.read()
        at = self.run_row(folder, "pytest a")
        program = Path("/opt" + "/a-very-long-folder-name" * 12 + "/tabstop.py")
        real_which = shutil.which

        def which(name, *args, **kwargs):
            return None if name == "tabstop" else real_which(name, *args, **kwargs)

        with (
            mock.patch.object(hooks_session, "SELF", program),
            mock.patch.object(shutil, "which", which),
        ):
            card = self.card_part(self.hook(folder, as_typed=False))
        self.assertIn(f"{program} status alpha --all", card)
        self.assertIn("Tabstop was not given this session's transcript path", card)
        self.assertEqual(self.lines(card, RUN_START), [self.expected_run("pytest a", at=at)])
        self.assertEqual(len(self.lines(card, "! Git")), 1)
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
        self.assertIn("keep it small", card)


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
                self.assertNotIn(RUN_START, out)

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
                self.assertNotIn(RUN_START, out)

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
        self.assertNotIn(RUN_START, out)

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
                    self.assertEqual(out, "")


class Bounded(Small):
    NEWEST = "pytest zz_newest"

    def measure(self, count, tied=False):
        """Fill `count` runs and count the database work of the whole hook, then find the queries
        that return the newest run, however they are spelled."""
        folder = self.repo(f"p{count}")
        project = projects.project_id(str(folder))
        self.db.execute("BEGIN")
        self.db.executemany(
            "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, "
            "source, cwd, root, seq, changed_seq) VALUES (?, 's', ?, ?, ?, 'pytest -q', "
            f"'{'unclear' if tied else 'passed'}', 't', ?, ?, 1, 1)",
            (
                (project, f"{count}-{n}", f"e{count}-{n}",
                 self.at(1) if tied else self.at(200000 - n), str(folder), str(folder))
                for n in range(count)
            ),
        )  # fmt: skip
        self.db.execute("INSERT OR IGNORE INTO folders VALUES (?)", (str(folder),))
        self.db.execute("COMMIT")
        # unclear, so no query for passed or failed runs returns it
        ref = f"newest-{count}"
        self.run_row(folder, self.NEWEST, "unclear", self.at(1), ref=ref, seq=1, changed_seq=1)
        statements, builds, steps = [], [], []
        real_connect, real_build = connection.connect, projects.authorize_folders

        def traced(*args, **kwargs):
            db = real_connect(*args, **kwargs)
            db.set_trace_callback(statements.append)
            db.set_progress_handler(lambda: steps.append(1) and 0, 100)
            return db

        def build(*args, **kwargs):
            builds.append(1)
            return real_build(*args, **kwargs)

        with (
            mock.patch.object(connection, "connect", traced),
            mock.patch.object(projects, "authorize_folders", build),
            # the hook's own deadline handler would replace the counter
            mock.patch.object(hooks_session, "limit_queries", lambda *_: None),
        ):
            card = self.hook(folder, session=str(count))
        self.assertEqual(len(builds), 1, "folders are authorized once per snapshot")
        db = real_connect(self.path)
        self.addCleanup(db.close)
        newest = db.execute("SELECT id FROM test_runs WHERE ref = ?", (ref,)).fetchone()[0]
        projects.authorize_folders(db, scope.scope_folders(db))
        plans = []
        for one in statements:
            if "test_runs" not in one or not one.lstrip().upper().startswith(("SELECT", "WITH")):
                continue
            rows = db.execute(one).fetchall()
            if any(value in (self.NEWEST, ref, newest) for row in rows for value in row):
                plans.append(" ".join(str(r[-1]) for r in db.execute(f"EXPLAIN QUERY PLAN {one}")))
        return card, len(steps), plans

    def test_runs_at_one_instant_are_not_all_sorted(self):
        _, small, _ = self.measure(1_000, tied=True)
        card, large, _ = self.measure(100_000, tied=True)
        self.assertIn(self.NEWEST, self.only_line(card, RUN_START))
        self.assertLess(
            large, 2 * small + 100, "the hook's work grows with the runs of one instant"
        )

    def test_latest_run_work_is_bounded(self):
        _, small, _ = self.measure(1_000)
        card, large, plans = self.measure(100_000)
        self.assertLess(large, 2 * small + 100, "the hook's work grows with the run history")
        self.assertIn(self.NEWEST, self.only_line(card, RUN_START))
        self.assertTrue(any("tests_time" in plan for plan in plans), plans)


if __name__ == "__main__":
    unittest.main()

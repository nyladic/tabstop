"""Test results in project status: recognised commands, results from the best evidence, privacy,
reading, display."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import sys
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tabstop.store.schema import SCHEMA_VERSION as CURRENT_SCHEMA

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import tabstop.hooks.catchup as tabstop_catchup
import tabstop.ingest.reader as tabstop_reader
import tabstop.ingest.repair as tabstop_repair
import tabstop.ingest.transcript as tabstop_transcript
from tabstop.core import projects as tabstop_projects
from tabstop.core import testparse
from tabstop.core import testruns as tabstop_testruns
from tabstop.hooks import catchup
from tabstop.render import status, testview
from tabstop.store import actions, connection, migrations, reader, scope
from test_store import NOW, StoreTest

UNITTEST_OK = (
    "..\n----------------------------------------------------------------------\nRan 2 tests in "
    "0.001s\n\nOK\n"
)
UNITTEST_BAD = (
    "F.\n======\nFAIL: "
    "test_a\n----------------------------------------------------------------------\nRan 2 tests "
    "in 0.001s\n\nFAILED (failures=1)\n"
)
PYTEST_OK = (
    "collected 3 items\n\n============================== 3 passed in 0.12s "
    "===============================\n"
)
PYTEST_BAD = (
    "FAILED t.py::a\n=========================== 1 failed, 2 passed in 0.12s "
    "============================\n"
)
NOISE = "npm ERR! something\nbuild failed to start\nall tests passed maybe\n"


def call(session, command, tid, uuid=None, **extra):
    block = {"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": command}}
    return session._append(
        {"type": "assistant", "message": {"role": "assistant", "content": [block]}, **extra}, uuid
    )


def result(session, tid, text, error=False, **extra):
    if error is True and not text.startswith(("This command", "Exit code")):
        text = "Exit code 1\n" + text  # what Claude Code prints when a command exits non-zero
    block = {"type": "tool_result", "tool_use_id": tid, "content": text}
    if error is not None:
        block["is_error"] = error
    return session._append(
        {"type": "user", "message": {"role": "user", "content": [block]}, **extra}
    )


class Runs(StoreTest):
    def run_one(self, command, text, error=False):
        s = self.session("r")
        s.typed("go")
        call(s, command, "t1")
        result(s, "t1", text, error)
        self.read()
        return self.rows("SELECT result, command FROM test_runs")

    def test_schema_seven_has_both_tables(self):
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(0,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM pending_tests"), [(0,)])

    def test_upgrade_from_four_and_six_keeps_every_row(self):
        for old in (4, 6):
            path = self.dir / f"old{old}.db"
            db = connection.connect(path)
            s = self.session(f"o{old}")
            s.typed("hello")
            s.ai("done\n\ndone: shipped it")
            reader.read_all(db, self.root, NOW)
            before = [
                db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("event_rows", "note_rows", "sources")
            ]
            db.execute("DROP TABLE IF EXISTS test_runs")
            db.execute("DROP TABLE IF EXISTS pending_tests")
            db.execute(f"PRAGMA user_version = {old}")
            db.close()
            db = connection.connect(path)
            self.addCleanup(db.close)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA)
            self.assertEqual(
                [
                    db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                    for t in ("event_rows", "note_rows", "sources")
                ],
                before,
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM test_runs").fetchone()[0], 0)

    def test_result_rules(self):
        cases = [
            ("python3 -m unittest discover -s tests", UNITTEST_OK, False, "passed"),
            ("python3 -m unittest", UNITTEST_BAD, True, "failed"),
            ("pytest -q > out.txt 2>&1", "", False, "passed"),
            ("cd /work/alpha && pytest", "", True, "failed"),
            ("pytest | tail -3", PYTEST_OK, False, "output says passed"),
            ("pytest | tail -3", PYTEST_BAD, False, "output says failed"),
            ("python3 -m unittest 2>&1 | tail -5", UNITTEST_OK, False, "output says passed"),
            ("python3 -m unittest 2>&1 | tail -5", UNITTEST_BAD, False, "output says failed"),
            (
                "go test ./... | cat",
                "ok  \tx/a\t0.1s\nok  \tx/b\t0.2s\n",
                False,
                "output says passed",
            ),
            (
                "go test ./... | cat",
                "ok  \tx/a\t0.1s\nFAIL\tx/b\t0.2s\n",
                False,
                "output says failed",
            ),
            (
                "cargo test | tail",
                "test result: ok. 3 passed; 0 failed\n",
                False,
                "output says passed",
            ),
            (
                "cargo test | tail",
                "test result: FAILED. 2 passed; 1 failed\n",
                False,
                "output says failed",
            ),
            (
                "npx jest | cat",
                "Tests:       1 failed, 4 passed, 5 total\n",
                False,
                "output says failed",
            ),
            ("rspec | cat", "5 examples, 0 failures\n", False, "output says passed"),
            ("mvn test | tail", "[INFO] BUILD SUCCESS\n", False, "output says passed"),
            ("pytest && echo done", NOISE, False, "unclear"),
            ("pytest | tail -3", NOISE, False, "unclear"),
            ("pytest; echo exit $?", "x\nexit 0\n", False, "passed"),
            ("pytest; echo exit $?", "x\nexit 1\n", False, "failed"),
            ("pytest; echo exit $?", "x\n", False, "unclear"),
            ("pytest | tail", "tests passed\n", False, "unclear"),
            ("pytest", "no flag, no summary", None, "unclear"),
            ("pytest", "This command requires approval", True, "unclear"),
            ("pytest", "Exit code 1\nboom", True, "failed"),
            ("git commit -m 'x'; pytest -q 2>&1 | tail -1", PYTEST_OK, False, "output says passed"),
            ("pytest", PYTEST_OK, None, "output says passed"),
        ]
        for number, (command, text, error, expected) in enumerate(cases):
            with self.subTest(command=command, text=text[:20], error=error):
                self.assertEqual(
                    self.run_one(command, text, error)[0][0]
                    if False
                    else self.judged(number, command, text, error),
                    expected,
                )

    def judged(self, number, command, text, error):
        s = self.session(f"c{number}")
        s.typed("go")
        call(s, command, f"id{number}")
        result(s, f"id{number}", text, error)
        self.read()
        return self.rows("SELECT result FROM test_runs WHERE session = ?", f"c{number}")[0][0]

    def test_other_commands_are_not_test_runs(self):
        s = self.session("o")
        s.typed("go")
        for number, command in enumerate(
            [
                "ls",
                "git commit -m 'fix\npytest -q\nmore'",
                "git commit -m 'pytest fixes'",
                "echo pytest",
                "python3 - <<'EOF'\npytest\nEOF",
                "grep -r 'go test' .",
            ]
        ):
            call(s, command, f"x{number}")
            result(s, f"x{number}", "ok")
        self.read()
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(0,)])

    def test_a_call_sent_to_the_background_never_shows_as_passed(self):
        s = self.session("bg")
        s.typed("go")
        block = {
            "type": "tool_use",
            "id": "b1",
            "name": "Bash",
            "input": {"command": "go test ./...", "run_in_background": True},
        }
        s._append({"type": "assistant", "message": {"role": "assistant", "content": [block]}})
        result(
            s,
            "b1",
            "Command running in background with ID: b1. You will be notified when it completes.",
            False,
        )
        self.read()
        self.assertEqual(self.rows("SELECT result FROM test_runs"), [("unclear",)])

    def test_each_runner_is_recognised(self):
        for number, command in enumerate(
            [
                "pytest",
                "python -m unittest",
                "go test ./...",
                "cargo test",
                "npm test",
                "yarn test",
                "pnpm test",
                "npx jest",
                "vitest run",
                "bundle exec rspec",
                "make test",
                "mvn test",
                "FOO=1 pytest -x",
            ]
        ):
            self.assertEqual(self.judged(number, command, "", False), "passed", command)

    def test_call_and_result_in_different_reads(self):
        s = self.session("split")
        s.typed("go")
        call(s, "python3 -m unittest", "late")
        self.read()
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(0,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM pending_tests"), [(1,)])
        result(s, "late", UNITTEST_BAD, True)
        self.read()
        self.assertEqual(self.rows("SELECT result FROM test_runs"), [("failed",)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM pending_tests"), [(0,)])

    def test_repeat_reads_and_repairs_add_no_duplicates(self):
        self.run_one("pytest", "")
        self.read()
        self.db.execute("DELETE FROM meta WHERE key LIKE 'r7:%' OR key = 'repair_7'")
        tabstop_repair.run(self.db)
        tabstop_repair.run(self.db)
        self.read()
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(1,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM pending_tests"), [(0,)])

    def test_repair_brings_back_history_and_deletes_nothing(self):
        self.run_one("pytest", "")
        self.db.execute("DELETE FROM test_runs")
        self.db.execute("DELETE FROM meta WHERE key LIKE 'r7:%' OR key = 'repair_7'")
        before = self.rows("SELECT COUNT(*) FROM event_rows")
        tabstop_repair.run(self.db)
        self.assertEqual(self.rows("SELECT result FROM test_runs"), [("passed",)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM event_rows"), before)
        self.assertEqual(self.rows("SELECT value FROM meta WHERE key = 'repair_7'"), [(1,)])

    def test_repair_judges_again_only_the_runs_an_older_reader_left_unclear(self):
        filtered = "Ran 12 tests in 1.5s\nOK (skipped=2)\nShell cwd was reset to /work/x"
        s = self.session("r")
        s.typed("go")
        call(s, "python3 -m unittest discover -s tests 2>&1 | grep -E 'Ran|OK'", "t1")
        result(s, "t1", filtered)
        call(s, "pytest", "t2")
        result(s, "t2", PYTEST_OK)
        self.read()
        self.db.execute("UPDATE test_runs SET result = 'unclear' WHERE command LIKE 'python3%'")
        self.db.execute("UPDATE test_runs SET result = 'failed' WHERE command = 'pytest'")
        self.db.execute("DELETE FROM meta WHERE key LIKE 'r8:%' OR key = 'repair_8'")
        tabstop_repair.run(self.db)
        tabstop_repair.run(self.db)
        self.assertEqual(
            sorted(self.rows("SELECT command, result FROM test_runs")),
            [
                ("pytest", "failed"),
                ("python3 -m unittest discover -s tests 2>&1", "output says passed"),
            ],
        )
        self.assertEqual(self.rows("SELECT value FROM meta WHERE key = 'repair_8'"), [(1,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM pending_tests"), [(0,)])

    def test_command_has_no_env_or_secrets_and_is_stored_whole(self):
        rows = self.run_one(
            "API_TOKEN=abc123 DB=x pytest --token sk-abcdefghijkl tests/ " + "very_long_name_" * 8,
            "",
        )
        command = rows[0][1]
        self.assertTrue(command.startswith("pytest"))
        self.assertTrue(
            command.endswith("very_long_name_" * 8), command
        )  # nothing is cut under 2,000
        for secret in ("abc123", "sk-abcdefghijkl", "API_TOKEN"):
            self.assertNotIn(secret, command)
        rows = self.run_one("pytest password=hunter2 Bearer abc.def", "")
        self.assertNotIn("hunter2", rows[0][1])

    def test_a_wrapper_in_front_of_a_test_command_still_counts_as_a_test_run(self):
        for command, stored in (
            (
                "timeout 280 python3 -m unittest discover -s tests",
                "python3 -m unittest discover -s tests",
            ),
            ("timeout -k 5 --signal=KILL 2m pytest -q", "pytest -q"),
            ("nice -n 19 go test ./...", "go test ./..."),
            ("nice -19 cargo test", "cargo test"),
            ("ionice -c 3 make test", "make test"),
            ("env GOFLAGS=-p=1 go test ./...", "go test ./..."),
            ("env -u TOKEN pytest", "pytest"),
            ("flock -o /tmp/l nice -n 19 env A=1 go test ./...", "go test ./..."),
            ("flock -w 5 /tmp/l pytest", "pytest"),
            ("stdbuf -oL -e L pytest", "pytest"),
            ("time go test ./...", "go test ./..."),
            ("flock \"/tmp/test lock\" pytest -k 'a  b'", "pytest -k 'a b'"),
            ("time -p pytest", "pytest"),
            ("cd api && timeout 60 pytest", "pytest"),
        ):
            found = testparse.recognise(command)
            self.assertIsNotNone(found, command)
            self.assertEqual(found["command"], stored)
            self.assertTrue(found["alone"], command)

    def test_a_wrapper_that_runs_something_else_is_not_a_test_run(self):
        for command in (
            "timeout 5 curl example.com",
            "nice -n 19 ls",
            "env",
            "timeout 5",
            "flock /tmp/l",
            "nice",
            "env --help pytest",
            "nice --version pytest",
            "timeout --help pytest",
            "env time -f pytest true",
            "flock 'unclosed pytest",
            'timeout "--help" pytest',
            "ionice -h pytest",
            "env time -vf pytest true",
            "flock /tmp/test\\ pytest true",
            "timeout soon pytest",
            "env -- pytest",
            "time -v pytest",
            "time -f %e pytest",
            "timeout 5 FOO=1 pytest",
            "flock >/dev/null pytest",
            "flock -n -E 0 . pytest",
        ):
            self.assertIsNone(testparse.recognise(command), command)

    def test_a_secret_on_a_wrapped_command_is_not_stored(self):
        self.assertEqual(
            testparse.recognise("env API_TOKEN=abc123 timeout 60 pytest")["command"],
            "pytest",
        )

    def test_status_dates_each_run_so_an_old_run_cannot_pass_for_today(self):
        def noon(year, month, day):
            return (
                datetime(year, month, day, 12).astimezone(timezone.utc).isoformat()
            )  # local noon, whatever zone the run pins

        runs = [
            {"at": noon(2026, 11, 6), "result": "passed", "command": "pytest", "shown": "pytest"},
            {
                "at": noon(2026, 10, 30),
                "result": "failed",
                "command": "pytest -x",
                "shown": "pytest -x",
            },
        ]
        rows = [testview.run_item(run, date(2026, 11, 11)) for run in runs]
        self.assertEqual(
            [row[1:] for row in rows],
            [("pytest", "passed", "6 Nov"), ("pytest -x", "failed", "30 Oct")],
        )

    def test_no_tests_means_no_section(self):
        self.session("n").typed("hello")
        self.read()
        project = self.rows("SELECT project FROM event_rows")[0][0]
        self.assertNotIn("\ntests ", status.status_view(self.db, project, NOW))

    def test_status_shows_the_newest_three_and_all_with_everything(self):
        s = self.session("many")
        s.typed("go")
        for number in range(7):
            call(s, f"pytest tests/t{number}.py", f"m{number}")
            result(s, f"m{number}", "")
        self.read()
        project = self.rows("SELECT project FROM event_rows")[0][0]
        text = status.status_view(self.db, project, NOW, sections=("tests",))
        self.assertIn("7 runs, 7 with a result.", text)
        self.assertEqual(text.count("pytest tests/"), 5)  # the newest 5 only
        self.assertIn("2 more runs with tabstop status alpha --tests --all.", text)
        every = status.status_view(self.db, project, NOW, sections=("tests",), everything=True)
        for number in range(7):
            self.assertIn(f"t{number}.py", every)
        self.assertEqual(
            sorted((f"t{n}.py" for n in range(7)), key=every.index),
            [f"t{n}.py" for n in range(6, -1, -1)],  # newest first
        )
        self.assertNotIn("more runs", every)

    def test_erase_removes_runs_linked_to_the_event(self):
        s = self.session("e")
        s.typed("go")
        block = {"type": "tool_use", "id": "e1", "name": "Bash", "input": {"command": "pytest"}}
        s._append(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "running it"}, block],
                },
            },
            "ev-1",
        )
        result(s, "e1", "")
        self.read()
        self.assertEqual(len(self.rows("SELECT * FROM test_runs")), 1)
        actions.erase(self.db, "ev-1")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(0,)])
        self.db.execute("DELETE FROM sources")
        self.read()
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(0,)])

    def test_ignore_hides_and_skips(self):
        s = self.session("i", cwd="/work/secret")
        s.typed("go")
        call(s, "pytest", "i1")
        result(s, "i1", "")
        self.read()
        project = self.rows("SELECT project FROM test_runs")[0][0]
        scope.ignore(self.db, "/work/secret")
        self.assertNotIn("\ntests ", status.status_view(self.db, project, NOW))
        call(s, "pytest -x", "i2")
        result(s, "i2", "")
        self.read()
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(1,)])

    def test_a_throwaway_folder_is_skipped(self):
        s = self.session("tmp", cwd="/tmp/scratch-tabstop")
        s.typed("go")
        call(s, "pytest", "w1")
        result(s, "w1", "")
        self.read()
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(0,)])

    def test_subagent_file_gives_test_runs_only(self):
        with mock.patch.dict(
            os.environ,
            {"TABSTOP_TRANSCRIPTS": str(self.root), "TABSTOP_DB": str(self.dir / "test.db")},
        ):
            self.subagent_case()

    def subagent_case(self):
        main = self.session("main")
        main.typed("go")
        sub = self.session("agent-9", folder="proj/main/subagents")
        sub.typed("secret subagent talk", origin=None, isSidechain=True)
        sub.ai("I will say secret things", isSidechain=True)
        call(sub, "python3 -m unittest", "s1", isSidechain=True)
        result(sub, "s1", UNITTEST_BAD, True, isSidechain=True)
        self.assertEqual(list(catchup.walk_transcripts(self.root)), [main.path])
        self.assertEqual([p[0] for p in tabstop_reader.pending(self.db)], [main.path])
        self.assertIn(sub.path, [p[0] for p in tabstop_reader.pending(self.db, subagents=True)])
        self.read()  # the read every command and hook makes never walks subagent files
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_cursors"), [(0,)])
        tabstop_reader.sweeps(self.db)
        self.assertEqual(self.rows("SELECT session, result FROM test_runs"), [("main", "failed")])
        self.assertNotIn("agent", self.rows("SELECT source FROM test_runs")[0][0])
        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM sources WHERE session LIKE 'agent%'"), [(0,)]
        )
        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM sources"), [(1,)]
        )  # one row per real session; the subagent's cursor is elsewhere
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_cursors"), [(1,)])
        sub.typed("later", origin=None, isSidechain=True)
        call(sub, "pytest", "s2", isSidechain=True)
        result(sub, "s2", "", False, isSidechain=True)
        tabstop_reader.sweeps(self.db)
        tabstop_reader.sweeps(self.db)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(2,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM sources"), [(1,)])
        sub.queued("typed while the subagent worked")
        tabstop_reader.sweeps(self.db)
        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM event_rows WHERE text LIKE '%subagent worked%'"), [(0,)]
        )
        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM event_rows WHERE text LIKE '%secret%'"), [(0,)]
        )
        self.assertEqual(self.rows("SELECT COUNT(*) FROM work"), [(0,)])

    def test_secret_values_are_removed_whole(self):
        for command, gone in [
            ('pytest --password "alpha beta" tests/', ("alpha", "beta")),
            ("pytest --token abc tests/", ("abc",)),
            ('API_KEY="a b" pytest', ("a b",)),
            ("pytest --api-key=xyz -q", ("xyz",)),
            ("pytest --secret 'one two' -q", ("one", "two")),
            ('pytest -p "x y', ("x y",)),
        ]:
            stored = self.run_one(command, "")[0][1]
            self.assertTrue(stored.startswith("pytest"), stored)
            for word in gone:
                self.assertNotIn(word, stored, command)
            self.db.execute("DELETE FROM test_runs")
            self.db.execute("DELETE FROM sources")

    def test_a_background_step_is_never_passed(self):
        for number, command in enumerate(
            ["pytest &", "pytest tests/ > out.txt 2>&1 &", "cd x && pytest &"]
        ):
            self.assertEqual(self.judged(number, command, "[1] 4242", False), "unclear", command)

    def test_a_go_package_rerun_green_shows_the_last_result(self):
        for number, (text, expected) in enumerate(
            [
                ("FAIL\tx/a\t1s\nok  \tx/a\t1s\n", "output says passed"),
                ("ok  \tx/a\t1s\nFAIL\tx/a\t1s\n", "output says failed"),
                ("ok  \tx/a\t1s\nFAIL\tx/b\t1s\nFAIL\n", "output says failed"),
            ]
        ):
            self.assertEqual(self.judged(number, "go test ./... | cat", text, False), expected)

    def test_ignore_purges_pending_and_hides_by_cwd_under_a_wider_root(self):
        self.db.execute(
            "INSERT INTO pending_tests (ref, session, event_ref, at, command, runner, alone, "
            "marker, cwd, root, source) VALUES "
            "('p1','s','e','2026-11-01T10:00:00Z','pytest','pytest',1,0,'/repo/private','/repo','x')"
        )
        for ref, cwd in (("r1", "/repo/private"), ("r2", "/repo/public")):
            self.db.execute(
                "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, "
                "source, cwd, root) VALUES "
                "('p','s',?,?,'2026-11-01T10:00:00Z','pytest','passed','x',?,'/repo')",
                (ref, "e" + ref, cwd),
            )
        scope.ignore(self.db, "/repo/private")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM pending_tests"), [(0,)])
        self.assertEqual(
            self.rows("SELECT ref, hidden FROM test_runs ORDER BY ref"), [("r1", 1), ("r2", 0)]
        )

    def test_a_call_from_an_ignored_folder_is_never_parked(self):
        scope.ignore(self.db, "/work/secret")
        s = self.session("ig", cwd="/work/secret")
        s.typed("go")
        call(s, "pytest", "g1")
        self.read()
        self.assertEqual(self.rows("SELECT COUNT(*) FROM pending_tests"), [(0,)])

    def noted_run(self):
        s = self.session("n7")
        s.typed("go")
        block = {"type": "tool_use", "id": "n1", "name": "Bash", "input": {"command": "pytest"}}
        s._append(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "tabstop done: shipped it"}, block],
                },
            },
            "ev-n",
        )
        result(s, "n1", "")
        self.read()
        return self.rows("SELECT ref FROM note_rows")[0][0]

    def test_erasing_a_note_keeps_its_runs_gone_after_repair_and_reread(self):
        note = self.noted_run()
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(1,)])
        actions.erase(self.db, note)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(0,)])
        self.db.execute("DELETE FROM meta WHERE key LIKE 'r7:%' OR key = 'repair_7'")
        tabstop_repair.run(self.db)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(0,)])
        self.db.execute("DELETE FROM sources")
        self.read()
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(0,)])

    def test_erasing_a_reply_leaves_a_run_recorded_on_a_separate_line(self):
        s = self.session("sep")
        s.typed("go")
        s.ai("running it", uuid="reply-1")
        call(s, "pytest", "q1", uuid="call-1")
        result(s, "q1", "")
        self.read()
        actions.erase(self.db, "reply-1")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(1,)])

    def test_rebuild_replaces_runs_and_replays_subagents(self):
        with mock.patch.dict(
            os.environ,
            {"TABSTOP_TRANSCRIPTS": str(self.root), "TABSTOP_DB": str(self.dir / "test.db")},
        ):
            main = self.session("main")
            main.typed("go")
            call(main, "pytest", "m1")
            result(main, "m1", "")
            sub = self.session("agent-1", folder="proj/main/subagents")
            call(sub, "python3 -m unittest", "s1", isSidechain=True)
            result(sub, "s1", UNITTEST_BAD, True, isSidechain=True)
            self.read()
            tabstop_reader.sweeps(self.db)
            self.db.execute(
                "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, "
                "source, cwd, root) VALUES "
                "('p','s','stale','e','2026-11-01T10:00:00Z','x','passed','x','/a','/a')"
            )
            self.db.execute(
                "INSERT INTO pending_tests (ref, session, event_ref, at, command, runner, alone, "
                "marker, cwd, root, source) VALUES "
                "('stale2','s','e','2026-11-01T10:00:00Z','x','pytest',1,0,'/a','/a','x')"
            )
            reader.rebuild(self.db, self.root)
            self.assertEqual(sorted(self.rows("SELECT ref FROM test_runs")), [("m1",), ("s1",)])
            self.assertEqual(self.rows("SELECT COUNT(*) FROM pending_tests"), [(0,)])

    def test_pending_does_not_walk_every_file_before_the_deadline(self):
        import time

        walked = []

        def many(_root):
            for number in range(500):
                walked.append(number)
                yield Path(f"/nowhere/{number}.jsonl")

        with (
            mock.patch.object(tabstop_catchup, "walk_transcripts", many),
            mock.patch.object(tabstop_catchup, "walk_subagents", many),
        ):
            self.assertIsNone(tabstop_reader.pending(self.db, time.monotonic() - 1, subagents=True))
        self.assertLess(len(walked), 5)

    def test_a_tests_only_scan_yields_no_conversation_at_all(self):
        sub = self.session("agent-t", folder="proj/t/subagents")
        sub.queued("queued words")
        sub.typed("typed words", isSidechain=True)
        scan = tabstop_transcript.scan_claude(sub.path, tests_only=True)
        self.assertEqual((scan.events, scan.work), ([], []))

    def test_a_queued_message_in_a_subagent_file_is_not_stored(self):
        main = self.session("qm")
        main.typed("go")
        sub = self.session("agent-q", folder="proj/qm/subagents")
        sub.queued("secret queued words")
        with mock.patch.dict(
            os.environ,
            {"TABSTOP_TRANSCRIPTS": str(self.root), "TABSTOP_DB": str(self.dir / "test.db")},
        ):
            tabstop_reader.sweeps(self.db)
        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM event_rows WHERE text LIKE '%queued words%'"), [(0,)]
        )


if __name__ == "__main__":
    unittest.main()


class LastFindings(unittest.TestCase):
    def test_the_value_after_a_sensitive_flag_goes_even_if_it_looks_like_a_flag(self):
        from tabstop.core.testparse import strip_secrets

        cleaned = strip_secrets('pytest --password "-alpha beta" -q')
        self.assertNotIn("alpha", cleaned)
        self.assertIn("-q", cleaned)

    def test_an_authorization_header_goes_whole(self):
        from tabstop.core.testparse import strip_secrets

        cleaned = strip_secrets('pytest -H "Authorization: Basic dXNlcjpwYXNz" tests')
        self.assertNotIn("dXNlcjpwYXNz", cleaned)
        self.assertNotIn("Basic", cleaned)

    def test_a_background_test_is_never_alone_even_after_a_digit(self):
        from tabstop.core.testparse import split_steps

        self.assertTrue(
            any(operator == "&" for operator, _ in split_steps("pytest tests/test1& echo done"))
        )
        self.assertEqual(len(split_steps("pytest tests/test1 2>&1")), 1)


def run_folder(command, here):
    """The one folder a test command ran in, or the common folder of its test paths, or None."""
    found = testparse.run_places(command, here)
    return None if found is None else os.path.commonpath(found)


class RunFolder(StoreTest):
    """A test run is filed under the folder it ran in, never the session's start folder."""

    BETA = "/work/beta"

    def test_each_command_shape_finds_its_folder(self):
        here = "/work/alpha"
        cases = [
            ("cd /work/beta && python3 -m unittest test_x", self.BETA),
            ("cd /work/beta && python3 -m pytest", self.BETA),
            (
                "cd /work/beta/tests && env -u X A=1 python3 -m unittest test_x 2>&1",
                "/work/beta/tests",
            ),
            (
                "cd /work/beta/tests && for m in a b; do python3 -m unittest $m; done",
                "/work/beta/tests",
            ),
            (f"cd {self.dir}; pytest", str(self.dir)),
            ("pytest --basetemp /srv/tmp/x tests", here),
            ("cd /work/beta || exit 1 && pytest", self.BETA),
            ("make lint || pytest", here),
            ("pytest /work/beta/tests/a /work/beta/tests/b", "/work/beta/tests"),
            ("pytest /work/project.v1", "/work/project.v1"),
            ("pytest --junit-prefix team/service", here),
            ("pytest -q /work/beta/tests", here),  # not there, so maybe an option's value
            ("pytest ../beta/tests", "/work/beta/tests"),
            ("python3 -m unittest test_x test_y", here),
            ("if true; then echo x; fi; cd /work/beta && pytest", self.BETA),
            ("pytest /work/project.v1/test_a.py", "/work/project.v1"),
            ("pytest /work/one/tests /work/two/tests", "/work"),
            ("pytest -p no:cache --rootdir=/work/beta tests", here),
            ("(cd /work/beta && pytest)", self.BETA),
            ("(cd /work/beta && make build) && pytest", here),
            ("pushd /work/beta && pytest && popd", self.BETA),
            ("pushd /work/beta && popd && pytest", here),
            ("cd tests && pytest", "/work/alpha/tests"),
            ("cd .. && cd beta && pytest", self.BETA),
            ("pytest /work/beta/tests/test_x.py::TestA", "/work/beta/tests"),
            ("python3 -m unittest discover -s /work/beta/tests", "/work/beta/tests"),
            ("make --directory=/work/beta test", self.BETA),
            ("npm test --prefix /work/beta", self.BETA),
            ("cargo test --manifest-path /work/beta/Cargo.toml", self.BETA),
            ("env -C /work/beta pytest", self.BETA),
            ("git -C /work/beta stash && pytest", here),
            ("cd /work/beta | cat; pytest", here),
            ("pytest", here),
        ]
        for command, folder in cases:
            with self.subTest(command=command):
                self.assertEqual(run_folder(command, here), folder)

    def test_a_folder_it_cannot_know_gives_no_folder(self):
        for command in (
            "if false; then cd /work/beta; fi; pytest",
            "for d in a b; do cd /work/$d; done; pytest",
            "false && cd /work/beta; pytest",
            "false && cd /work/beta && echo ok; pytest",
            "cd /missing && echo ok || pytest",
            "true || cd /work/beta && pytest",
            "cd /missing/folder; pytest",
            'cd "$DIR" && pytest',
            "cd - && pytest",
            "cd `pwd` && pytest",
            "popd && pytest",
        ):
            with self.subTest(command=command):
                self.assertIsNone(run_folder(command, "/work/alpha"))
        self.assertIsNone(run_folder("cd tests && pytest", ""))

    def test_test_paths_in_two_projects_file_the_run_under_neither(self):
        s = self.session("r")
        s.typed("go")
        call(s, "pytest /srv/one/tests /opt/two/tests", "t1")
        result(s, "t1", PYTEST_BAD, True)
        self.read()
        self.assertEqual(self.stored(), [])

    def test_test_paths_in_two_projects_under_a_project_folder_are_no_ones(self):
        def locate(cwd, _current):  # /work is a repository holding two other repositories
            for top in ("/work/a", "/work/b"):
                if cwd == top or cwd.startswith(top + "/"):
                    return cwd, top
            return cwd, "/work"

        place = tabstop_transcript.run_place
        self.assertIsNone(place("pytest /work/a/tests /work/b/tests", "/work", "/work", locate))
        self.assertEqual(
            place("pytest /work/a/tests/x /work/a/tests/y", "/work", "/work", locate),
            ("/work/a/tests", "/work/a"),
        )

    def test_a_bare_folder_name_that_is_there_is_a_test_path(self):
        (self.dir / "sub").mkdir()
        here = str(self.dir)
        self.assertEqual(run_folder("pytest sub", here), str(self.dir / "sub"))
        self.assertEqual(run_folder("pytest -k sub missing", here), here)
        self.assertEqual(run_folder("python3 -m unittest test_x", here), here)
        self.assertEqual(run_folder("pytest -s sub", here), str(self.dir / "sub"))
        self.assertEqual(run_folder(f"pytest -x -q {self.dir}/sub", here), str(self.dir / "sub"))

    def test_home_is_expanded(self):
        with mock.patch.dict(os.environ, {"HOME": "/srv/someone"}):
            self.assertEqual(
                run_folder("cd ~/work/beta && pytest", "/work/alpha"),
                "/srv/someone/work/beta",
            )
            self.assertEqual(run_folder("cd $HOME/x && pytest", "/work/alpha"), "/srv/someone/x")

    def stored(self):
        return self.rows("SELECT project, cwd, root, hidden FROM test_runs ORDER BY id")

    def test_a_run_in_another_folder_is_filed_under_that_folder(self):
        s = self.session("r")
        s.typed("go")
        call(s, "cd /work/beta/tests && python3 -m unittest test_x 2>&1", "t1")
        result(s, "t1", UNITTEST_BAD)
        call(s, "cd tests && python3 -m unittest test_y", "t2")
        result(s, "t2", UNITTEST_OK)
        call(s, 'cd "$DIR" && pytest', "t3")
        result(s, "t3", PYTEST_BAD, True)
        self.read()
        # /work/beta/tests is in no git repository, so it is its own project, as a session
        # started there would be
        tests, alpha = (
            tabstop_projects.project_id("/work/beta/tests"),
            tabstop_projects.project_id("/work/alpha"),
        )
        self.assertEqual(
            self.stored(),
            [
                (tests, "/work/beta/tests", "/work/beta/tests", 0),
                (alpha, "/work/alpha/tests", "/work/alpha", 0),
            ],
        )

    def test_a_subagent_run_follows_its_own_entry_folder(self):
        with mock.patch.dict(
            os.environ,
            {"TABSTOP_TRANSCRIPTS": str(self.root), "TABSTOP_DB": str(self.dir / "test.db")},
        ):
            main = self.session("main")
            main.typed("go")
            sub = self.session("agent-9", folder="proj/main/subagents", cwd="/work/alpha")
            call(sub, "cd /work/beta && pytest", "s1", isSidechain=True)
            result(sub, "s1", PYTEST_BAD, True, isSidechain=True)
            sub.cwd = self.BETA
            call(sub, "pytest", "s2", isSidechain=True)
            result(sub, "s2", PYTEST_OK, False, isSidechain=True)
            self.read()
            tabstop_reader.sweeps(self.db)
        beta = tabstop_projects.project_id(self.BETA)
        self.assertEqual([row[0] for row in self.stored()], [beta, beta])

    def test_repair_refiles_runs_an_older_reader_filed_under_the_start_folder(self):
        s = self.session("r")
        s.typed("go")
        call(s, "cd /work/beta && pytest", "t1")
        result(s, "t1", PYTEST_BAD, True)
        call(s, "pytest", "t2")
        result(s, "t2", PYTEST_OK)
        self.read()
        alpha = tabstop_projects.project_id("/work/alpha")
        # what an older reader stored, and a run it kept from a folder no one can know
        self.db.execute(
            "UPDATE test_runs SET project = ?, cwd = '/work/alpha', root = '/work/alpha'", (alpha,)
        )
        self.db.execute(
            "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, source, "
            "cwd, root) SELECT project, session, 't9', event_ref, at, command, 'failed', source, "
            "cwd, root FROM test_runs WHERE ref = 't2'"
        )
        call(s, 'cd "$DIR" && pytest', "t9")
        result(s, "t9", PYTEST_BAD, True)
        self.read()
        self.db.execute("DELETE FROM meta WHERE key LIKE 'r10:%' OR key = 'repair_10'")
        tabstop_repair.run(self.db)
        tabstop_repair.run(self.db)
        beta = tabstop_projects.project_id(self.BETA)
        self.assertEqual(
            self.stored(),
            [
                (beta, self.BETA, self.BETA, 0),
                (alpha, "/work/alpha", "/work/alpha", 0),
                # kept, never deleted, and hidden as folder unknown, as a new run would be left out
                (alpha, "/work/alpha", "/work/alpha", 1),
            ],
        )
        self.assertEqual(self.rows("SELECT value FROM meta WHERE key = 'repair_10'"), [(1,)])

    KIT_COMMAND = (
        "cd ~/work/clone && TABSTOP_DB=$HOME/work/scratch/s.db python3 -m unittest "
        'tests.test_leftovers 2>&1 | grep -E "FAIL|Error" | head -20 ; '
        "sed -n 1,40p src/tabstop/render/status.py"
    )

    def kit_session(self):
        """A subagent of a session started in /work/alpha runs the tests of a clone in ~/work, as
        the owner's kit found it."""
        clone = "/srv/someone/work/clone"
        main = self.session("main")
        main.typed("go")
        sub = self.session("agent-9", folder="proj/main/subagents", cwd="/work/alpha")
        call(sub, self.KIT_COMMAND, "k1", isSidechain=True)
        result(sub, "k1", UNITTEST_BAD, False, isSidechain=True)
        return clone

    def read_all(self):
        with mock.patch.dict(
            os.environ,
            {"TABSTOP_TRANSCRIPTS": str(self.root), "TABSTOP_DB": str(self.dir / "test.db")},
        ):
            self.read()
            tabstop_reader.sweeps(self.db)

    def test_the_kit_command_is_filed_under_the_clone_it_ran_in(self):
        with mock.patch.dict(os.environ, {"HOME": "/srv/someone"}):
            clone = self.kit_session()
            self.assertEqual(run_folder(self.KIT_COMMAND, "/work/alpha"), clone)
            self.read_all()
        self.assertEqual(self.rows("SELECT cwd, agent, hidden FROM test_runs"), [(clone, "9", 0)])

    def test_runs_an_older_reader_filed_stay_off_the_start_folder_until_checked(self):
        with mock.patch.dict(os.environ, {"HOME": "/srv/someone"}):
            clone = self.kit_session()
            self.read_all()
            alpha = tabstop_projects.project_id("/work/alpha")
            # what the older reader stored: every run under the session's start folder
            self.db.execute(
                "UPDATE test_runs SET project = ?, cwd = '/work/alpha', root = '/work/alpha'",
                (alpha,),
            )
            self.db.execute(
                "DELETE FROM meta WHERE key LIKE 'r10:%' OR key IN ('repair_10', 'parked_10')"
            )
            self.db.close()
            self.db = connection.connect(self.dir / "test.db")  # the upgraded Tabstop opens it
            # before the re-read reaches it, no screen credits the start folder with the run
            self.assertEqual(self.rows("SELECT hidden FROM test_runs"), [(2,)])
            self.assertEqual(
                self.rows("SELECT COUNT(*) FROM test_runs WHERE project = ? AND hidden = 0", alpha),
                [(0,)],
            )
            tabstop_repair.run(self.db)
        project = tabstop_projects.project_id(clone)
        self.assertEqual(
            self.rows("SELECT project, cwd, hidden FROM test_runs"), [(project, clone, 0)]
        )

    def test_a_project_whose_older_runs_wait_says_so_and_needs_nothing(self):
        from tabstop.render import facts

        with mock.patch.dict(os.environ, {"HOME": "/srv/someone"}):
            self.kit_session()
            self.read_all()
            alpha = tabstop_projects.project_id("/work/alpha")
            self.db.execute(
                "UPDATE test_runs SET project = ?, cwd = '/work/alpha', root = '/work/alpha'",
                (alpha,),
            )
            self.db.execute(
                "DELETE FROM meta WHERE key LIKE 'r10:%' OR key IN ('repair_10', 'parked_10')"
            )
            self.db.close()
            self.db = connection.connect(self.dir / "test.db")
        tabstop_testruns.allow_folders(self.db)
        self.assertEqual(
            facts.proof_item(self.db, alpha), ("tests", "older test runs are still being checked")
        )
        self.assertFalse(facts.needs_you(self.db, alpha, 0, NOW))
        # the project the run really ran in may get it back, so its line waits too
        clone = tabstop_projects.project_id("/srv/someone/work/clone")
        self.db.execute(
            "INSERT INTO work (session, ref, turn, project, cwd, at, byte, path) VALUES "
            "('w', 'w1', 1, ?, '/srv/someone/work/clone', '2026-11-10T09:00:00Z', 0, 'a.py')",
            (clone,),
        )
        self.assertEqual(
            facts.proof_item(self.db, clone), ("tests", "older test runs are still being checked")
        )

    def test_set_aside_runs_of_a_transcript_that_is_off_wait_as_away(self):
        with mock.patch.dict(os.environ, {"HOME": "/srv/someone"}):
            self.kit_session()
            self.read_all()
            self.db.execute(
                "DELETE FROM meta WHERE key LIKE 'r10:%' OR key IN ('repair_10', 'parked_10')"
            )
            self.db.close()
            self.db = connection.connect(self.dir / "test.db")
            self.assertTrue(migrations.parked_runs(self.db))
            scope.remove_scope(self.db, None)
            scope.add_scope(self.db, self.BETA)  # the session's folder is off
            tabstop_repair.run(self.db)
        # nothing is left waiting, so no screen keeps saying the check is under way, and the run
        # is still left out until the folder is on and its transcript read again
        self.assertEqual(self.rows("SELECT hidden FROM test_runs"), [(3,)])
        self.assertFalse(migrations.parked_runs(self.db))
        # nothing changed, so no command starts a reader that would only fail the same way
        self.assertFalse(migrations.away_back(self.db))
        scope.add_scope(self.db, "/work/alpha")
        self.assertTrue(migrations.away_back(self.db))

    def older_reader(self):
        """Make the stored runs look as an older reader left them, then open the store again."""
        alpha = tabstop_projects.project_id("/work/alpha")
        self.db.execute(
            "UPDATE test_runs SET project = ?, cwd = '/work/alpha', root = '/work/alpha'", (alpha,)
        )
        self.db.execute(
            "DELETE FROM meta WHERE key LIKE 'r10:%' OR key IN ('repair_10', 'parked_10')"
        )
        self.db.close()
        self.db = connection.connect(self.dir / "test.db")
        return alpha

    def test_runs_of_a_transcript_that_is_gone_stay_out_and_come_back_with_it(self):
        s = self.session("gone")
        s.typed("go")
        call(s, "cd /work/beta && pytest", "t1")
        result(s, "t1", PYTEST_BAD, True)
        self.read()
        away = s.path.with_suffix(".away")
        s.path.rename(away)
        alpha = self.older_reader()
        # its folder can not be checked, so it counts for no project, not for the start folder
        self.assertEqual(self.rows("SELECT hidden FROM test_runs"), [(3,)])
        tabstop_repair.run(self.db)
        self.assertEqual(self.rows("SELECT project, hidden FROM test_runs"), [(alpha, 3)])
        self.assertFalse(migrations.parked_runs(self.db))
        self.assertFalse(migrations.away_back(self.db))
        away.rename(s.path)
        # a command sees it is back and starts the reader, whose re-read files the run
        self.assertTrue(migrations.away_back(self.db))
        tabstop_repair.run(self.db)
        beta = tabstop_projects.project_id(self.BETA)
        self.assertEqual(self.rows("SELECT project, hidden FROM test_runs"), [(beta, 0)])

    def test_runs_of_a_subagent_file_that_is_gone_wait_as_away(self):
        with mock.patch.dict(os.environ, {"HOME": "/srv/someone"}):
            clone = self.kit_session()
            self.read_all()
            sub = next(self.root.rglob("agent-9.jsonl"))
            away = sub.with_suffix(".away")
            sub.rename(away)
            self.older_reader()
            tabstop_repair.run(self.db)
            # the main transcript is there but the subagent's is not, so its run can not be
            # checked, and nothing keeps saying it is being checked
            self.assertEqual(self.rows("SELECT hidden FROM test_runs"), [(3,)])
            self.assertFalse(migrations.parked_runs(self.db))
            self.assertFalse(migrations.away_back(self.db))
            away.rename(sub)
            self.assertTrue(migrations.away_back(self.db))
            tabstop_repair.run(self.db)
        project = tabstop_projects.project_id(clone)
        self.assertEqual(self.rows("SELECT project, hidden FROM test_runs"), [(project, 0)])

    def test_runs_of_a_transcript_that_can_not_be_read_to_its_end_wait_as_away(self):
        s = self.session("cut")
        s.typed("go")
        call(s, "cd /work/beta && pytest", "t1")
        result(s, "t1", PYTEST_BAD, True)
        self.read()
        self.older_reader()
        whole = s.path.read_bytes()
        s.path.write_bytes(whole[: len(whole) // 2])  # shorter than what was read before
        tabstop_repair.run(self.db)
        self.assertEqual(self.rows("SELECT hidden FROM test_runs"), [(3,)])
        self.assertFalse(migrations.parked_runs(self.db))

    def older_edits(self):
        """An edit of another repository's file, as an older reader stored it."""
        s = self.session("edits")
        s.typed("go")
        s.tool_edit("Edit", "/work/beta/x.py")
        self.read()
        self.db.execute("UPDATE work SET path = '', outside = 0")
        return s

    def test_edits_an_older_reader_filed_wait_and_are_filed_again(self):
        from tabstop.core import proof

        self.older_edits()
        alpha = self.older_reader()
        self.assertEqual(self.rows("SELECT hidden FROM work"), [(2,)])
        tabstop_testruns.allow_folders(self.db)
        self.assertEqual(proof.read(self.db, alpha).state, "checking")
        tabstop_repair.run(self.db)
        # filed as a read today files it, outside the project, so it counts for no tests line
        self.assertEqual(self.rows("SELECT path, outside, hidden FROM work"), [("", 1, 0)])
        tabstop_testruns.allow_folders(self.db)
        self.assertEqual(proof.read(self.db, alpha).state, "none")

    def test_edits_are_filed_again_in_a_store_an_earlier_0_3_build_repaired(self):
        import hashlib

        s = self.older_edits()
        # what a build that filed runs alone left: its own marks set, the edits never checked
        key = "r9:" + hashlib.sha1(str(s.path).encode()).hexdigest()[:16]
        for mark in ("repair_9", key):
            self.db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, 1)", (mark,))
        self.older_reader()
        tabstop_repair.run(self.db)
        self.assertEqual(self.rows("SELECT outside, hidden FROM work"), [(1, 0)])

    def test_a_project_whose_only_edits_are_gone_asks_for_a_run(self):
        from tabstop.core import proof

        s = self.session("only")
        s.typed("go")
        s.tool_edit("Edit", "/work/alpha/x.py")
        self.read()
        self.db.execute("UPDATE work SET hidden = 3")  # its transcript was gone at the update
        tabstop_testruns.allow_folders(self.db)
        found = proof.read(self.db, tabstop_projects.project_id("/work/alpha"))
        said = (found.state, proof.sentence(found))
        self.assertEqual(said, ("unrun", "no test runs recorded since the upgrade"))
        self.assertEqual(proof.EXIT[found.state], 1)  # never a clean pass
        call(s, "pytest", "t1")  # a run since the upgrade settles it
        result(s, "t1", PYTEST_OK)
        self.read()
        tabstop_testruns.allow_folders(self.db)
        found = proof.read(self.db, tabstop_projects.project_id("/work/alpha"))
        self.assertEqual(found.state, "none")

    def test_a_waiting_run_erased_meanwhile_stays_out(self):
        s = self.session("erase")
        s.typed("go")
        call(s, "pytest", "t1")
        result(s, "t1", PYTEST_OK)
        self.read()
        self.older_reader()
        source, event_ref = self.rows("SELECT source, event_ref FROM test_runs")[0]
        same = self.rows("SELECT cwd, root FROM test_runs")[0]
        moved = SimpleNamespace(ref="t1", cwd=same[0], root=same[1], event_ref=event_ref)
        tabstop_repair.place_again(
            self.db, source, SimpleNamespace(calls=[moved], unplaced=[]), None, [], {event_ref}
        )
        self.assertEqual(self.rows("SELECT hidden FROM test_runs"), [(1,)])

    def test_edits_of_a_transcript_that_is_gone_stay_out(self):
        s = self.older_edits()
        s.path.rename(s.path.with_suffix(".away"))
        self.older_reader()
        tabstop_repair.run(self.db)
        self.assertEqual(self.rows("SELECT hidden FROM work"), [(3,)])
        self.assertFalse(migrations.parked_runs(self.db))
        s.path.with_suffix(".away").rename(s.path)
        self.assertTrue(migrations.away_back(self.db))
        tabstop_repair.run(self.db)
        self.assertEqual(self.rows("SELECT outside, hidden FROM work"), [(1, 0)])

    def test_a_project_whose_only_runs_are_gone_says_so_calmly(self):
        from tabstop.core import proof

        s = self.session("calm")
        s.typed("go")
        s.tool_edit("Edit", "/work/alpha/x.py")
        call(s, "pytest", "t1")
        result(s, "t1", PYTEST_BAD, True)
        self.read()
        self.db.execute("UPDATE test_runs SET hidden = 3")  # its transcript was gone at the update
        tabstop_testruns.allow_folders(self.db)
        found = proof.read(self.db, tabstop_projects.project_id("/work/alpha"))
        # true and plain, and the edit still needs a run, so it still asks for one
        said = "no test runs recorded since the upgrade, and 1 file changed (x.py)"
        self.assertEqual(proof.sentence(found), said)
        self.assertTrue(proof.needs_you(found))

    def test_a_waiting_call_of_a_gone_subagent_file_is_retried_when_it_returns(self):
        with mock.patch.dict(
            os.environ,
            {"TABSTOP_TRANSCRIPTS": str(self.root), "TABSTOP_DB": str(self.dir / "test.db")},
        ):
            main = self.session("main")
            main.typed("go")
            sub = self.session("agent-9", folder="proj/main/subagents", cwd="/work/alpha")
            call(sub, "cd /work/beta && pytest", "s1", isSidechain=True)  # no result yet
            self.read()
            tabstop_reader.sweeps(self.db)
            away = sub.path.with_suffix(".away")
            sub.path.rename(away)
            self.older_reader()
            tabstop_repair.run(self.db)
            self.assertFalse(migrations.away_back(self.db))
            away.rename(sub.path)
            self.assertTrue(migrations.away_back(self.db))

    def test_a_run_whose_call_the_re_read_does_not_find_is_hidden(self):
        s = self.session("lost")
        s.typed("go")
        call(s, "pytest", "t1")
        result(s, "t1", PYTEST_OK)
        self.read()
        self.db.execute(
            "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, source, "
            "cwd, root) SELECT project, session, 'gone', event_ref, at, command, 'failed', source, "
            "cwd, root FROM test_runs WHERE ref = 't1'"
        )
        self.older_reader()
        tabstop_repair.run(self.db)
        self.assertEqual(
            self.rows("SELECT ref, hidden FROM test_runs ORDER BY ref"), [("gone", 1), ("t1", 0)]
        )

    def test_a_run_refiled_into_a_folder_that_is_off_shows_once_it_is_on(self):
        s = self.session("off")
        s.typed("go")
        call(s, "cd /work/beta && pytest", "t1")
        result(s, "t1", PYTEST_BAD, True)
        self.read()
        alpha = tabstop_projects.project_id("/work/alpha")
        self.db.execute(
            "UPDATE test_runs SET project = ?, cwd = '/work/alpha', root = '/work/alpha'", (alpha,)
        )
        scope.remove_scope(self.db, None)
        scope.add_scope(self.db, "/work/alpha")  # beta is off while the repair files the run
        source, event_ref = self.rows("SELECT source, event_ref FROM test_runs")[0]
        moved = SimpleNamespace(ref="t1", cwd=self.BETA, root=self.BETA, event_ref=event_ref)
        folders = tabstop_repair.Scope(scope.scope_folders(self.db))
        tabstop_repair.place_again(
            self.db, source, SimpleNamespace(calls=[moved], unplaced=[]), folders, [], set()
        )
        beta = tabstop_projects.project_id(self.BETA)
        # filed under its real folder and not hidden, so turning beta on shows it, while the
        # screens, which read only folders that are on, leave it out until then
        self.assertEqual(self.stored(), [(beta, self.BETA, self.BETA, 0)])

    def test_a_transcript_away_during_the_repair_is_refiled_when_it_returns(self):
        s = self.session("r")
        s.typed("go")
        call(s, "cd /work/beta && pytest", "t1")
        result(s, "t1", PYTEST_BAD, True)
        self.read()
        alpha = tabstop_projects.project_id("/work/alpha")
        self.db.execute(
            "UPDATE test_runs SET project = ?, cwd = '/work/alpha', root = '/work/alpha'", (alpha,)
        )
        self.db.execute("DELETE FROM meta WHERE key LIKE 'r10:%' OR key = 'repair_10'")
        away = s.path.with_suffix(".away")
        s.path.rename(away)
        tabstop_repair.run(self.db)
        self.assertNotEqual(self.rows("SELECT value FROM meta WHERE key = 'repair_10'"), [(1,)])
        away.rename(s.path)
        tabstop_repair.run(self.db)
        self.assertEqual(self.stored()[0][0], tabstop_projects.project_id(self.BETA))

    def test_a_pending_subagent_run_keeps_the_repair_open_while_its_file_is_away(self):
        with mock.patch.dict(
            os.environ,
            {"TABSTOP_TRANSCRIPTS": str(self.root), "TABSTOP_DB": str(self.dir / "test.db")},
        ):
            main = self.session("main")
            main.typed("go")
            sub = self.session("agent-9", folder="proj/main/subagents", cwd="/work/alpha")
            call(sub, "cd /work/beta && pytest", "s1", isSidechain=True)  # no result yet
            self.read()
            tabstop_reader.sweeps(self.db)
            self.assertEqual(
                self.rows("SELECT agent FROM pending_tests"),
                [("9",)],
                self.rows("SELECT ref, agent, source, cwd FROM pending_tests"),
            )
            self.assertEqual(self.rows("SELECT COUNT(*) FROM test_runs"), [(0,)])
            self.db.execute("DELETE FROM meta WHERE key LIKE 'r10:%' OR key = 'repair_10'")
            away = sub.path.with_suffix(".away")
            sub.path.rename(away)
            tabstop_repair.run(self.db)
            # the pending run's file is away, so its folder cannot be checked and the repair waits
            self.assertNotEqual(self.rows("SELECT value FROM meta WHERE key = 'repair_10'"), [(1,)])

    def test_a_subagent_file_not_scanned_keeps_the_repair_open(self):
        with mock.patch.dict(
            os.environ,
            {"TABSTOP_TRANSCRIPTS": str(self.root), "TABSTOP_DB": str(self.dir / "test.db")},
        ):
            main = self.session("main")
            main.typed("go")
            sub = self.session("agent-9", folder="proj/main/subagents", cwd="/work/alpha")
            call(sub, "cd /work/beta && pytest", "s1", isSidechain=True)
            result(sub, "s1", PYTEST_BAD, True, isSidechain=True)
            self.read()
            tabstop_reader.sweeps(self.db)
            self.assertEqual(self.rows("SELECT agent FROM test_runs"), [("9",)])
            self.db.execute("DELETE FROM test_cursors WHERE path = ?", (str(sub.path),))
            self.db.execute("DELETE FROM meta WHERE key LIKE 'r10:%' OR key = 'repair_10'")
            tabstop_repair.run(self.db)
            # the file is there but was not read again, so its runs were not checked yet
            self.assertNotEqual(self.rows("SELECT value FROM meta WHERE key = 'repair_10'"), [(1,)])

    def test_an_unclear_run_in_a_folder_that_is_off_is_judged_again(self):
        s = self.session("judge")
        s.typed("go")
        call(s, "cd /work/beta && pytest", "t1")
        result(s, "t1", PYTEST_OK)
        self.read()
        self.db.execute("UPDATE test_runs SET result = 'unclear'")  # an older parser's verdict
        source = self.db.execute("SELECT path, read_to FROM sources").fetchone()
        _, shown = tabstop_repair.paths.owning_session(Path(source["path"]))
        scans = tabstop_repair.scan_again(self.db, source, Path(source["path"]))
        scope.remove_scope(self.db, None)
        scope.add_scope(self.db, "/work/alpha")  # beta is off while the run is judged again
        folders = tabstop_repair.Scope(scope.scope_folders(self.db))
        for scan in scans:
            tabstop_repair.judge_again(self.db, shown, scan, folders)
        # judged from its own readable transcript, so turning beta on shows the real result
        self.assertEqual(self.rows("SELECT result FROM test_runs"), [("passed",)])

    def test_an_unclear_run_waits_while_its_transcript_is_away(self):
        s = self.session("judgeaway")
        s.typed("go")
        call(s, "pytest", "t1")
        result(s, "t1", PYTEST_OK)
        self.read()
        self.db.execute("UPDATE test_runs SET result = 'unclear'")  # an older parser's verdict
        self.db.execute("DELETE FROM meta WHERE key LIKE 'r8:%'")
        away = s.path.with_suffix(".away")
        s.path.rename(away)
        self.assertFalse(tabstop_repair.rejudge(self.db))  # not finished while the file is away
        away.rename(s.path)
        self.assertTrue(tabstop_repair.rejudge(self.db))
        self.assertEqual(self.rows("SELECT result FROM test_runs"), [("passed",)])

    def test_a_run_in_a_folder_that_is_gone_now_stays_under_that_folder(self):
        s = self.session("gone")
        s.typed("go")
        call(s, "pytest", "t2")
        result(s, "t2", PYTEST_OK)
        self.read()
        alpha = tabstop_projects.project_id("/work/alpha")
        # what an older reader stored for a run in a worktree that was deleted since
        self.db.execute(
            "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, source, "
            "cwd, root) SELECT project, session, 't8', event_ref, at, command, 'failed', source, "
            "cwd, root FROM test_runs WHERE ref = 't2'"
        )
        call(s, "cd /work/gone-worktree; pytest", "t8")
        result(s, "t8", PYTEST_BAD, True)
        self.read()
        self.db.execute("DELETE FROM meta WHERE key LIKE 'r10:%' OR key = 'repair_10'")
        tabstop_repair.run(self.db)
        gone = tabstop_projects.project_id("/work/gone-worktree")
        self.assertIn((gone, "/work/gone-worktree", "/work/gone-worktree", 0), self.stored())
        self.assertIn((alpha, "/work/alpha", "/work/alpha", 0), self.stored())

    def test_refiling_runs_even_when_an_earlier_repair_is_still_waiting(self):
        s = self.session("r")
        s.typed("go")
        call(s, "cd /work/beta && pytest", "t1")
        result(s, "t1", PYTEST_BAD, True)
        self.read()
        alpha = tabstop_projects.project_id("/work/alpha")
        self.db.execute(
            "UPDATE test_runs SET project = ?, cwd = '/work/alpha', root = '/work/alpha'", (alpha,)
        )
        self.db.execute(
            "DELETE FROM meta WHERE key LIKE 'r10:%' OR key IN ('repair_8', 'repair_10')"
        )
        with mock.patch.object(tabstop_repair, "rejudge", return_value=False):
            tabstop_repair.run(self.db)
        self.assertEqual(self.stored()[0][0], tabstop_projects.project_id(self.BETA))


class SecretWordsAreWholeNameParts(unittest.TestCase):
    def cleaned(self, text):
        from tabstop.core.testparse import strip_secrets

        return strip_secrets(text)

    def test_a_flag_that_only_holds_auth_in_a_word_keeps_its_neighbour(self):
        self.assertEqual(self.cleaned("pytest --no-auth tests/"), "pytest --no-auth tests/")

    def test_a_token_count_is_a_setting_not_a_secret(self):
        self.assertEqual(
            self.cleaned("npm test -- --token-count 3 foo"), "npm test -- --token-count 3 foo"
        )

    def test_a_redacted_quoted_header_leaves_no_open_quote(self):
        value = "abc" + "123def"
        cleaned = self.cleaned(f"curl -H 'X-Api-Key: {value}' https://x")
        self.assertNotIn(value, cleaned)
        self.assertEqual(cleaned.count("'") % 2, 0)
        self.assertEqual(cleaned, "curl -H https://x")

    def test_real_secret_flags_are_still_hidden(self):
        for text, hidden in (
            ("tool --token abc1 go", "abc1"),
            ("tool --password x9z go", "x9z"),
            ("tool --api-key=k77 go", "k77"),
            ("tool --api-key k77 go", "k77"),
            ('tool -H "Authorization: Bearer zz99" go', "zz99"),
            ("tool -H 'Authorization: Bearer zz99' go", "zz99"),
            ("tool --auth-token q55 go", "q55"),
            ("tool --auth q55 go", "q55"),
        ):
            with self.subTest(text=text):
                cleaned = self.cleaned(text)
                self.assertNotIn(hidden, cleaned)
                self.assertIn("go", cleaned)
                self.assertEqual(cleaned.count("'") % 2, 0)
                self.assertEqual(cleaned.count('"') % 2, 0)


class CredentialFlags(unittest.TestCase):
    HIDDEN = (
        "--auth-header --auth --authorization --auth-token --token --api-key --apikey --secret "
        "--password --passwd --client-secret --private-key --bearer --access-token --jwt"
    ).split()
    SAFE = "--no-auth --token-count --max-tokens --author --authority".split()

    def test_the_value_of_a_credential_flag_goes_in_every_form(self):
        from tabstop.core.testparse import strip_secrets

        value = "abc" + "123"
        for name in self.HIDDEN:
            for line in (f"pytest {name} {value} tests/", f"pytest {name}={value} tests/"):
                with self.subTest(line=line):
                    cleaned = strip_secrets(line)
                    self.assertNotIn(value, cleaned)
                    self.assertIn("tests/", cleaned)

    def test_a_flag_that_only_looks_like_one_keeps_its_value(self):
        from tabstop.core.testparse import strip_secrets

        for name in self.SAFE:
            for line in (f"pytest {name} 5 tests/", f"pytest {name}=5 tests/"):
                with self.subTest(line=line):
                    self.assertEqual(strip_secrets(line), line)

    def test_two_credential_flags_on_one_line_both_go(self):
        from tabstop.core.testparse import strip_secrets

        cleaned = strip_secrets("pytest --auth-header one11 --bearer two22 --token-count 7 -q")
        self.assertEqual(cleaned, "pytest --token-count 7 -q")


class CredentialFlagSpellings(unittest.TestCase):
    HIDDEN = (
        "--authHeader --apiKey --accessToken --clientSecret --AUTH_TOKEN --x.api.key "
        "--bearerToken --AuthHeader --Authorization --API_KEY --auth_header --auth.header "
        "--sessionToken --privateKey --X-Api-Key --cookieJar --jwtToken"
    ).split()
    SAFE = (
        "--no-auth --token-count --max-tokens --author --authority --noAuth --tokenCount "
        "--maxTokens --NO_AUTH --authorName"
    ).split()

    def test_the_value_of_a_credential_flag_goes_in_every_spelling(self):
        from tabstop.core.testparse import strip_secrets

        value = "abc" + "123"
        for name in self.HIDDEN:
            for line in (f"pytest {name} {value} tests/", f"pytest {name}={value} tests/"):
                with self.subTest(line=line):
                    cleaned = strip_secrets(line)
                    self.assertNotIn(value, cleaned)
                    self.assertIn("tests/", cleaned)

    def test_a_lookalike_in_any_spelling_keeps_its_value(self):
        from tabstop.core.testparse import strip_secrets

        for name in self.SAFE:
            for line in (f"pytest {name} 5 tests/", f"pytest {name}=5 tests/"):
                with self.subTest(line=line):
                    self.assertEqual(strip_secrets(line), line)

    def forms(self, name, value):
        return (f"{name} {value}", f"{name}={value}")

    def test_no_pair_of_credential_flags_leaks_a_value_or_drops_a_word(self):
        from tabstop.core.testparse import strip_secrets

        first_value, second_value = "plain" + "one1", "plain" + "two2"
        for first in self.HIDDEN:
            for second in self.HIDDEN:
                for one in self.forms(first, first_value):
                    for two in self.forms(second, second_value):
                        for middle in ("", "-q ", "--maxfail 3 "):
                            line = f"pytest {one} {middle}{two} tests/ extra.py"
                            if "=" not in one and not middle:
                                # a flag right after a bare credential flag is that flag, so the
                                # first value is the flag's own word and the second still goes
                                line = f"pytest {first} {two} tests/ extra.py"
                            with self.subTest(line=line):
                                cleaned = strip_secrets(line)
                                self.assertNotIn(first_value, cleaned)
                                self.assertNotIn(second_value, cleaned)
                                for word in ("tests/", "extra.py", *middle.split()):
                                    self.assertIn(word, cleaned)

    def test_a_credential_flag_right_before_another_still_hides_that_ones_value(self):
        from tabstop.core.testparse import strip_secrets

        self.assertEqual(
            strip_secrets("pytest --auth --password plain" + "secret tests/"), "pytest tests/"
        )

    def test_a_credential_flag_as_the_last_word_and_repeated_flags(self):
        from tabstop.core.testparse import strip_secrets

        value = "plain" + "one1"
        for name in self.HIDDEN:
            with self.subTest(name=name):
                self.assertEqual(strip_secrets(f"pytest tests/ {name}"), "pytest tests/")
                self.assertEqual(strip_secrets(f"pytest tests/ {name}={value}"), "pytest tests/")
                twice = strip_secrets(f"pytest {name} {value} -q {name} {value}x tests/")
                self.assertEqual(twice, "pytest -q tests/")


class CredentialFlagValues(unittest.TestCase):
    """After a credential flag the next word is its value, always. Only another credential flag
    ends that, and it then hides its own value."""

    def clean(self, line):
        from tabstop.core.testparse import strip_secrets

        return strip_secrets(line)

    def test_a_dash_value_after_a_credential_flag_is_hidden_quoted_or_not(self):
        secret = "-hunter" + "2"
        self.assertEqual(self.clean(f'pytest --password "{secret}" tests/'), "pytest tests/")
        self.assertEqual(self.clean(f"pytest --password {secret} tests/"), "pytest tests/")
        self.assertEqual(self.clean(f"pytest --password '--{secret}' -q"), "pytest -q")

    def test_every_adjacent_pair_of_credential_flags_hides_both_values(self):
        names = CredentialFlagSpellings.HIDDEN
        for first in names:
            for second in names:
                with self.subTest(first=first, second=second):
                    line = f"pytest {first} one-1 {second} -two2 tests/"
                    self.assertEqual(self.clean(line), "pytest tests/")
                    self.assertEqual(
                        self.clean(f"pytest {first} {second} -two2 tests/"), "pytest tests/"
                    )

    def test_a_harmless_word_after_a_credential_flag_is_hidden_too(self):
        # Documented over-hiding, because leaking a secret is worse than losing a word.
        self.assertEqual(self.clean("pytest --auth --maxfail 3 tests/"), "pytest 3 tests/")
        self.assertEqual(self.clean("pytest --auth-header -q tests/"), "pytest tests/")

    def test_a_lookalike_flag_not_after_a_credential_flag_is_untouched(self):
        for name in CredentialFlagSpellings.SAFE:
            with self.subTest(name=name):
                line = f"pytest {name} 3 --maxfail 2 -q tests/"
                self.assertEqual(self.clean(line), line)

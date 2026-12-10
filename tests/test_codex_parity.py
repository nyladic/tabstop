"""Codex parity with Claude Code: the per-run `tabstop agents` facts, commits, sub-agent threads,
records of any size, the folders listing and the AGENTS.md rule. Each test names the Claude Code
behaviour it matches, and docs/codex-spec.md "Parity" gives the file and line. Inputs are written
by hand in the shape of the Codex protocol events, as in test_codex_hooks."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
sys.path.insert(0, str(HERE))

import codexfake as cf
from tabstop.cli.commands import codex as codex_command
from tabstop.cli.commands import folders as folders_command
from tabstop.core import agents as core_agents
from tabstop.core import testruns
from test_codex import CodexCase
from test_codex_hooks import FAILED, PASSED, PYTEST, ended, patched

NOW = datetime(2026, 11, 2, tzinfo=timezone.utc)
SINCE = datetime(2020, 1, 1, tzinfo=timezone.utc)
COMMIT = ["bash", "-lc", "git commit -m 'add login'"]
MADE = "[main abc1234] add login\n 1 file changed, 1 insertion(+)\n"


class Parity(CodexCase):
    def setUp(self):
        super().setUp()
        self.register()
        patch = mock.patch.object(testruns, "is_throwaway", return_value=False)
        patch.start()
        self.addCleanup(patch.stop)

    def session(self, number, *records, context=True):
        head = [cf.context(self.cwd)] if context else []
        return cf.session(self.home, number, self.cwd, [*head, *records])

    def runs(self):
        testruns.allow_folders(self.db)
        found = core_agents.collect(self.db, {}, None, SINCE, NOW)
        return {r["run_id"]: r for r in found.runs}

    def main(self, number=1):
        return self.runs()[f"codex:{cf.uid(number)}"]

    def edit(self, name, kind="update"):
        return {str(self.work / name): {"type": kind, "unified_diff": ""}}


class AgentsView(Parity):
    """Claude: store/runs.py keep_edits and core/agents.py edit_part, test_part."""

    def test_a_codex_run_shows_its_edits_as_known(self):
        outside = {str(self.other / "b.py"): {"type": "add", "content": "x"}}
        self.session(1, patched("p1", {**self.edit("a.py"), **self.edit("c.py")}))
        self.session(2, patched("p2", outside))
        self.read()
        found = self.main(1)["edits"]
        self.assertEqual(
            (found["known"], found["count"], found["files"], found["outside"]),
            (True, 2, ["a.py", "c.py"], 0),
        )
        far = self.main(2)["edits"]
        self.assertEqual(
            (far["known"], far["count"], far["files"], far["outside"]), (True, 1, [], 1)
        )

    def test_a_failed_patch_counts_as_failed_not_as_an_edit(self):
        self.session(
            1,
            patched("p1", self.edit("a.py"), success=False, status="failed"),
            patched("p2", self.edit("b.py"), status="declined"),
        )
        self.read()
        found = self.main()["edits"]
        self.assertEqual((found["known"], found["count"], found["failed"]), (True, 0, 2))

    def test_no_patch_is_a_known_zero_not_unknown(self):
        self.session(1, cf.user_plain("hello"))
        self.read()
        run = self.main()
        self.assertEqual((run["edits"]["known"], run["edits"]["count"]), (True, 0))
        self.assertTrue(run["changes"]["known"])
        self.assertEqual(run["recorded_commits"], [])
        self.assertEqual(run["tests"]["state"], "none")

    def test_tests_follow_the_edits_as_for_claude(self):
        path = self.session(1, patched("p1", self.edit("a.py"), at="2026-11-01T10:01:00.000Z"))
        self.read()
        self.assertEqual(self.main()["tests"]["state"], "unrun")
        cf.append(path, ended("c1", PYTEST, 0, PASSED, self.cwd, at="2026-11-01T10:02:00.000Z"))
        self.read()
        self.assertEqual(self.main()["tests"]["state"], "ok")
        cf.append(path, patched("p2", self.edit("a.py"), at="2026-11-01T10:03:00.000Z"))
        self.read()
        self.assertEqual(self.main()["tests"]["state"], "stale")
        cf.append(path, ended("c2", PYTEST, 1, FAILED, self.cwd, at="2026-11-01T10:04:00.000Z"))
        self.read()
        self.assertEqual(self.main()["tests"]["state"], "failed")

    def test_the_text_view_has_no_not_read_for_codex(self):
        from tabstop.render import agents as render

        self.session(1, patched("p1", self.edit("a.py")))
        self.read()
        run = self.main()
        self.assertTrue(run["edits"]["known"])
        facts = render.run_facts(run, NOW.date())
        self.assertNotIn("not read for Codex", " ".join(str(f) for f in facts))
        self.assertNotIn("Not read for Codex.", [p.text for p in render.edit_points(run, False)[0]])

    def test_the_json_keeps_every_key(self):
        self.session(1, patched("p1", self.edit("a.py")))
        self.read()
        keys = {"count", "pending", "failed", "files", "outside", "known"}
        self.assertEqual(set(self.main()["edits"]), keys)
        self.assertEqual(
            set(self.main()["tests"]), {"known", "state", "passed_at", "run_at", "docs_edits"}
        )
        self.assertEqual(
            set(self.main()["changes"]),
            {"known", "reason", "uncommitted", "later_commits", "files_touched"},
        )

    def test_reading_again_or_a_rewrite_keeps_each_edit_once(self):
        path = self.session(1, patched("p1", self.edit("a.py")))
        self.read()
        cf.append(path, patched("p2", self.edit("b.py")))
        self.read()
        self.read()
        self.assertEqual(self.main()["edits"]["count"], 2)
        data = path.read_bytes()
        path.write_bytes(data.replace(b"2026-11-01T10:00:00.000Z", b"2026-11-01T10:00:01.000Z"))
        self.read()
        self.assertEqual(self.main()["edits"]["count"], 2)

    def test_a_project_left_out_or_a_home_off_stores_no_edit(self):
        self.narrow(self.other)
        self.session(1, patched("p1", self.edit("a.py")))
        self.read()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM agent_edits").fetchone()[0], 0)

    def test_a_patch_in_a_doubtful_folder_stores_no_edit(self):
        self.session(1, cf.context("relative/folder"), patched("p1", self.edit("a.py")))
        self.read()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM agent_edits").fetchone()[0], 0)

    def test_no_patch_text_is_stored_in_the_agent_tables(self):
        change = {str(self.work / "a.py"): {"type": "add", "content": "TOPSECRETMARKER"}}
        self.session(1, patched("p1", change))
        self.read()
        rows = [tuple(r) for r in self.db.execute("SELECT * FROM agent_edits")]
        self.assertTrue(rows)
        self.assertNotIn("TOPSECRETMARKER", repr(rows))


class Commits(Parity):
    """Claude: ingest/runscan.py is_commit and COMMITTED, store/runs.py keep_commits."""

    def shas(self, number=1):
        return [
            r[0]
            for r in self.db.execute(
                "SELECT sha FROM agent_commits WHERE run_id = ?", (f"codex:{cf.uid(number)}",)
            )
        ]

    def test_a_commit_the_agent_ran_is_recorded_with_its_sha(self):
        self.session(1, ended("c1", COMMIT, 0, MADE, self.cwd))
        self.read()
        self.assertEqual(self.shas(), ["abc1234"])
        self.assertEqual([c["sha"] for c in self.main()["recorded_commits"]], ["abc1234"])

    def test_the_commit_forms_claude_recognises_are_recognised(self):
        for number, command in enumerate(
            (
                ["bash", "-lc", "cd sub && git commit -am x"],
                ["bash", "-lc", "git -C sub commit -m x"],
                ["bash", "-lc", "git -c user.name=a commit -m x"],
                ["git", "commit", "-m", "x"],
            ),
            start=1,
        ):
            self.session(
                number, ended("c1", command, 0, MADE.replace("abc1234", f"abc123{number}"))
            )
        self.read()
        for number in range(1, 5):
            self.assertEqual(self.shas(number), [f"abc123{number}"], number)

    def test_what_is_not_a_commit_records_nothing(self):
        self.session(
            1,
            ended("c1", ["bash", "-lc", "git status"], 0, MADE, self.cwd),
            ended("c2", ["bash", "-lc", "echo git commit"], 0, MADE, self.cwd),
            ended("c3", COMMIT, 1, "nothing to commit\n", self.cwd),
            ended("c7", COMMIT, 1, MADE + "post-commit hook failed\n", self.cwd),
            ended("c4", COMMIT, 0, MADE, self.cwd, source="user_shell"),
            ended("c5", COMMIT, 0, MADE, self.cwd, status="declined"),
            ended("c6", COMMIT, 0, "no sha printed\n", self.cwd),
        )
        self.read()
        self.assertEqual(self.shas(), [])

    def test_the_same_commit_twice_or_read_again_counts_once(self):
        path = self.session(1, ended("c1", COMMIT, 0, MADE, self.cwd))
        self.read()
        cf.append(path, ended("c2", COMMIT, 0, MADE, self.cwd))
        self.read()
        self.read()
        self.assertEqual(self.shas(), ["abc1234"])

    def test_a_commit_in_a_doubtful_folder_or_a_left_out_project_records_nothing(self):
        self.session(1, cf.context("relative/folder"), ended("c1", COMMIT, 0, MADE))
        self.narrow(self.other)
        self.read()
        self.assertEqual(self.shas(), [])

    def test_the_commit_command_is_not_stored_as_a_test_run(self):
        self.session(1, ended("c1", COMMIT, 0, MADE, self.cwd))
        self.read()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM test_runs").fetchone()[0], 0)


class ShellEdits(Parity):
    """Claude: ingest/runscan.py FILE_TOOLS is Edit, Write and NotebookEdit only, so a Bash call
    that changes a file is no edit. docs/reference.md says so for both tools."""

    def test_a_command_that_writes_a_file_is_no_edit(self):
        self.session(
            1,
            ended("c1", ["bash", "-lc", "sed -i s/a/b/ src/a.py"], 0, "", self.cwd),
            ended("c2", ["bash", "-lc", "echo x > src/b.py"], 0, "", self.cwd),
        )
        self.read()
        self.assertEqual(self.main()["edits"]["count"], 0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM work").fetchone()[0], 0)


class Subagents(Parity):
    """Claude: store/sources.py keep_subagent_batch stores a sub-agent file's test runs under its
    agent id and store/runs.py keep_child its edits and commits, never its conversation."""

    def setUp(self):
        super().setUp()
        cf.standard(self.home, 1, self.cwd)
        self.records = [
            cf.context(self.cwd),
            cf.user_plain("SUBAGENT BRIEF TEXT"),
            patched("p1", self.edit("a.py"), at="2026-11-01T10:01:00.000Z"),
            ended("c1", PYTEST, 0, PASSED, self.cwd, at="2026-11-01T10:02:00.000Z"),
            ended("c2", COMMIT, 0, MADE.replace("abc1234", "abc12345"), self.cwd),
            cf.task_started(),
            cf.task_complete(9_000),
        ]
        self.rollout = cf.subagent(self.home, 2, 1, self.cwd, "/root/worker", self.records)

    def sub(self):
        return self.runs()[f"codex:{cf.uid(2)}"]

    def test_a_subagent_thread_has_its_own_edits_commits_and_tests(self):
        self.read()
        run = self.sub()
        self.assertEqual(
            (run["kind"], run["edits"]["known"], run["edits"]["files"]),
            ("subagent", True, ["a.py"]),
        )
        self.assertEqual(run["tests"]["state"], "ok")
        self.assertEqual([c["sha"] for c in run["recorded_commits"]], ["abc12345"])
        self.assertEqual(self.main()["edits"]["count"], 0)
        self.assertEqual(self.main()["tests"]["state"], "none")

    def test_the_subagents_test_run_carries_its_agent_id(self):
        self.read()
        agents = [r[0] for r in self.db.execute("SELECT agent FROM test_runs")]
        self.assertEqual(agents, [cf.uid(2)])

    def test_the_subagent_conversation_and_work_rows_are_still_not_stored(self):
        self.read()
        self.assertNotIn("SUBAGENT BRIEF TEXT", self.everything_stored())
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM work").fetchone()[0], 0)

    def test_a_subagent_whose_parent_is_outside_the_scope_stores_nothing(self):
        self.narrow(self.other)
        self.read()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM agent_edits").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM test_runs").fetchone()[0], 0)

    def test_reading_the_subagent_again_stores_each_once(self):
        self.read()
        cf.append(self.rollout, cf.task_started())
        self.read()
        self.assertEqual(self.sub()["edits"]["count"], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM test_runs").fetchone()[0], 1)

    def test_the_text_view_of_a_subagent_has_no_unknowns(self):
        from tabstop.render import agents as render

        self.read()
        self.assertNotIn(
            "Not read for Codex.", [p.text for p in render.edit_points(self.sub(), False)[0]]
        )


class BigRecords(Parity):
    """Claude: ingest/transcript.py next_line reads a line of any size whole. Codex held at most
    4 MB and skipped a longer record, with the folder shut until the next turn_context."""

    BIG = "x" * (5 << 20)

    def test_a_test_run_with_over_4mb_of_output_is_read(self):
        self.session(1, ended("c1", PYTEST, 0, self.BIG + PASSED, self.cwd))
        self.read()
        got = [r[0] for r in self.db.execute("SELECT result FROM test_runs")]
        self.assertEqual(got, ["passed"])

    def test_a_patch_over_4mb_is_read_and_the_next_message_is_kept(self):
        change = {str(self.work / "a.py"): {"type": "add", "content": self.BIG}}
        self.session(1, patched("p1", change), cf.user_plain("after the big one"))
        self.read()
        self.assertEqual(self.main()["edits"]["files"], ["a.py"])
        self.assertIn("after the big one", self.texts())
        self.assertNotIn("xxxxxxxx", self.everything_stored())

    def test_a_big_record_that_is_still_being_written_waits_for_its_end(self):
        record = ended("c1", PYTEST, 0, self.BIG + PASSED, self.cwd)
        path = self.session(1)
        cf.append(path, record[:-1])
        self.read()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM test_runs").fetchone()[0], 0)
        cf.append(path, b"\n")
        self.read()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM test_runs").fetchone()[0], 1)

    def test_the_skip_counter_stays_zero(self):
        self.session(1, ended("c1", PYTEST, 0, self.BIG + PASSED, self.cwd))
        self.read()
        row = self.db.execute("SELECT skipped_oversized, draining FROM codex_sources").fetchone()
        self.assertEqual(tuple(row), (0, 0))

    def stored_counts(self):
        row = self.db.execute("SELECT skipped_oversized, draining FROM codex_sources").fetchone()
        return tuple(row)

    def test_a_record_over_the_cap_is_skipped_counted_and_the_next_one_kept(self):
        from tabstop.ingest import codex

        change = {str(self.work / "a.py"): {"type": "add", "content": "y" * (2 << 20)}}
        self.session(
            1, patched("p1", change), cf.context(self.cwd), cf.user_plain("after the huge one")
        )
        with mock.patch.object(codex, "CAP", 1 << 20):
            self.read()
        self.assertIn("after the huge one", self.texts())
        self.assertEqual(self.stored_counts(), (1, 0))
        self.assertNotIn("yyyyyyyy", self.everything_stored())

    def test_a_huge_record_still_being_written_is_drained_where_it_stopped_not_restarted(self):
        from tabstop.ingest import codex

        path = self.session(1, cf.user_plain("kept"))
        change = {str(self.work / "a.py"): {"type": "add", "content": "y" * (2 << 20)}}
        record = patched("p1", change)
        with mock.patch.object(codex, "CAP", 1 << 20):
            self.read()
            cf.append(path, record[:-1])
            self.read()
            self.assertEqual(self.stored_counts()[1], 1)  # inside the record, remembered
            cf.append(path, b"y" * 100)
            self.read()
            self.assertEqual(self.stored_counts()[1], 1)
            cf.append(path, b"\n" + cf.context(self.cwd) + cf.user_plain("after"))
            self.read()
        self.assertEqual(self.stored_counts(), (1, 0))
        self.assertEqual(sorted(set(self.texts()) & {"kept", "after"}), ["after", "kept"])

    def test_a_nul_in_a_folder_a_command_or_a_patch_name_never_stops_the_read(self):
        nul = "\0"
        change = {str(self.work / ("a" + nul + ".py")): {"type": "add", "content": "x"}}
        self.session(
            1,
            ended("c1", ["bash", "-lc", "cd /x" + nul + "y && pytest"], 0, PASSED, self.cwd),
            ended("c2", PYTEST, 0, PASSED, "file:///x%00y"),
            patched("p1", change),
            cf.user_plain("still read"),
        )
        self.read()
        self.assertIn("still read", self.texts())
        row = self.db.execute("SELECT error FROM sources").fetchone()
        self.assertEqual(row[0], "")
        self.assertGreaterEqual(self.stored_counts()[0], 2)
        self.assertEqual(self.stored_counts()[1], 0)


class Folders(Parity):
    """Claude: cli/commands/folders.py lists the settings file install changed. Codex install
    changes `$CODEX_HOME/hooks.json`, so it is listed too."""

    def test_install_codex_is_listed_with_its_hooks_file_and_uninstall_removes_it(self):
        codex_command.install_codex()
        found = folders_command.codex_homes(self.db)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["home"], str(self.home))
        self.assertEqual(found[0]["hooks"], str(self.home / "hooks.json"))
        codex_command.uninstall_codex()
        self.assertEqual(folders_command.codex_homes(self.db), [])

    def test_a_home_with_no_hooks_file_lists_none_for_it(self):
        found = folders_command.codex_homes(self.db)
        self.assertEqual((found[0]["home"], found[0]["hooks"]), (str(self.home), None))

    def test_the_json_gains_a_codex_key_and_keeps_the_others(self):
        out = []
        with mock.patch.object(folders_command, "show_json", out.append):
            folders_command.folders(True)
        self.assertEqual(set(out[0]), {"version", "everything", "folders", "codex"})
        self.assertEqual(out[0]["version"], 1)


class AgentsFile(Parity):
    """Claude: nothing in Tabstop writes CLAUDE.md, so there is nothing to match. Install and
    uninstall for Codex must leave AGENTS.md alone too."""

    def test_install_and_uninstall_never_write_an_agents_file(self):
        mine = self.home / "AGENTS.md"
        mine.write_text("keep me\n")
        before = sorted(p.name for p in self.home.iterdir())
        codex_command.install_codex()
        codex_command.uninstall_codex()
        self.assertEqual(mine.read_text(), "keep me\n")
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), before)
        self.assertFalse((self.work / "AGENTS.md").exists())
        self.assertFalse(json.dumps(sorted(p.name for p in self.work.iterdir())).count("AGENTS"))


if __name__ == "__main__":
    unittest.main()

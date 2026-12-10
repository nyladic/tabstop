"""Test runs, edits and commits from a rollout in the shape codex-cli 0.159.1 really writes.

tests/fixtures/codex-0.159.1-rollout.jsonl is a live session on a toy repository, redacted: the
folder is /work/toy, the account and instruction text are gone, and only the records Tabstop reads
are kept (turns, messages, finished commands and file changes). That Codex writes `item_completed`
records whose item is a `CommandExecution` (the folder as a file: URI, `exit_code`, status
completed or failed) or a `FileChange` (changes by absolute path, a status), not the
`exec_command_end` and `patch_apply_end` of its protocol file. Both shapes are read. Spec:
docs/codex-spec.md, "Live check".
"""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
sys.path.insert(0, str(HERE))

import codexfake as cf
from tabstop.core import testruns
from test_codex import CodexCase

FIXTURE = HERE / "fixtures" / "codex-0.159.1-rollout.jsonl"


def records(cwd: str, skip=("session_meta", "turn_context")) -> list[dict]:
    # the tests run on a frozen clock in November, and a run from the future is not kept
    text = FIXTURE.read_text().replace("/work/toy", cwd).replace("2026-12-08T02:", "2026-11-01T11:")
    return [d for d in map(json.loads, text.splitlines()) if d["type"] not in skip]


def lines(found: list[dict]) -> list[bytes]:
    return [(json.dumps(d) + "\n").encode() for d in found]


class RealFormat(CodexCase):
    def setUp(self):
        super().setUp()
        # a test folder is under /tmp, which Tabstop treats as throwaway for test runs
        patch = mock.patch.object(testruns, "is_throwaway", return_value=False)
        patch.start()
        self.addCleanup(patch.stop)

    def runs(self):
        return [tuple(r) for r in self.db.execute("SELECT result FROM test_runs ORDER BY at, id")]

    def changed(self):
        return sorted(
            tuple(r) for r in self.db.execute("SELECT path, outside FROM work ORDER BY path")
        )

    def load(self, found):
        self.register()
        cf.session(self.home, 1, self.cwd, [cf.context(self.cwd), *lines(found)])
        self.read()

    def test_a_live_session_gives_its_test_runs(self):
        self.load(records(self.cwd))
        self.assertEqual([r[0] for r in self.runs()], ["passed", "output says failed", "passed"])

    def test_a_live_session_gives_its_edits_by_path(self):
        self.load(records(self.cwd))
        self.assertEqual(
            self.changed(),
            [("calc.py", 0)] * 2 + [("test_calc.py", 0)] * 3,
        )

    def test_a_file_uri_is_a_folder_and_nothing_else_is(self):
        from tabstop.ingest.codextools import folder_of

        self.assertEqual(folder_of("file:///work/my%20toy"), "/work/my toy")
        self.assertEqual(folder_of("file://localhost/work/toy"), "/work/toy")
        for bad in ("file://other-host/work/toy", "file:relative", "work/toy", "", None, 5):
            self.assertEqual(folder_of(bad), "", bad)
        self.assertEqual(folder_of("/work/toy"), "/work/toy")

    def test_a_command_that_is_no_test_stores_nothing(self):
        only = [d for d in records(self.cwd) if "unittest" not in json.dumps(d)]
        self.load(only)
        self.assertEqual(self.runs(), [])

    def test_a_failed_file_change_is_a_failed_edit_and_no_work(self):
        found = records(self.cwd)
        for d in found:
            item = d["payload"].get("item") or {}
            if item.get("type") == "FileChange":
                item["status"] = "failed"
        self.load(found)
        self.assertEqual(self.changed(), [])

    def test_a_command_without_an_exit_code_stores_nothing(self):
        found = records(self.cwd)
        for d in found:
            item = d["payload"].get("item") or {}
            if item.get("type") == "CommandExecution":
                del item["exit_code"]
        self.load(found)
        self.assertEqual(self.runs(), [])

    def test_a_command_the_person_ran_is_not_the_agents(self):
        found = records(self.cwd)
        for d in found:
            item = d["payload"].get("item") or {}
            if item.get("type") == "CommandExecution":
                item["source"] = "user_shell"
        self.load(found)
        self.assertEqual(self.runs(), [])

    def test_a_commit_in_the_live_shape_records_its_sha(self):
        found = records(self.cwd)
        template = next(
            d for d in found if (d["payload"].get("item") or {}).get("type") == "CommandExecution"
        )
        commit = copy.deepcopy(template)
        item = commit["payload"]["item"]
        item["id"] = "exec-commit-1"
        item["command"] = ["/usr/bin/zsh", "-lc", "git add -A && git commit -m 'feat: add sub'"]
        item["aggregated_output"] = item["stdout"] = (
            "[master abc1234] feat: add sub\n 2 files changed\n"
        )
        item["exit_code"] = 0
        self.load([*found, commit])
        shas = [r[0] for r in self.db.execute("SELECT sha FROM agent_commits")]
        self.assertEqual(shas, ["abc1234"])

    def test_reading_the_file_again_stores_each_run_once(self):
        self.load(records(self.cwd))
        self.read()
        self.assertEqual(len(self.runs()), 3)
        self.assertEqual(len(self.changed()), 5)


if __name__ == "__main__":
    unittest.main()

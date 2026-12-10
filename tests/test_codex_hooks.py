"""Codex support: the hooks, the plugin, the install, and the tests and file changes read from a
rollout. Every input here is written by hand in the shape Codex documents (learn.chatgpt.com/docs/
hooks, and the exec_command_end and patch_apply_end events of its protocol), never copied from a
real session. Spec: docs/codex-spec.md."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(HERE))

import codexfake as cf
from tabstop.cli import plugins
from tabstop.cli.commands import codex as codex_command
from tabstop.core import testruns
from tabstop.hooks import catchup, codex_input
from tabstop.ingest import codex as codex_ingest
from test_codex import CodexCase


def ended(call, argv, code, output="", cwd=None, at="2026-11-01T10:00:00.000Z", **more):
    payload = {
        "type": "exec_command_end",
        "call_id": call,
        "turn_id": "t1",
        "command": argv,
        "cwd": cwd,
        "aggregated_output": output,
        "exit_code": code,
        "status": "completed" if code == 0 else "failed",
        "source": "agent",
        **more,
    }
    return cf.line("event_msg", {k: v for k, v in payload.items() if v is not None}, at)


def patched(call, changes, success=True, status="completed", at="2026-11-01T10:00:00.000Z"):
    return cf.line(
        "event_msg",
        {
            "type": "patch_apply_end",
            "call_id": call,
            "turn_id": "t1",
            "stdout": "",
            "stderr": "",
            "success": success,
            "changes": changes,
            "status": status,
        },
        at,
    )


PYTEST = ["bash", "-lc", "python -m pytest -q"]
PASSED = "..\n2 passed in 0.1s\n"
FAILED = "F.\nFAILED tests/test_a.py::test_one\n1 failed, 1 passed in 0.1s\n"


class Rollout(CodexCase):
    """Case table: what a rollout's command and patch records store."""

    def setUp(self):
        super().setUp()
        self.register()
        # a test folder is under /tmp, which Tabstop treats as throwaway for test runs
        patch = mock.patch.object(testruns, "is_throwaway", return_value=False)
        patch.start()
        self.addCleanup(patch.stop)

    def runs(self):
        return [
            tuple(r) for r in self.db.execute("SELECT result, command FROM test_runs ORDER BY id")
        ]

    def changed(self):
        return [tuple(r) for r in self.db.execute("SELECT path, outside FROM work ORDER BY ref")]

    def session(self, number, *records, context=True):
        head = [cf.context(self.cwd)] if context else []
        return cf.session(self.home, number, self.cwd, [*head, *records])

    def test_a_passing_test_command_is_a_passed_run(self):
        self.session(1, ended("c1", PYTEST, 0, PASSED, self.cwd))
        self.read()
        self.assertEqual([r[0] for r in self.runs()], ["passed"])
        self.assertIn("pytest", self.runs()[0][1])

    def test_a_failing_test_command_is_a_failed_run_with_the_name_of_the_failure(self):
        self.session(1, ended("c1", PYTEST, 1, FAILED, self.cwd))
        self.read()
        self.assertEqual([r[0] for r in self.runs()], ["output says failed"])
        names = self.db.execute("SELECT failed_tests FROM test_runs").fetchone()[0]
        self.assertIn("test_one", names)

    def test_a_command_that_is_not_a_test_stores_nothing(self):
        self.session(1, ended("c1", ["bash", "-lc", "ls -la"], 0, "x", self.cwd))
        self.read()
        self.assertEqual(self.runs(), [])

    def test_a_command_with_no_usable_exit_code_stores_nothing(self):
        for code in (None, "0", True, 1.5):
            with self.subTest(code=code):
                record = ended("c1", PYTEST, 0, PASSED, self.cwd)
                body = json.loads(record)
                body["payload"]["exit_code"] = code
                if code is None:
                    del body["payload"]["exit_code"]
                path = self.session(1, (json.dumps(body) + "\n").encode())
                self.read()
                self.assertEqual(self.runs(), [])
                path.unlink()
                self.db.execute("DELETE FROM sources")

    def test_a_command_the_person_ran_or_that_was_declined_stores_nothing(self):
        self.session(
            1,
            ended("c1", PYTEST, 0, PASSED, self.cwd, source="user_shell"),
            ended("c2", PYTEST, 0, PASSED, self.cwd, source="unified_exec_interaction"),
            ended("c3", PYTEST, 1, "", self.cwd, status="declined"),
        )
        self.read()
        self.assertEqual(self.runs(), [])

    def test_an_exec_that_unified_exec_started_counts(self):
        self.session(1, ended("c1", PYTEST, 0, PASSED, self.cwd, source="unified_exec_startup"))
        self.read()
        self.assertEqual([r[0] for r in self.runs()], ["passed"])

    def test_the_argument_list_without_a_shell_is_joined(self):
        self.session(1, ended("c1", ["python", "-m", "pytest", "-q"], 0, PASSED, self.cwd))
        self.read()
        self.assertEqual(len(self.runs()), 1)

    def test_records_of_the_wrong_shape_store_nothing_and_do_not_stop_the_read(self):
        bad = [
            {"type": "exec_command_end", "call_id": 5, "command": PYTEST, "exit_code": 0},
            {"type": "exec_command_end", "call_id": "x", "command": "pytest", "exit_code": 0},
            {"type": "exec_command_end", "call_id": "y", "command": [1], "exit_code": 0},
            {"type": "patch_apply_end", "call_id": "z", "changes": [], "success": True},
            {"type": "patch_apply_end", "call_id": "w", "changes": {"/a": 3}, "success": True},
        ]
        self.session(1, *[cf.line("event_msg", one) for one in bad], cf.user_plain("later"))
        self.read()
        self.assertEqual((self.runs(), self.changed()), ([], []))
        self.assertIn("later", self.texts())

    def test_a_doubtful_folder_stores_nothing(self):
        self.session(1, cf.context("relative/folder"), ended("c1", PYTEST, 0, PASSED, self.cwd))
        self.read()
        self.assertEqual(self.runs(), [])

    def test_a_patch_stores_each_file_it_changed_inside_the_project(self):
        inside = str(self.work / "src" / "a.py")
        outside = str(self.other / "b.py")
        self.session(
            1,
            patched(
                "p1",
                {
                    inside: {"type": "update", "unified_diff": "", "move_path": None},
                    outside: {"type": "add", "content": "SECRET"},
                },
            ),
        )
        self.read()
        self.assertEqual(self.changed(), [("src/a.py", 0), ("", 1)])
        self.assertNotIn("SECRET", self.everything_stored())

    def test_a_patch_that_failed_or_was_declined_changed_nothing(self):
        path = str(self.work / "a.py")
        change = {path: {"type": "add", "content": "x"}}
        self.session(
            1,
            patched("p1", change, success=False, status="failed"),
            patched("p2", change, success=True, status="declined"),
            patched("p3", {path: {"type": "rename"}}),
            patched("p4", change, success=False),  # each field alone is enough
            patched("p5", change, status="failed"),
        )
        self.read()
        self.assertEqual(self.changed(), [])

    def test_reading_again_stores_each_run_and_change_once(self):
        path = self.session(
            1,
            ended("c1", PYTEST, 0, PASSED, self.cwd),
            patched("p1", {str(self.work / "a.py"): {"type": "add", "content": ""}}),
        )
        self.read()
        cf.append(path, ended("c2", PYTEST, 1, FAILED, self.cwd))
        self.read()
        self.read()
        self.assertEqual([r[0] for r in self.runs()], ["passed", "output says failed"])
        self.assertEqual(self.changed(), [("a.py", 0)])

    def test_a_project_left_out_stores_nothing(self):
        self.narrow(self.other)
        self.session(
            1,
            ended("c1", PYTEST, 0, PASSED, self.cwd),
            patched("p1", {str(self.work / "a.py"): {"type": "add", "content": ""}}),
        )
        self.read()
        self.assertEqual((self.runs(), self.changed()), ([], []))

    def test_a_home_nobody_turned_on_stores_nothing(self):
        self.db.execute("UPDATE codex_homes SET consented = 0")
        self.session(1, ended("c1", PYTEST, 0, PASSED, self.cwd))
        self.read()
        self.assertEqual(self.runs(), [])

    def test_the_output_is_not_stored_beyond_the_failing_names(self):
        self.session(1, ended("c1", PYTEST, 0, "TOPSECRETMARKER line\n" + PASSED, self.cwd))
        self.read()
        self.assertNotIn("TOPSECRETMARKER", self.everything_stored())

    def proof_state(self):
        from tabstop.core import proof
        from tabstop.core.projects import project_id

        testruns.allow_folders(self.db)
        return proof.read(self.db, project_id(str(self.work))).state

    def test_check_sees_a_codex_edit_and_the_run_after_it(self):
        change = {str(self.work / "a.py"): {"type": "update", "unified_diff": ""}}
        path = self.session(1, patched("p1", change, at="2026-11-01T10:01:00.000Z"))
        self.read()
        self.assertEqual(self.proof_state(), "unrun")  # an edit and no run
        cf.append(path, ended("c1", PYTEST, 0, PASSED, self.cwd, at="2026-11-01T10:02:00.000Z"))
        self.read()
        self.assertEqual(self.proof_state(), "ok")
        cf.append(path, patched("p2", change, at="2026-11-01T10:03:00.000Z"))
        self.read()
        self.assertEqual(self.proof_state(), "stale")  # edited again after the run

    def test_a_rewritten_rollout_does_not_double_a_run(self):
        path = self.session(1, ended("c1", PYTEST, 0, PASSED, self.cwd))
        self.read()
        data = path.read_bytes()
        path.write_bytes(data.replace(b"2026-11-01T10:00:00.000Z", b"2026-11-01T10:00:01.000Z"))
        self.read()
        self.assertEqual(len(self.runs()), 1)


class HookInput(CodexCase):
    """The hooks, given Codex's input."""

    def setUp(self):
        super().setUp()
        self.register()
        self.number = 7
        self.path = cf.session(
            self.home, self.number, self.cwd, [cf.context(self.cwd), cf.user_plain("add login")]
        )
        self.env = {
            **os.environ,
            "TABSTOP_DB": str(self.tmp / "t.db"),
            "TABSTOP_CODEX_HOME": str(self.home),
            "CLAUDE_CONFIG_DIR": str(self.tmp / "claude"),
            "TABSTOP_TRANSCRIPTS": str(self.tmp / "transcripts"),
            "TABSTOP_READER": "off",
        }

    def stdin(self, event, **more):
        return json.dumps(
            {
                "session_id": cf.uid(self.number),
                "transcript_path": str(self.path),
                "cwd": self.cwd,
                "hook_event_name": event,
                "model": "gpt-test",
                "permission_mode": "default",
                **more,
            }
        )

    def hook(self, command, stdin):
        return subprocess.run(
            [sys.executable, str(ROOT / "tabstop.py"), command],
            input=stdin,
            text=True,
            capture_output=True,
            env=self.env,
            cwd=self.tmp,
            timeout=60,
        )

    def test_the_session_is_named_as_the_store_names_it(self):
        data = codex_input.adapt(self.db, json.loads(self.stdin("SessionStart", source="startup")))
        self.assertEqual(data["session_id"], self.session_name(self.number))
        self.assertTrue(data["codex"])

    def test_a_claude_transcript_or_an_unturned_on_home_is_left_alone(self):
        claude = {"session_id": "abc", "transcript_path": "/x/projects/abc.jsonl"}
        self.assertEqual(codex_input.adapt(self.db, dict(claude)), claude)
        self.db.execute("UPDATE codex_homes SET consented = 0")
        data = codex_input.adapt(self.db, json.loads(self.stdin("SessionStart")))
        self.assertEqual((data["session_id"], data["codex"]), (cf.uid(self.number), False))

    def test_the_hooks_exit_0_and_the_start_hook_answers_in_codexs_form(self):
        self.read()
        start = self.hook("hook", self.stdin("SessionStart", source="startup"))
        self.assertEqual(start.returncode, 0, start.stderr)
        answer = json.loads(start.stdout)["hookSpecificOutput"]
        self.assertEqual(answer["hookEventName"], "SessionStart")
        self.assertIn("tabstop", answer["additionalContext"])
        self.assertEqual(set(json.loads(start.stdout)), {"hookSpecificOutput"})
        prompt = self.hook("prompt", self.stdin("UserPromptSubmit", turn_id="t1", prompt="next"))
        stop = self.hook("stop", self.stdin("Stop", turn_id="t1", stop_hook_active=False))
        self.assertEqual((prompt.returncode, stop.returncode), (0, 0))
        self.assertEqual(stop.stdout, "")  # Codex ignores Stop's plain output, so none is printed
        for result in (prompt, stop):
            if result.stdout:
                self.assertEqual(set(json.loads(result.stdout)), {"hookSpecificOutput"})

    def test_the_stop_hook_reads_the_new_turn_into_the_store(self):
        cf.append(
            self.path, cf.agent_plain("Done.\n\ntabstop decided: use sessions", "final_answer")
        )
        self.hook("stop", self.stdin("Stop", turn_id="t1", stop_hook_active=False))
        self.reopen()
        self.assertTrue(any("use sessions" in text for text in self.texts()))

    def test_stop_stores_a_test_run_and_a_change_for_the_check(self):
        cf.append(
            self.path,
            ended("c1", PYTEST, 0, PASSED, self.cwd),
            patched("p1", {str(self.work / "a.py"): {"type": "add", "content": ""}}),
        )
        with mock.patch.object(testruns, "is_throwaway", return_value=False):  # under /tmp
            catchup.stop(self.stdin("Stop", turn_id="t1", stop_hook_active=False))
        self.reopen()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM test_runs").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM work").fetchone()[0], 1)

    def test_a_home_nobody_turned_on_is_never_read_by_a_hook(self):
        self.db.execute("UPDATE codex_homes SET consented = 0")
        cf.append(self.path, cf.agent_plain("tabstop decided: use sessions", "final_answer"))
        for command, event in (("stop", "Stop"), ("prompt", "UserPromptSubmit")):
            self.hook(command, self.stdin(event, turn_id="t1"))
        self.reopen()
        self.assertEqual(self.texts(), [])


class Install(CodexCase):
    def hooks(self):
        return self.home / "hooks.json"

    def event_commands(self, data):
        return {
            event: [one["command"] for g in groups for one in g["hooks"]]
            for event, groups in data["hooks"].items()
        }

    def test_install_with_the_codex_plugin_on_writes_no_hooks_and_takes_an_earlier_copy_out(self):
        plugins.forget()
        with mock.patch.object(plugins, "ask", return_value=plugins.Asked({"installed": []})):
            codex_command.install_codex()  # no plugin yet: three hooks are written
        self.assertTrue(self.hooks().exists())
        plugins.forget()
        with mock.patch.object(
            plugins,
            "ask",
            return_value=plugins.Asked(
                {"installed": [{"name": "tabstop", "marketplaceName": "tabstop", "enabled": True}]}
            ),
        ):
            codex_command.install_codex()
        self.assertFalse(self.hooks().exists())  # it held only ours

    def test_install_writes_the_hooks_when_the_codex_plugin_is_known_to_be_off(self):
        for answer in (
            {"installed": []},
            {"installed": [{"name": "tabstop", "marketplaceName": "tabstop", "enabled": False}]},
        ):
            plugins.forget()
            with (
                self.subTest(answer=answer),
                mock.patch.object(plugins, "ask", return_value=plugins.Asked(answer)),
            ):
                codex_command.install_codex()
                self.assertEqual(len(json.loads(self.hooks().read_text())["hooks"]), 3)
                codex_command.uninstall_codex()

    def test_install_writes_no_hooks_when_codex_cannot_be_asked(self):
        plugins.forget()
        with mock.patch.object(plugins, "ask", return_value=plugins.Asked(None, "codex failed")):
            codex_command.install_codex()
        self.assertFalse(self.hooks().exists())

    def test_the_hooks_flag_writes_them_without_asking(self):
        plugins.forget()
        with mock.patch.object(plugins, "ask", return_value=plugins.Asked(None, "codex failed")):
            codex_command.install_codex(force_hooks=True)
        self.assertEqual(len(json.loads(self.hooks().read_text())["hooks"]), 3)

    def test_install_writes_three_hooks_and_registers_the_home(self):
        codex_command.install_codex()
        data = json.loads(self.hooks().read_text())
        self.assertEqual(set(data["hooks"]), {"SessionStart", "UserPromptSubmit", "Stop"})
        timeouts = {
            event: groups[0]["hooks"][0]["timeout"] for event, groups in data["hooks"].items()
        }
        self.assertEqual(timeouts, {"SessionStart": 15, "UserPromptSubmit": 5, "Stop": 5})
        for event, (command,) in self.event_commands(data).items():
            self.assertTrue(command.endswith("# tabstop-hook"), event)
        self.assertEqual(len(codex_ingest.consented_homes(self.db)), 1)
        self.assertEqual(self.hooks().stat().st_mode & 0o777, 0o600)

    def test_install_twice_keeps_one_copy_and_other_hooks_and_keys(self):
        other = {"type": "command", "command": "echo mine", "timeout": 3}
        self.hooks().write_text(
            json.dumps(
                {"note": 1, "hooks": {"SessionStart": [{"matcher": "startup", "hooks": [other]}]}}
            )
        )
        codex_command.install_codex()
        codex_command.install_codex()
        data = json.loads(self.hooks().read_text())
        self.assertEqual(data["note"], 1)
        commands = self.event_commands(data)
        self.assertEqual(len(commands["SessionStart"]), 2)
        self.assertIn("echo mine", commands["SessionStart"])
        self.assertEqual(len(commands["Stop"]), 1)

    def test_uninstall_removes_only_what_install_wrote(self):
        other = {"type": "command", "command": "echo mine", "timeout": 3}
        self.hooks().write_text(
            json.dumps({"note": 1, "hooks": {"Stop": [{"hooks": [other]}], "PreToolUse": []}})
        )
        before = json.loads(self.hooks().read_text())
        codex_command.install_codex()
        codex_command.uninstall_codex()
        self.assertEqual(json.loads(self.hooks().read_text()), before)
        self.assertEqual(codex_ingest.consented_homes(self.db), [])

    def test_uninstall_deletes_a_file_only_tabstop_made(self):
        codex_command.install_codex()
        codex_command.uninstall_codex()
        self.assertFalse(self.hooks().exists())

    def test_uninstall_with_no_file_or_none_of_ours_changes_nothing(self):
        codex_command.uninstall_codex()
        self.assertFalse(self.hooks().exists())
        self.hooks().write_text('{"hooks": {}}')
        codex_command.uninstall_codex()
        self.assertEqual(self.hooks().read_text(), '{"hooks": {}}')

    def test_uninstall_still_stops_reading_when_the_hooks_file_cannot_be_read(self):
        codex_command.install_codex()
        self.hooks().write_text("{not json")
        codex_command.uninstall_codex()
        self.assertEqual(self.hooks().read_text(), "{not json")
        self.assertEqual(codex_ingest.consented_homes(self.db), [])

    def test_a_file_that_cannot_be_read_is_left_alone_and_nothing_is_turned_on(self):
        self.hooks().write_text("{not json")
        with self.assertRaises(SystemExit):
            codex_command.install_codex()
        self.assertEqual(self.hooks().read_text(), "{not json")
        self.assertEqual(codex_ingest.consented_homes(self.db), [])


class Plugin(unittest.TestCase):
    def load(self, name):
        return json.loads((ROOT / name).read_text())

    def test_the_codex_marketplace_has_one_entry_that_is_the_same_plugin_folder(self):
        market = self.load(".agents/plugins/marketplace.json")
        self.assertEqual(market["name"], "tabstop")
        (entry,) = market["plugins"]
        self.assertEqual(entry["name"], "tabstop")
        self.assertEqual(entry["source"], {"source": "local", "path": "./plugin"})
        self.assertEqual(set(entry["policy"]), {"installation", "authentication"})
        self.assertTrue(entry["category"])

    def test_the_codex_manifest_matches_the_claude_one_and_points_at_the_one_hooks_file(self):
        codex = self.load("plugin/.codex-plugin/plugin.json")
        claude = self.load("plugin/.claude-plugin/plugin.json")
        for key in ("name", "version", "homepage", "repository", "license", "author"):
            self.assertEqual(codex[key], claude[key], key)
        self.assertEqual(codex["hooks"], "./hooks/hooks.json")
        self.assertTrue((ROOT / "plugin" / "hooks" / "hooks.json").is_file())


if __name__ == "__main__":
    unittest.main()

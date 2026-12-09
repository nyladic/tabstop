"""One print and one record per hook event, whatever number of sources hold the hook.
Spec: docs/plugin-spec.md, "Decision 2". The claim is hooks/claim.py: the first source to take it
for one (session, event, turn) runs the hook, every other stays silent. Where the key is not exact
the hook runs, so a lost card is never the price of a duplicate."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import io
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(HERE))

from tabstop.hooks import entry
from tabstop.hooks.guard import SELF
from test_cli import CliTest, tool_path
from test_plugin import Plugin, load

try:
    from tabstop.hooks import claim
except ImportError:  # the red state: every test then fails on this, not on a build error
    claim = None

CLAUDE_PROMPT = {"session_id": "s1", "prompt_id": "p1", "hook_event_name": "UserPromptSubmit"}
CODEX_PROMPT = {"session_id": "s1", "turn_id": "t1", "hook_event_name": "UserPromptSubmit"}


def dumps(**data):
    return json.dumps(data)


class Claims(CliTest):
    # the plugin tests' helpers, without their tests
    shim = Plugin.shim
    plugin_hook = Plugin.plugin_hook
    hook_input = Plugin.hook_input

    def setUp(self):
        super().setUp()
        self.claude = self.dir / "claude"
        self.claude.mkdir()
        self.home = self.dir / "home"
        self.home.mkdir()
        self.env["CLAUDE_CONFIG_DIR"] = str(self.claude)
        self.env["HOME"] = str(self.home)
        self.bin = self.dir / "bin"
        tool_path(self.bin, False)
        self.hooks = load("plugin/hooks/hooks.json")["hooks"]
        self.assertIsNotNone(claim, "src/tabstop/hooks/claim.py does not exist")
        patch = mock.patch.dict(
            os.environ,
            {
                "TABSTOP_DB": str(self.db_path),
                "CLAUDE_CONFIG_DIR": str(self.claude),
                "HOME": str(self.home),
            },
        )
        patch.start()
        self.addCleanup(patch.stop)
        wait = mock.patch.object(claim, "WAIT", 0.05)  # this process owns its claims for good
        wait.start()
        self.addCleanup(wait.stop)
        self.addCleanup(claim.mark_done)
        self.transcript = self.dir / "t.jsonl"
        self.transcript.write_text("one\n")
        self.folder = Path(str(self.db_path) + ".claims")

    def take(self, command, **data):
        data.setdefault("transcript_path", str(self.transcript))
        return claim.take(command, json.dumps(data))

    # one key, one winner

    def test_a_second_source_for_the_same_prompt_is_silent_on_both_tools(self):
        for data in (CLAUDE_PROMPT, CODEX_PROMPT):
            with self.subTest(data=data):
                self.assertEqual(
                    [self.take("prompt", **data) for _ in range(3)], [True, False, False]
                )

    def test_stop_is_claimed_per_turn_and_a_later_stop_in_a_longer_transcript_runs(self):
        first = self.take("stop", **CLAUDE_PROMPT)
        again = self.take("stop", **CLAUDE_PROMPT)
        self.transcript.write_text("one\ntwo\n")
        later = self.take("stop", **CLAUDE_PROMPT)
        self.assertEqual([first, again, later], [True, False, True])

    def test_another_prompt_session_or_event_has_its_own_claim(self):
        self.assertTrue(self.take("prompt", **CLAUDE_PROMPT))
        self.assertTrue(self.take("prompt", **{**CLAUDE_PROMPT, "prompt_id": "p2"}))
        self.assertTrue(self.take("prompt", **{**CLAUDE_PROMPT, "session_id": "s2"}))
        self.assertTrue(self.take("stop", **CLAUDE_PROMPT))

    def test_the_claim_does_not_depend_on_the_folder_a_source_runs_from(self):
        # settings at the root, a subfolder or a worktree, and the plugin, all send the same ids
        self.assertTrue(self.take("prompt", cwd="/work/alpha", **CLAUDE_PROMPT))
        self.assertFalse(self.take("prompt", cwd="/work/alpha/sub", **CLAUDE_PROMPT))
        self.assertFalse(self.take("prompt", cwd="/work/alpha-wt", **CLAUDE_PROMPT))

    def test_session_start_claims_by_session_and_source_for_ten_seconds(self):
        start = {"session_id": "s1", "source": "resume"}
        now = [1000.0]
        with mock.patch.object(claim, "clock", lambda: now[0]):
            self.assertTrue(self.take("hook", **start))
            claim.mark_done()  # the first source ended
            now[0] += 9
            self.assertFalse(self.take("hook", **start))
            self.assertTrue(self.take("hook", **{**start, "source": "startup"}))
            now[0] += 2  # 11 seconds after the first: a second resume, not a second source
            self.assertTrue(self.take("hook", **start))

    # no exact key, so the hook runs

    def test_a_call_without_an_exact_key_always_runs(self):
        cases = [
            ("prompt", {"session_id": "s1"}),  # no prompt id
            ("prompt", {"prompt_id": "p1"}),  # no session
            ("stop", {"session_id": "s1"}),
            ("hook", {"session_id": "s1"}),  # no source
            ("hook", {"source": "resume"}),
            ("prompt", {"session_id": "", "prompt_id": "p1"}),
            ("prompt", {"session_id": "s1", "prompt_id": 7}),
        ]
        for command, data in cases:
            with self.subTest(command=command, data=data):
                self.assertEqual([self.take(command, **data) for _ in range(2)], [True, True])
        for text in ("", "not json", "[]", "null", '"s1"'):
            with self.subTest(text=text):
                self.assertEqual([claim.take("prompt", text) for _ in range(2)], [True, True])

    def test_an_unwritable_claims_folder_runs_the_hook(self):
        blocker = self.dir / "file"
        blocker.write_text("x")
        with mock.patch.dict(os.environ, {"TABSTOP_DB": str(blocker / "x.db")}):
            self.assertEqual([self.take("prompt", **CLAUDE_PROMPT) for _ in range(2)], [True, True])

    # a source that dies, a source that waits

    def child(self, wait, data=None, hold=0):
        text = CHILD % {"data": dumps(**(data or CLAUDE_PROMPT)), "wait": wait}
        return subprocess.Popen(
            [sys.executable, "-c", text],
            env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "HOLD": str(hold)},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=self.dir,
        )

    def test_a_claim_whose_owner_died_before_it_finished_is_taken_over_once(self):
        dead = self.child(0.2)  # takes the claim and ends with no mark: it died mid-hook
        self.assertEqual(dead.communicate(timeout=60)[0].strip(), "True")
        self.assertEqual(
            [self.take("prompt", **CLAUDE_PROMPT) for _ in range(3)], [True, False, False]
        )

    def test_a_source_waits_for_a_live_owner_and_stays_silent_when_it_finishes(self):
        self.assertTrue(self.take("prompt", **CLAUDE_PROMPT))  # this process is the live owner
        other = self.child(20)
        finish = threading.Timer(0.5, claim.mark_done)
        finish.start()
        out, err = other.communicate(timeout=60)
        finish.join()
        self.assertEqual(out.strip(), "False", err)

    def test_a_live_owner_that_never_finishes_is_waited_for_only_so_long(self):
        self.assertTrue(self.take("prompt", **CLAUDE_PROMPT))
        started = time.monotonic()
        out, err = self.child(0.3).communicate(timeout=60)
        self.assertEqual(out.strip(), "False", err)
        self.assertLess(time.monotonic() - started, 30)

    def test_eight_sources_started_together_have_one_winner(self):
        runs = [self.child(0.5, hold=2) for _ in range(8)]  # all alive while the rest decide
        answers = sorted(run.communicate(timeout=60)[0].strip() for run in runs)
        self.assertEqual(answers, ["False"] * 7 + ["True"])

    def test_claims_older_than_a_day_are_swept(self):
        self.assertTrue(self.take("prompt", **CLAUDE_PROMPT))
        (old,) = [p for p in self.folder.iterdir() if p.is_file()]
        two_days = time.time() - 2 * 86400
        os.utime(old, (two_days, two_days))
        self.assertTrue(self.take("prompt", **{**CLAUDE_PROMPT, "prompt_id": "p9"}))
        self.assertFalse(old.exists())

    # an older executable knows no claim

    def older(self, script_exists=True, registered=False):
        script = self.dir / "old" / "tabstop.py"
        script.parent.mkdir(exist_ok=True)
        if script_exists:
            script.write_text("")
        line = f"{sys.executable} {script} hook # tabstop-hook"
        settings = self.claude / "settings.json"
        settings.write_text(
            json.dumps(
                {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": line}]}]}}
            )
        )
        if registered:
            claim.register(sys.executable, str(script))
        return script

    def test_a_copy_yields_to_an_older_settings_hook_that_has_never_claimed(self):
        self.older()
        start = {"session_id": "s1", "source": "startup"}
        self.assertEqual([self.take("hook", **start) for _ in range(2)], [False, False])
        self.assertEqual(
            [p for p in self.folder.iterdir() if p.is_file()] if self.folder.exists() else [], []
        )  # yielding uses up no claim

    def test_every_call_registers_its_own_program_before_it_looks_at_another(self):
        self.older()
        self.take("hook", session_id="s1", source="startup")
        mark = self.folder / "exe" / claim.program_id(sys.executable, str(SELF))
        self.assertTrue(mark.exists())

    def test_an_older_hook_in_the_other_tools_file_is_not_this_tools_older_copy(self):
        script = self.older()  # Claude Code's settings.json names an older program
        start = {"session_id": "s1", "source": "startup", "turn_id": "t1"}  # a Codex call
        codex = self.dir / "codex"
        codex.mkdir()
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(codex), "TABSTOP_CODEX_HOME": ""}):
            self.assertEqual([self.take("hook", **start) for _ in range(2)], [True, False])
            line = f"{sys.executable} {script} hook # tabstop-hook"
            (codex / "hooks.json").write_text(
                json.dumps({"hooks": {"SessionStart": [{"hooks": [{"command": line}]}]}})
            )
            self.assertFalse(self.take("hook", **{**start, "session_id": "s2"}))

    def test_a_system_with_no_flock_runs_every_call(self):
        with mock.patch.object(claim, "fcntl", None):
            self.assertEqual([self.take("prompt", **CLAUDE_PROMPT) for _ in range(2)], [True, True])

    def test_two_copies_that_both_claim_never_yield_to_each_other(self):
        self.older(registered=True)
        start = {"session_id": "s1", "source": "startup"}
        self.assertEqual([self.take("hook", **start) for _ in range(2)], [True, False])

    def test_an_older_hook_whose_program_is_gone_cannot_print_so_nothing_yields(self):
        self.older(script_exists=False)
        start = {"session_id": "s1", "source": "startup"}
        self.assertEqual([self.take("hook", **start) for _ in range(2)], [True, False])

    def test_this_copys_own_settings_hook_never_yields(self):
        mine = f"{sys.executable} {SELF} hook # tabstop-hook"
        (self.claude / "settings.json").write_text(
            json.dumps({"hooks": {"Stop": [{"hooks": [{"command": mine}]}]}})
        )
        start = {"session_id": "s1", "source": "startup"}
        self.assertEqual([self.take("hook", **start) for _ in range(2)], [True, False])

    # the door

    def test_entry_runs_the_hook_for_the_first_source_only(self):
        ran = []
        module = mock.Mock(prompt=ran.append)
        for _ in range(2):
            with (
                mock.patch.object(sys, "stdin", io.StringIO(dumps(**CLAUDE_PROMPT))),
                mock.patch.object(entry.importlib, "import_module", return_value=module),
            ):
                entry.run_hook("prompt")
        self.assertEqual(len(ran), 1)

    def test_entry_marks_the_claim_done_when_it_finishes(self):
        with (
            mock.patch.object(sys, "stdin", io.StringIO(dumps(**CLAUDE_PROMPT))),
            mock.patch.object(
                entry.importlib, "import_module", return_value=mock.Mock(prompt=print)
            ),
        ):
            entry.run_hook("prompt")
        entry.mark_done()
        (held,) = [p for p in self.folder.iterdir() if p.is_file()]
        self.assertTrue(held.read_text().startswith("done "))

    # real processes, one plugin and one settings hook, for the three events

    def test_a_plugin_and_a_settings_hook_print_and_record_once_for_a_session_start(self):
        self.shim()
        self.session().ai("tabstop decided: use sqlite")
        self.run_tabstop("read")
        stdin = self.hook_input(source="startup")
        first = self.plugin_hook("SessionStart", stdin)
        second = self.run_tabstop("hook", stdin=stdin)
        third = self.plugin_hook("SessionStart", stdin)
        self.assertIn("use sqlite", first.stdout)
        self.assertEqual((second.stdout, third.stdout), ("", ""))
        self.assertEqual((second.returncode, third.returncode), (0, 0))

    def test_a_plugin_and_a_settings_hook_leave_one_claim_per_prompt_and_stop(self):
        self.shim()
        stdin = self.hook_input(prompt_id="p1", prompt="hello")
        for event, name in (("UserPromptSubmit", "prompt"), ("Stop", "stop")):
            self.plugin_hook(event, stdin)
            second = self.run_tabstop(name, stdin=stdin)
            self.assertEqual((second.stdout, second.returncode), ("", 0), event)
        self.assertEqual(len([p for p in self.folder.iterdir() if p.is_file()]), 2)

    def test_tabstop_off_takes_no_claim(self):
        self.env["TABSTOP_OFF"] = "1"
        self.run_tabstop("prompt", stdin=self.hook_input(prompt_id="p1"))
        self.assertFalse(self.folder.exists())


CHILD = r"""
import os, time
from tabstop.hooks import claim
claim.WAIT = %(wait)r
print(claim.take("prompt", %(data)r), flush=True)
time.sleep(float(os.environ["HOLD"]))
os._exit(0)
"""

if __name__ == "__main__":
    unittest.main()

"""lazy imports and a hook dispatcher. Each case runs a child interpreter so sys.modules is the
hook's own."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path

from readlib import Case, new, preserves

ROOT = Path(__file__).resolve().parent.parent
HEAVY = (
    "tabstop.ingest.codex",
    "tabstop.core.testruns",
    "argparse",
)
CHILD = r"""
import io, json, os, runpy, sys, threading
sys.argv = ["tabstop.py", %(command)r]
sys.stdin = io.StringIO(%(stdin)r)
timers = []
real_start = threading.Timer.start
def start(self):
    timers.append(any(m in sys.modules for m in %(hook_modules)r))  # recorded when the watchdog STARTS, not when it is built
    real_start(self)
threading.Timer.start = start
%(setup)s
code = 0
try:
    runpy.run_path(%(script)r, run_name="__main__")
except SystemExit as stop:
    code = stop.code or 0
sys.stderr.flush()
alive = [t.name for t in threading.enumerate() if t is not threading.main_thread()]
print("\n@@" + json.dumps({"code": code, "modules": sorted(sys.modules), "timers": timers, "alive": alive}), file=sys.stderr)
"""  # noqa: E501


class Child(Case):
    def pinned(self):
        """The environment of a child process, with every place it reads Claude's files in the
        test's own folder."""
        return {
            **os.environ,
            "TABSTOP_DB": str(self.dir / "pinned.db"),
            "TABSTOP_TRANSCRIPTS": str(self.dir / "transcripts"),
            "CLAUDE_CONFIG_DIR": str(self.dir / ".claude"),
            "HOME": str(self.dir),
        }

    def launcher(self):
        return (
            str(ROOT / "tests" / "legacy" / "tabstop_legacy" / "__main__.py")
            if self.E.package == "tabstop_legacy"
            else str(ROOT / "tabstop.py")
        )

    def hook_modules(self):
        """The modules that hold the hook code: split by hook now, one module in the legacy copy."""
        if self.E.package == "tabstop_legacy":
            return ("tabstop_legacy.hooks.claude",)
        return tuple(f"tabstop.hooks.{name}" for name in ("session", "prompt", "catchup"))

    def heavy(self, extra=()):
        return tuple(m.replace("tabstop.", self.E.package + ".", 1) for m in HEAVY + tuple(extra))

    def run_hook(self, command, setup="", script=None, data=None):
        db = self.dir / "hook.db"
        self.E.store_connection.connect(db).close()
        stdin = json.dumps(
            data
            or {
                "cwd": str(self.dir),
                "session_id": "none",
                "transcript_path": str(self.dir / "none.jsonl"),
            }
        )
        code = CHILD % {
            "command": command,
            "stdin": stdin,
            "setup": setup,
            "script": script or self.launcher(),
            "hook_modules": self.hook_modules(),
        }
        env = {
            **os.environ,
            "TABSTOP_DB": str(db),
            "TABSTOP_TRANSCRIPTS": str(self.root),
            "TABSTOP_READER": "off",
            "CLAUDE_CONFIG_DIR": str(self.dir / ".claude"),
            "HOME": str(self.dir),
            "PYTHONPATH": os.pathsep.join([str(ROOT / "tests" / "legacy"), str(ROOT / "src")]),
        }
        done = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            cwd=str(self.dir),
        )  # cwd off the repo so tabstop.py cannot shadow the package
        stderr, _, tail = done.stderr.rpartition("\n@@")
        info = json.loads(tail) if tail else {"code": done.returncode, "modules": [], "timers": []}
        info["returncode"] = done.returncode  # the process's own status, not the child's marker
        return done.stdout, stderr, info


class Imports(Child):
    @new
    def test_prompt_loads_no_heavy_modules(self):
        _, _, info = self.run_hook("prompt")
        self.assertTrue(info["modules"], "the child reported its modules")
        self.assertEqual([m for m in info["modules"] if m in self.heavy()], [])

    @new
    def test_stop_loads_even_less(self):
        _, _, info = self.run_hook("stop")
        self.assertEqual([m for m in info["modules"] if m in self.heavy(("tabstop.render",))], [])
        self.assertFalse([m for m in info["modules"] if m.startswith(self.E.package + ".render")])

    @new
    def test_import_failure_prints_one_fixed_sentence(self):
        setup = (
            f"for name in {self.hook_modules()!r}:\n"
            "    sys.modules[name] = None  # any import of it raises ImportError"
        )
        for command in ("prompt", "hook"):
            out, err, info = self.run_hook(command, setup)
            self.assertEqual(info["code"], 0, command)
            sentence = json.loads(out)["hookSpecificOutput"]["additionalContext"]
            self.assertLess(len(sentence), 120)
            self.assertNotRegex(sentence + err, r"ImportError|Traceback|None|/")
        out, err, info = self.run_hook("stop", setup)
        self.assertEqual((out, info["code"]), ("", 0))
        self.assertNotIn("Traceback", err)

    @new
    def test_watchdog_started_before_the_claude_import(self):
        _, _, info = self.run_hook("prompt")
        self.assertTrue(info["timers"], "the hook creates a watchdog timer")
        self.assertFalse(
            info["timers"][0],
            "no hook module was imported yet when the first timer was created",
        )

    @preserves
    def test_help_for_every_command_and_both_entry_points(self):
        text = subprocess.run(
            [sys.executable, self.launcher(), "--help"],
            capture_output=True,
            text=True,
            timeout=30,
            env=self.pinned(),
        ).stdout
        commands = sorted(
            set(re.findall(r"^([a-z][a-z-]+) {2,}\S", text, re.M)) - {"nothing", "stuck"}
        )
        self.assertGreater(len(commands), 5)
        for command in commands:
            done = subprocess.run(
                [sys.executable, self.launcher(), command, "--help"],
                capture_output=True,
                text=True,
                timeout=30,
                env=self.pinned(),
            )
            self.assertEqual(done.returncode, 0, command)
        done = subprocess.run(
            [sys.executable, "-m", self.E.package, "--help"],
            capture_output=True,
            text=True,
            timeout=30,
            env={
                **os.environ,
                **self.pinned(),
                "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT / "tests" / "legacy")]),
            },
        )
        self.assertEqual(done.returncode, 0)

    @new
    def test_both_entry_points_route_through_the_dispatcher(self):
        for script in (
            self.launcher(),
            str(ROOT / "src" / self.E.package / "__main__.py")
            if self.E.package == "tabstop"
            else str(ROOT / "tests" / "legacy" / "tabstop_legacy" / "__main__.py"),
        ):
            _, _, info = self.run_hook("prompt", script=script)
            self.assertIn(f"{self.E.package}.hooks.entry", info["modules"], str(script))

    SLOW = (
        "import time\n"
        "real_timer = threading.Timer\n"
        "class SlowWake(real_timer):\n"
        "    def run(self):\n"
        "        super().run()\n"
        "        time.sleep(%s)  # the thread ends only this long after cancel\n"
        "threading.Timer = SlowWake\n"
    )

    def hook_leaves_no_thread(self, command, setup):
        _, _, info = self.run_hook(command, setup)
        self.assertEqual(info["returncode"], 0, command)  # the status of the process itself
        self.assertEqual(info["code"], 0, command)
        self.assertTrue(info["timers"], "the hook started a watchdog")
        self.assertEqual(info["alive"], [], "a watchdog thread was alive at exit")

    @new
    def test_no_watchdog_thread_outlives_a_hook(self):
        """A cancelled watchdog still wakes a moment later. The interpreter must not shut down
        with that thread alive, because on macOS 3.11 and 3.12 it crashes (exit -11). The slow
        wake stands for the unlucky timing, so the order is forced, not left to a sleep."""
        for command in ("prompt", "hook", "stop"):
            with self.subTest(command=command):
                self.hook_leaves_no_thread(command, self.SLOW % "0.5")

    @new
    def test_a_failing_write_still_leaves_no_watchdog_thread(self):
        for error in ("OSError", "BrokenPipeError"):
            setup = self.SLOW % "0.5" + (
                "import tabstop.cli.emit as emit\n"
                f"def broken(*a, **k):\n    raise {error}('write failed')\n"
                "emit.line = broken\n"
                "import tabstop.core.jsontext as jsontext\n"
                "def bad(*a, **k):\n    raise ValueError('no input')\n"
                "jsontext.loads = bad  # the hook fails, so it has a sentence to print\n"
            )
            for command in ("prompt", "hook"):
                with self.subTest(command=command, error=error):
                    self.hook_leaves_no_thread(command, setup)

    @new
    def test_a_watchdog_that_will_not_end_makes_the_hook_leave_without_shutdown(self):
        """A wind-down longer than the wait: the hook leaves by os._exit(0) and the interpreter
        never finalizes, which the missing end marker shows."""
        for command in ("prompt", "hook", "stop"):
            with self.subTest(command=command):
                _, _, info = self.run_hook(command, self.SLOW % "1.5")
                self.assertEqual(info["returncode"], 0)
                self.assertNotIn("alive", info, "normal shutdown ran with a live watchdog")

    @new
    def test_a_fallback_that_cannot_flush_still_leaves_at_once(self):
        """The wait ended with the watchdog alive and the flush raises or blocks: the hook still
        leaves by os._exit(0), within a few seconds, with no flush in the way."""
        for name, flush in (
            ("raises", "raise RuntimeError('flush failed')"),
            ("blocks", "time.sleep(40)"),
        ):
            setup = self.SLOW % "1.5" + (
                f"import tabstop.cli.emit as emit\ndef flush():\n    {flush}\nemit.flush = flush\n"
            )
            for command in ("prompt", "hook", "stop"):
                with self.subTest(command=command, flush=name):
                    began = time.monotonic()
                    _, _, info = self.run_hook(command, setup)
                    self.assertLess(time.monotonic() - began, 12)
                    self.assertEqual(info["returncode"], 0)
                    self.assertNotIn("alive", info, "normal shutdown ran with a live watchdog")

    @new
    def test_an_interrupt_right_after_a_watchdog_starts_leaves_no_thread(self):
        """The second timer is the handler's own: its start raises after the thread is running."""
        setup = (
            "first_start = threading.Timer.start\n"
            "starts = [0]\n"
            "def start(self):\n"
            "    first_start(self)\n"
            "    starts[0] += 1\n"
            "    if starts[0] == 2:\n"
            "        raise KeyboardInterrupt\n"
            "threading.Timer.start = start\n"
        )
        for command in ("prompt", "hook", "stop"):
            with self.subTest(command=command):
                self.hook_leaves_no_thread(command, setup)

    LYING = (
        "import time\n"
        "real_timer = threading.Timer\n"
        "made = [0]\n"
        "class Lying(real_timer):\n"
        "    def __init__(self, *a, **k):\n"
        "        super().__init__(*a, **k)\n"
        "        made[0] += 1\n"
        "        self.number = made[0]\n"
        "        self.lied = False\n"
        "    def run(self):\n"
        "        super().run()\n"
        "        time.sleep(%s)  # the thread ends only this long after cancel\n"
        "    def join(self, timeout=None):\n"
        "        if self.number == %d and not self.lied:\n"
        "            self.lied = True  # a signal during the join: it leaves is_alive false\n"
        "            raise KeyboardInterrupt\n"
        "        super().join(timeout)\n"
        "    def is_alive(self):\n"
        "        return False if self.lied else super().is_alive()\n"
        "threading.Timer = Lying\n"
    )

    @new
    def test_an_interrupted_join_still_waits_for_the_thread(self):
        """Both watchdogs: the join is interrupted and is_alive then lies. The thread ends 0.5 s
        after cancel, inside the wait, so the process must end normally with no thread alive."""
        for command in ("prompt", "hook", "stop"):
            for number in (1, 2):
                with self.subTest(command=command, timer=number):
                    self.hook_leaves_no_thread(command, self.LYING % ("0.5", number))

    @new
    def test_an_interrupted_join_with_a_stuck_thread_leaves_without_shutdown(self):
        """Both watchdogs: the thread outlasts the wait and is_alive lies, so only the thread
        list shows it. The hook must leave by os._exit(0), and the missing end marker shows
        that normal shutdown never ran with the timer still running."""
        for command in ("prompt", "hook", "stop"):
            for number in (1, 2):
                with self.subTest(command=command, timer=number):
                    _, _, info = self.run_hook(command, self.LYING % ("3", number))
                    self.assertEqual(info["returncode"], 0)
                    self.assertNotIn("alive", info, "normal shutdown ran with a live watchdog")

    @new
    @unittest.skipUnless(
        os.environ.get("READPATH_NIGHTLY"),
        "is a timing measurement: nightly gate (READPATH_NIGHTLY=1)",
    )
    def test_import_time_budget(self):

        code = (
            "import sys, time; sys.path.insert(0, {!r}); t=time.perf_counter(); import "
            "tabstop.hooks.entry; print(time.perf_counter()-t)".format(str(ROOT / "src"))
        )
        done = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, timeout=30
        )
        self.assertEqual(done.returncode, 0, done.stderr[-200:])
        self.assertLess(float(done.stdout), 0.045)


if __name__ == "__main__":
    unittest.main()

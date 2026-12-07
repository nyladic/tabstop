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
orig_stdout = sys.stdout  # the marker is flushed through this one, whatever the test puts in place
interrupts = []  # a KeyboardInterrupt seen inside a watchdog join
caught = []  # a signal that reached a handler after the hook began to end
real_start = threading.Timer.start
def start(self):
    timers.append(any(m in sys.modules for m in %(hook_modules)r))  # recorded when the watchdog STARTS, not when it is built
    real_start(self)
threading.Timer.start = start
real_exit = os._exit
def report(exited, code):
    alive = [t.name for t in threading.enumerate() if t is not threading.main_thread()]
    print("\n@@" + json.dumps({"code": code, "modules": sorted(sys.modules), "timers": timers, "alive": alive, "exited": exited, "interrupts": len(interrupts), "caught": len(caught)}), file=sys.stderr, flush=True)
def exiting(code=0):  # the hook's one exit: the marker shows it was taken, then the real exit
    orig_stdout.flush()
    report(True, code)
    real_exit(code)
os._exit = exiting
%(setup)s
code = 0
try:
    runpy.run_path(%(script)r, run_name="__main__")
except SystemExit as stop:
    code = stop.code or 0
sys.stderr.flush()
report(False, code)  # reached only when the hook returned instead of exiting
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
    FAILING = (
        "import tabstop.core.jsontext as jsontext\n"
        "def bad(*a, **k):\n    raise ValueError('no input')\n"
        "jsontext.loads = bad  # the hook fails, so it writes its failure line and a sentence\n"
    )
    # A real SIGINT, sent by the second watchdog's own thread to the main thread while the main
    # thread waits in that thread's join (the thread winds down 0.6 s after it is cancelled).
    # The default handler is restored first, so a runner that ignores SIGINT cannot hide it, and
    # the join records the KeyboardInterrupt it received.
    SIGNAL = (
        "import signal, time\n"
        "signal.signal(signal.SIGINT, signal.default_int_handler)\n"
        "real_timer = threading.Timer\n"
        "made = [0]\n"
        "class Signalling(real_timer):\n"
        "    def __init__(self, *a, **k):\n"
        "        super().__init__(*a, **k)\n"
        "        made[0] += 1\n"
        "        self.number = made[0]\n"
        "    def run(self):\n"
        "        super().run()\n"
        "        if self.number == 2:\n"
        "            time.sleep(0.2)\n"
        "            signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)\n"
        "            time.sleep(0.4)\n"
        "    def join(self, timeout=None):\n"
        "        try:\n"
        "            super().join(timeout)\n"
        "        except KeyboardInterrupt:\n"
        "            interrupts.append(1)\n"
        "            raise\n"
        "threading.Timer = Signalling\n"
    )
    # Signals sent while the hook ends, with handlers that would count them if they ran.
    ENDING = (
        "import signal, time\n"
        "def count(*a):\n    caught.append(1)\n"
        "signal.signal(signal.SIGINT, count)\n"
        "signal.signal(signal.SIGTERM, count)\n"
        "class Err:\n"
        "    def __init__(self, real):\n        self.real = real\n"
        "    def flush(self):\n"
        "        os.kill(os.getpid(), signal.SIGINT)\n"
        "        os.kill(os.getpid(), signal.SIGTERM)\n"
        "        time.sleep(0.1)  # a handler, if one ran, runs in this time\n"
        "        self.real.flush()\n"
        "    def __getattr__(self, name):\n        return getattr(self.real, name)\n"
        "sys.stderr = Err(sys.stderr)\n"
    )

    def assert_hook_ended_by_exit(self, command, setup, data=None):
        out, _, info = self.run_hook(command, setup, data=data)
        self.assertEqual(info["returncode"], 0, command)  # the status of the process itself
        self.assertTrue(info.get("exited"), f"{command} returned instead of ending by os._exit")
        return out, info

    @new
    def test_every_hook_ends_by_exit_not_shutdown(self):
        """A hook process never shuts the interpreter down, so no watchdog thread can be alive
        then. The marker is printed only by the patched os._exit, never by a normal return."""
        for command in ("prompt", "hook", "stop"):
            with self.subTest(command=command):
                self.assert_hook_ended_by_exit(command, self.SLOW % "0.5")
                self.assert_hook_ended_by_exit(command, self.FAILING)

    @new
    def test_a_real_signal_during_the_join_still_ends_by_exit_with_the_answer_and_the_log(self):
        for command in ("prompt", "hook", "stop"):
            with self.subTest(command=command):
                out, info = self.assert_hook_ended_by_exit(command, self.SIGNAL + self.FAILING)
                self.assertEqual(info["interrupts"], 1, "the signal landed in a watchdog join")
                log = (self.dir / "hook-errors.log").read_text()
                self.assertRegex(log, rf" {command} ValueError at ")  # the write landed
                if command == "stop":
                    self.assertEqual(out, "")
                else:
                    event = {"prompt": "UserPromptSubmit", "hook": "SessionStart"}[command]
                    said = json.loads(out)["hookSpecificOutput"]  # complete, one line
                    self.assertEqual(said["hookEventName"], event)
                    self.assertTrue(said["additionalContext"])
                (self.dir / "hook-errors.log").unlink()

    @new
    def test_a_real_signal_during_the_join_cannot_lose_the_delivery_record(self):
        """The session hook says its card, and the interrupt lands in the join after that. The
        record that the card was delivered is still written."""
        data = {"cwd": str(self.dir), "session_id": "sess", "transcript_path": ""}
        out, info = self.assert_hook_ended_by_exit("hook", self.SIGNAL, data=data)
        self.assertEqual(info["interrupts"], 1, "the signal landed in a watchdog join")
        self.assertTrue(out, "the card was printed")
        rows = self.E.store_connection.connect(self.dir / "hook.db").execute(
            "SELECT session FROM delivered"
        )
        self.assertEqual([r[0] for r in rows], ["sess"])

    @new
    def test_signals_while_the_hook_ends_never_reach_a_handler(self):
        for command in ("prompt", "hook", "stop"):
            with self.subTest(command=command):
                _, info = self.assert_hook_ended_by_exit(command, self.ENDING)
                self.assertEqual(info["caught"], 0)

    @new
    def test_an_error_outside_the_handler_is_noted_and_the_hook_still_exits(self):
        setup = (
            "import tabstop.cli.emit as emit\n"
            "def flush():\n    raise RuntimeError('flush failed')\n"
            "emit.flush = flush\n"
        )
        for command in ("prompt", "hook", "stop"):
            with self.subTest(command=command):
                self.assert_hook_ended_by_exit(command, setup)
                log = (self.dir / "hook-errors.log").read_text()
                self.assertRegex(log, rf" {command} RuntimeError at ")
                (self.dir / "hook-errors.log").unlink()

    @new
    def test_a_log_that_blocks_cannot_hold_the_exit(self):
        """An error outside the handler is logged after the watchdogs are cancelled, and the log's
        lock blocks. The exit protection is already armed, so the hook still leaves."""
        setup = (
            "import time\n"
            "import tabstop.cli.emit as emit\n"
            "def flush():\n    raise RuntimeError('flush failed')\n"
            "emit.flush = flush\n"
            "import tabstop.hooks.guard as guard\n"
            "guard._lock = lambda handle: time.sleep(15)  # the lock never comes\n"
        )
        for command in ("prompt", "hook", "stop"):
            with self.subTest(command=command):
                began = time.monotonic()
                self.assert_hook_ended_by_exit(command, setup)
                self.assertLess(time.monotonic() - began, 8)

    @new
    def test_the_hard_exit_timer_ends_a_hook_whose_flush_blocks(self):
        """Stdout flushes fine while the hook runs, and blocks only inside `end`, as a full pipe
        would after the watchdogs were cancelled. Only the 1 second timer can end the hook."""
        setup = (
            "import time\n"
            "class Out:\n"
            "    def write(self, text):\n        return len(text)\n"
            "    def flush(self):\n"
            "        if sys._getframe(1).f_code.co_name == 'end':\n"
            "            time.sleep(15)\n"
            "    def __getattr__(self, name):\n        return getattr(orig_stdout, name)\n"
            "sys.stdout = Out()\n"
        )
        for command in ("prompt", "hook", "stop"):
            with self.subTest(command=command):
                began = time.monotonic()
                self.assert_hook_ended_by_exit(command, setup)
                self.assertLess(time.monotonic() - began, 6)

    @new
    def test_a_flush_that_cannot_finish_still_ends_the_hook(self):
        """The dispatcher's flush raises or blocks: the hook still leaves with status 0, within
        a few seconds, because the exit never waits on it."""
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
                    self.assert_hook_ended_by_exit(command, setup)
                    # The hook watchdog alone takes about 11 s; a blocked flush would take 40 s.
                    self.assertLess(time.monotonic() - began, 20)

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

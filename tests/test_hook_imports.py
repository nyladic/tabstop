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
import unittest
from pathlib import Path

from readlib import Case, new, preserves

ROOT = Path(__file__).resolve().parent.parent
HEAVY = (
    "tabstop.ingest.codex",
    "tabstop.core.testruns",
    "argparse",
    # sync: a hook never loads the bundle, crypto or key code (specs/sync.md G13)
    "tabstop.sync",
    "tabstop.sync.bundle",
    "tabstop.sync.cipher",
    "tabstop.sync.signing",
    "tabstop.sync.device",
    "cryptography",
)
CHILD = r"""
import io, json, os, runpy, sys, threading
sys.argv = ["tabstop.py", %(command)r]
sys.stdin = io.StringIO(%(stdin)r)
timers = []
orig_stdout = sys.stdout  # the marker is flushed through this one, whatever the test puts in place
real_start = threading.Timer.start
def start(self):
    timers.append(any(m in sys.modules for m in %(hook_modules)r))  # recorded when the watchdog STARTS, not when it is built
    real_start(self)
threading.Timer.start = start
real_exit = os._exit
def report(exited, code):
    alive = [t.name for t in threading.enumerate() if t is not threading.main_thread()]
    print("\n@@" + json.dumps({"code": code, "modules": sorted(sys.modules), "timers": timers, "alive": alive, "exited": exited}), file=sys.__stderr__, flush=True)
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
sys.__stderr__.flush()
report(False, code)  # reached only when the hook returned instead of exiting
"""  # noqa: E501


def block_signals(pending=0):
    """Runs in the forked child before exec: a mask and the pending set are inherited across exec.
    With `pending`, that signal is sent while blocked, so it is already pending at start."""
    import signal

    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
    if pending:
        os.kill(os.getpid(), pending)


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

    def run_hook(self, command, setup="", script=None, data=None, blocked=False):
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
            preexec_fn=(lambda: block_signals(None if blocked is True else blocked))
            if blocked
            else None,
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

    FAILING = (
        "import tabstop.core.jsontext as jsontext\n"
        "def bad(*a, **k):\n    raise ValueError('no input')\n"
        "jsontext.loads = bad  # the hook fails, so it writes its failure line and a sentence\n"
    )

    def assert_hook_ended_by_exit(self, command, setup, data=None):
        out, _, info = self.run_hook(command, setup, data=data)
        self.assertEqual(info["returncode"], 0, command)  # the status of the process itself
        self.assertTrue(info.get("exited"), f"{command} returned instead of ending by os._exit")
        return out, info

    def log(self):
        return (self.dir / "hook-errors.log").read_text()

    # The case table of the hook's end. Each row is one test below.
    # | case                        | expected                                                   |
    # | normal exit                 | status 0 by os._exit, nothing alive, no log line           |
    # | exception in the work       | one fixed sentence, a log line, status 0                   |
    # | SIGTERM before the print    | killed by SIGTERM, nothing printed, no record (repeats)    |
    # | SIGTERM after print, before the record | killed, answer printed, no record (repeats)     |
    # | the print vs the record     | no row at the print; the row follows it                    |
    # | stdout a closed pipe        | status 0, the BrokenPipeError is in the log                |
    # | stdout a full pipe          | no exit of its own; SIGTERM ends it with the default action|
    # | watchdog holds the claim   | nothing printed, nothing recorded                          |
    # | flush error                 | status 0, each failing stream has its own log line         |

    @new
    def test_normal_exit_is_by_exit_with_no_log(self):
        for command in ("prompt", "hook", "stop"):
            with self.subTest(command=command):
                self.assert_hook_ended_by_exit(command, "")
                self.assertFalse((self.dir / "hook-errors.log").exists())

    @new
    def test_an_exception_in_the_work_prints_one_sentence_and_logs(self):
        for command in ("prompt", "hook", "stop"):
            with self.subTest(command=command):
                out, _ = self.assert_hook_ended_by_exit(command, self.FAILING)
                self.assertRegex(self.log(), rf" {command} ValueError at ")
                if command == "stop":
                    self.assertEqual(out, "")
                else:
                    said = json.loads(out)["hookSpecificOutput"]
                    self.assertTrue(said["additionalContext"].startswith("Tabstop "))
                (self.dir / "hook-errors.log").unlink()

    def delivered(self):
        db = self.E.store_connection.connect(self.dir / "hook.db")
        try:
            return [r[0] for r in db.execute("SELECT session FROM delivered")]
        finally:
            db.close()

    def session_data(self, session="sess"):
        """A hook answers one call once for a minute, so a test that runs a hook again in its
        folder names a session of its own each time."""
        return {"cwd": str(self.dir), "session_id": session, "transcript_path": ""}

    @new
    def test_the_record_follows_the_print_with_no_wait(self):
        """Order, not waiting: the delivery row is read at the instant the answer is printed, and
        exists once the hook has ended."""
        seen = self.dir / "seen"
        setup = (
            "import tabstop.hooks.guard as guard\n"
            "real_say = guard.Watchdog.say\n"
            "def say(dog, line):\n"
            "    import sqlite3\n"
            "    db = sqlite3.connect(os.environ['TABSTOP_DB'])\n"
            "    rows = db.execute('SELECT count(*) FROM delivered').fetchone()\n"
            f"    open({str(seen)!r}, 'w').write(str(rows[0]))\n"
            "    return real_say(dog, line)\n"
            "guard.Watchdog.say = say\n"
        )
        out, _ = self.assert_hook_ended_by_exit("hook", setup, data=self.session_data())
        self.assertTrue(out, "the card was printed")
        self.assertEqual(seen.read_text(), "0", "the print comes first")
        self.assertEqual(self.delivered(), ["sess"], "and the record follows it")

    @new
    def test_sigterm_before_the_print_prints_nothing_and_records_nothing(self):
        setup = (
            "import signal, tabstop.hooks.guard as guard\n"
            "def say(dog, line):\n"
            "    os.kill(os.getpid(), signal.SIGTERM)\n"
            "    import time; time.sleep(10)\n"
            "guard.Watchdog.say = say\n"
        )
        out, _, info = self.run_hook("hook", setup, data=self.session_data())
        self.assertEqual((out, info["returncode"]), ("", -15))
        self.assertEqual(self.delivered(), [])

    @new
    def test_sigterm_between_the_print_and_the_record_repeats_the_answer(self):
        """Accepted and documented: the answer was printed and no record exists, so the next turn
        shows it again, never the reverse."""
        setup = (
            "import signal, tabstop.store.meta as meta\n"
            "def deliver(*a, **k):\n"
            "    os.kill(os.getpid(), signal.SIGTERM)\n"
            "    import time; time.sleep(10)\n"
            "meta.deliver = deliver\n"
        )
        out, _, info = self.run_hook("hook", setup, data=self.session_data())
        self.assertTrue(out, "the answer was printed")
        self.assertEqual(info["returncode"], -15)
        self.assertEqual(self.delivered(), [])

    @new
    def test_a_lost_claim_records_nothing_on_the_session_path(self):
        """Row M1: the watchdog already holds the claim, so say() prints nothing and the hook must
        not record the card as delivered."""
        setup = (
            "import tabstop.hooks.guard as guard\n"
            "guard.Watchdog.say = lambda dog, line: (dog.timer.cancel(), False)[1]\n"
        )
        out, _ = self.assert_hook_ended_by_exit("hook", setup, data=self.session_data())
        self.assertEqual(out, "")
        self.assertEqual(self.delivered(), [])

    @new
    def test_a_signal_anywhere_in_a_hook_ends_it_by_signal_with_no_record(self):
        """SIGINT and SIGTERM have their default action from the hook's entry, so the kernel ends
        the process at once: in the handler, at the print, and at the boundary before finish."""
        import signal as sig

        places = {
            "handler": "import tabstop.hooks.guard as g\n"
            "g.Watchdog.say = lambda d, l: (os.kill(os.getpid(), SIG), time.sleep(10))\n",
            "boundary": "import tabstop.hooks.entry as e\n"
            "e.run_hook = lambda c: (os.kill(os.getpid(), SIG), time.sleep(10))\n",
        }
        for number in (sig.SIGINT, sig.SIGTERM):
            for place, body in places.items():
                with self.subTest(signal=number.name, place=place):
                    setup = f"import time\nSIG = {int(number)}\n" + body
                    data = self.session_data(f"sess-{number.name}-{place}")
                    out, _, info = self.run_hook("hook", setup, data=data)
                    self.assertEqual((out, info["returncode"]), ("", -int(number)))
                    self.assertEqual(self.delivered(), [])

    @new
    def test_signals_blocked_by_the_launcher_still_end_the_hook(self):
        """A mask is inherited across exec; the hook unblocks SIGINT and SIGTERM first."""
        import signal as sig

        for number in (sig.SIGINT, sig.SIGTERM):
            with self.subTest(signal=number.name):
                setup = (
                    "import time, tabstop.hooks.guard as g\n"
                    f"g.Watchdog.say = lambda d, l: (os.kill(os.getpid(), {int(number)}), "
                    "time.sleep(10))\n"
                )
                data = self.session_data(f"sess-blocked-{number.name}")
                out, _, info = self.run_hook("hook", setup, data=data, blocked=True)
                self.assertEqual((out, info["returncode"]), ("", -int(number)))

    @new
    def test_a_signal_already_pending_under_an_inherited_mask_ends_the_hook(self):
        """The parent blocks the signal and sends it before the hook starts, so it is pending.
        With Python's own handler still installed at the unblock it would become a
        KeyboardInterrupt and a normal shutdown; the hook ends by the signal, silently."""
        import signal as sig

        for number in (sig.SIGINT, sig.SIGTERM):
            for command in ("prompt", "hook", "stop"):
                with self.subTest(signal=number.name, command=command):
                    out, err, info = self.run_hook(
                        command, "", data=self.session_data(), blocked=int(number)
                    )
                    self.assertEqual((out, info["returncode"]), ("", -int(number)))
                    self.assertNotIn("Traceback", err)
                    self.assertFalse((self.dir / "hook-errors.log").exists())
                    self.assertEqual(self.delivered(), [])

    @new
    def test_a_signal_right_after_each_watchdog_starts_ends_the_hook_by_signal(self):
        """The dispatcher's timer is the first to start and the hook's own is the second."""
        import signal as sig

        for command in ("prompt", "hook", "stop"):
            for nth in (1, 2):
                with self.subTest(command=command, timer=nth):
                    setup = (
                        "import time\n"
                        "prior_start = threading.Timer.start\n"
                        "count = [0]\n"
                        "def start_then_kill(self):\n"
                        "    prior_start(self)\n"
                        "    count[0] += 1\n"
                        f"    if count[0] == {nth}:\n"
                        f"        os.kill(os.getpid(), {int(sig.SIGINT)})\n"
                        "        time.sleep(10)\n"
                        "threading.Timer.start = start_then_kill\n"
                    )
                    out, _, info = self.run_hook(command, setup, data=self.session_data())
                    self.assertEqual((out, info["returncode"]), ("", -int(sig.SIGINT)))
                    self.assertEqual(self.delivered(), [])

    @new
    def test_a_card_with_nothing_to_show_after_the_watchdog_claimed_is_not_recorded(self):
        setup = (
            "import tabstop.hooks.session as session, tabstop.hooks.guard as guard\n"
            "session.session_context = lambda *a, **k: ''\n"
            "guard.Watchdog.hold = lambda dog: False\n"
        )
        out, _ = self.assert_hook_ended_by_exit("hook", setup, data=self.session_data())
        self.assertEqual((out, self.delivered()), ("", []))

    @new
    def test_a_card_with_nothing_to_show_prints_nothing_and_is_recorded(self):
        setup = (
            "import tabstop.hooks.session as session\n"
            "session.session_context = lambda *a, **k: ''\n"
        )
        out, _ = self.assert_hook_ended_by_exit("hook", setup, data=self.session_data())
        self.assertEqual((out, self.delivered()), ("", ["sess"]))

    @new
    def test_stdout_a_closed_pipe_exits_zero_and_logs_the_error(self):
        setup = (
            "class Closed:\n"
            "    def write(self, text):\n        raise BrokenPipeError('closed')\n"
            "    def flush(self):\n        raise BrokenPipeError('closed')\n"
            "sys.stdout = Closed()\n"
        )
        for command in ("prompt", "hook", "stop"):
            with self.subTest(command=command):
                self.assert_hook_ended_by_exit(command, setup, data=self.session_data())
                self.assertRegex(self.log(), r"BrokenPipeError at ")
                (self.dir / "hook-errors.log").unlink()

    @new
    def test_a_flush_error_is_logged_per_stream_and_the_hook_still_exits(self):
        setup = (
            "class Bad:\n"
            "    def __init__(self, name):\n        self.name = name\n"
            "    def write(self, text):\n        return len(text)\n"
            "    def flush(self):\n        raise RuntimeError(self.name)\n"
            "sys.stdout = Bad('out')\n"
            "sys.stderr = Bad('err')\n"
        )
        for command in ("prompt", "hook", "stop"):
            with self.subTest(command=command):
                self.assert_hook_ended_by_exit(command, setup)
                lines = [x for x in self.log().splitlines() if f" {command} RuntimeError at " in x]
                # the session hook prints a card, so its own flush fails once before the finish does
                expected = 3 if command == "hook" else 2
                self.assertEqual(len(lines), expected, "one line per failing stream")
                (self.dir / "hook-errors.log").unlink()

    @new
    def test_stdout_a_full_pipe_has_no_exit_of_its_own_and_sigterm_ends_it(self):
        """The platform's hook timeout owns a hang. Here the test plays that timeout."""
        code = (
            "import os, sys, types\n"
            "r, w = os.pipe()\n"
            "os.set_blocking(w, False)\n"
            "try:\n    while True: os.write(w, b'x' * 65536)\n"
            "except BlockingIOError: pass\n"
            "os.set_blocking(w, True)\n"
            "os.dup2(w, 1)\n"
            f"sys.path.insert(0, {str(ROOT / 'src')!r})\n"
            "stub = types.ModuleType('tabstop.hooks.prompt')\n"
            "stub.prompt = lambda s: sys.stdout.write('answer\\n')\n"
            "sys.modules['tabstop.hooks.prompt'] = stub\n"
            "sys.argv = ['tabstop.py', 'prompt']\n"
            "sys.stdin = open(os.devnull)\n"
            "from tabstop.hooks import entry\n"
            "entry.main()\n"
        )
        env = self.pinned()
        env["TABSTOP_READER"] = "off"
        child = subprocess.Popen([sys.executable, "-c", code], env=env, cwd=str(self.dir))
        try:
            with self.assertRaises(subprocess.TimeoutExpired):
                child.wait(timeout=1.5)  # still blocked in the flush: no timer ended it
            child.terminate()
            self.assertEqual(child.wait(timeout=10), -15)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()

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
